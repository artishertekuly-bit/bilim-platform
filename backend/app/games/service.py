"""Ойын сервисі (geimifikatsiya §5–§7, D46, D52–D54, D67).

Ойын күйін тек сервер басқарады. Әр әрекет бір транзакцияда: бөлме `FOR UPDATE`-пен құлыпталады, қозғалтқыш
жаңа күйді есептейді, күй, жауап журналы мен Realtime хабарлары бірге жазылады (хабар commit-пен бірге кетеді).
Таймер — фондық цикл: `match_state.deadline_at` өткен бөлмелерге қозғалтқыштың `timeout`-ы қолданылады.
Дебаттың төрешісі (LLM) транзакциядан тыс шақырылады: алдымен deadline «жалға» алынады, екі цикл қатар шақырмайды.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import secrets
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncpg

from .. import rate_limit
from . import queries as Q
from .dto import ActionRequest, CreateRoomRequest, PreviewRequest
from .engines import CARD_GAMES, CARD_MIN, ENGINES, MIN_BANK, MODES, debate, deck_format, task_formats
from ..lang import normalize_lang
from . import messages as _messages  # noqa: F401 — D103: ойын хабарламаларын каталогқа тіркейді
from .exam_bank import ExaminerError, PracticeEntry, examiner_service
from .provider import (
    INSERT_ANSWERS_SOURCED,
    SOURCE,
    BankShort,
    DeckQuestions,
    TASK_ITEMS,
    GenerationLimit,
    QuestionBank,
    clean_query,
    sources_of,
)
from .localize import localize, qids
from .engines.base import BOT_ID, AnswerLog, Ctx, GameRuleError, Outcome, PlayerInfo, Question, remember_request
from .errors import GamesError, forbidden, not_found
from .judge import judge_debate

logger = logging.getLogger("bilim.games")

CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"  # сынып кодымен бірдей (api §5.2)
CODE_ATTEMPTS = 8
BOT_NAME = "Демо-бот"
JUDGE_LEASE_S = 90
TEXT_GAMES = frozenset({"debate", "bunker", "spyfall"})  # games whose `submit` carries text to moderate
SWEEP_INTERVAL_S = 1.0
SWEEP_BATCH = 20
# D104: аралас колоданың фондық құрылуы (Fast Lane). Шектен асса не сервер қайта қосылса — бөлме жабылады.
PREPARE_TIMEOUT_S = 10 * 60
PREPARE_STALE_MINUTES = 20
STALE_CHECK_S = 60.0
PREPARE_FAILED = "Тапсырмаларды дайындау кезінде қате шықты. Бөлмені қайта ашыңыз."
NAME_WORDS = 2
# D102: уақытша жабық ойындар. Дебат тезисі § бойынша ойын банкінен алынатын, ал ол бос; тезис оқулықтан емтихан
# банкі арқылы құрылатын болғанда қайта ашылады. Бұрын ашылған бөлмелер бұрынғыша аяқталады.
HIDDEN_GAMES: dict[str, str] = {
    "debate": "Дебат аренасы уақытша жабық: оның тезистері оқулықтан жаңа тәсілмен дайындалып жатыр.",
}


def _json(value: Any) -> Any:
    if value is None or isinstance(value, (dict, list)):
        return value
    return json.loads(value)


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise not_found() from None


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except ValueError:
        return False


def _value(row: Any, key: str) -> Any:
    """asyncpg.Record пен сөздіктен бірдей оқу (бағаны жоқ ескі жолда — None)."""
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def _short_name(full_name: str, seat: int) -> str:
    words = (full_name or "").split()
    return " ".join(words[:NAME_WORDS])[:80] or f"Ойыншы {seat + 1}"


def _rule_error(exc: GameRuleError) -> GamesError:
    return GamesError(exc.status, exc.code, exc.message)


class DbQuestions:
    """Ойын банкінен сұрақ (D45): ойыншылар 14 күнде көрмегені, қиындығы жақыны, бір ойын ішінде қайталанбайды."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    async def take(self, *, topic_ids: Sequence[str], difficulty: int, viewers: Sequence[str],
                   exclude: Sequence[str]) -> Question | None:
        row = await self._conn.fetchrow(
            Q.PICK_QUESTION, list(topic_ids), [v for v in viewers if _is_uuid(v)], list(exclude), int(difficulty)
        )
        if row is None:
            return None
        content = _json(row["content"]) or {}
        key = _json(row["answer_key"]) or {}
        options = tuple({"id": str(o["id"]), "text": str(o["text"])} for o in content.get("options") or [])
        return Question(row["question_id"], row["topic_id"], row["paragraph"], int(row["difficulty"]),
                        str(content.get("stem") or ""), options, str(key.get("correct_option_id") or ""))

    async def debate_topic(self, topic_ids: Sequence[str], viewers: Sequence[str]) -> dict[str, Any] | None:
        row = await self._conn.fetchrow(Q.PICK_DEBATE_TOPIC, list(topic_ids), [v for v in viewers if _is_uuid(v)])
        if row is None:
            return None
        content = _json(row["content"]) or {}
        return {"qid": row["question_id"], "statement": str(content.get("statement") or ""),
                "paragraph": row["paragraph"]}


class GamesService:
    def __init__(
        self,
        pool: Any,
        *,
        rag_pool: Any = None,
        gateway: Any = None,
        clock: Callable[[], datetime] | None = None,
        rng: random.Random | None = None,
        examiner: Callable[[], Any] | None = None,
    ) -> None:
        self._pool = pool
        # Оқулық базасы (corpus.*, RAG_DATABASE_URL); берілмесе — games_svc пулының өзі.
        self._rag = rag_pool or pool
        self._gateway = gateway
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._rng = rng or random.Random(secrets.randbits(64))
        self._sweeper: asyncio.Task | None = None
        # D102: тест сұрағы емтихан сервисінің гибридті іздеуімен (сол процесте); тестте — жалған.
        self._examiner = examiner or examiner_service
        self._bank = QuestionBank(pool, rag=self._rag, rng=self._rng, examiner=self._examiner)
        self._background: set[asyncio.Task] = set()   # D104: емтихан жағына жазу (транзакциядан тыс, міндетті емес)

    # ------------------------------------------------------------------ көмекшілер

    def _llm(self) -> Any:
        if self._gateway is None:
            try:
                from ..llm_gateway import LLMGateway, load_config

                self._gateway = LLMGateway(load_config())
            except Exception as exc:  # noqa: BLE001 — модерация regex-пен жалғасады, төреші кейін қайталайды
                logger.warning("games gateway unavailable: %s", type(exc).__name__)
                return None
        return self._gateway

    def _ctx(self, conn: Any, room: Any = None) -> Ctx:
        cards = ((_json(room["scope"]) or {}).get("cards") if room is not None else None) or []
        return Ctx(now=self._clock(), rng=self._rng, questions=self._questions(conn, room), cards=list(cards))

    def _questions(self, conn: Any, room: Any) -> Any:
        """D98: колодасы бар бөлме сұрақты колодадан алады (үш көз); ескі бөлме — бұрынғыша ойын банкінен."""
        scope = (_json(room["scope"]) or {}) if room is not None else {}
        deck = scope.get("deck")
        if deck:
            labels = dict(zip(scope.get("topic_ids") or [], scope.get("labels") or []))
            return DeckQuestions(conn, deck, labels, self._rng, lang=scope.get("lang", "kk"))
        return DbQuestions(conn)

    @staticmethod
    def _summary(room: Any, players: Sequence[Any], user_id: str | None) -> dict[str, Any]:
        engine = ENGINES[room["game_type"]]
        scope = _json(room["scope"]) or {}
        active = room["status"] in ("preparing", "lobby", "playing")
        summary = {
            "room_id": room["room_id"],
            "game_type": room["game_type"],
            "mode": room["mode"],
            "status": room["status"],
            "join_code": room["join_code"] if active else None,
            "host_role": room["host_role"],
            "scope": {"subject_id": scope.get("subject_id"), "book": scope.get("book"),
                      "labels": scope.get("labels") or []},
            "lang": scope.get("lang", "kk"),   # D103: бөлменің (сұрақтардың) тілі — ашқан адамның тілі
            "settings": _json(room["settings"]) or {},
            "min_players": getattr(engine, "SOLO_PLAYERS", None) if room["mode"] == "solo" else (
                1 if room["mode"] == "bot" else engine.MIN_PLAYERS),
            "max_players": 1 if room["mode"] in ("bot", "solo") else engine.MAX_PLAYERS,
            "players": [{"seat": p["seat"], "name": p["display_name"], "left": p["left_at"] is not None,
                         "user_id": p["user_id"]} for p in players],
            "created_at": room["created_at"].isoformat() if room["created_at"] else None,
            "started_at": room["started_at"].isoformat() if room["started_at"] else None,
        }
        if user_id is not None:
            summary["is_host"] = room["host_id"] == user_id
        if room["status"] == "abandoned":     # D104: фондық дайындау сәтсіз болса — себебі (код пен хабар)
            error = ((_json(room.get("result") if hasattr(room, "get") else room["result"]) or {})
                     .get("error"))
            if error:
                summary["error"] = error
        return summary

    def _view(self, room: Any, players: Sequence[Any], user_id: str, state: dict | None, version: int,
              texts: Mapping[str, Mapping[str, Any]] | None = None) -> dict:
        engine = ENGINES[room["game_type"]]
        me = next((p for p in players if p["user_id"] == user_id), None)
        public = engine.public_view(state) if state else None
        private = engine.private_view(state, user_id) if state else {}
        if texts:   # D104: ойыншының тілінде (бөлменің тілінен басқа)
            public, private = localize(public, texts), localize(private, texts)
        return {
            "room": self._summary(room, players, user_id),
            "version": version,
            "public": public,
            "private": private,
            "me": {"user_id": user_id, "seat": me["seat"] if me else None,
                   "left": bool(me and me["left_at"] is not None)},
        }

    @staticmethod
    def _room_lang(room: Any) -> str:
        return normalize_lang((_json(room["scope"]) or {}).get("lang", "kk"))

    @staticmethod
    def _player_lang(players: Sequence[Any], user_id: str) -> str | None:
        me = next((p for p in players if p["user_id"] == user_id), None)
        return normalize_lang(_value(me, "lang")) if me is not None and _value(me, "lang") else None

    @staticmethod
    async def _texts(conn: Any, views: Sequence[Any], lang: str) -> dict[str, dict[str, Any]]:
        """Көріністердегі тапсырмалардың `lang` тіліндегі мәтіндері (көпір; аудармасы жоқ болса — түпнұсқа)."""
        ids = sorted(set().union(*(qids(view) for view in views))) if views else []
        if not ids:
            return {}
        return {r["question_id"]: dict(r) for r in await conn.fetch(TASK_ITEMS, ids, lang)}

    async def _localized_view(self, room: Any, players: Sequence[Any], user_id: str, state: dict | None,
                              version: int, lang: str | None = None, conn: Any = None) -> dict:
        """D104: сұраған ойыншының тілінде. Тілі бөлменікімен бірдей не күй жоқ болса — бұрынғыша."""
        viewer = normalize_lang(lang) if lang else (self._player_lang(players, user_id) or self._room_lang(room))
        if not state or viewer == self._room_lang(room):
            return self._view(room, players, user_id, state, version)
        engine = ENGINES[room["game_type"]]
        views = [engine.public_view(state), engine.private_view(state, user_id)]
        if conn is not None:
            texts = await self._texts(conn, views, viewer)
        else:
            async with self._pool.acquire() as own:
                texts = await self._texts(own, views, viewer)
        return self._view(room, players, user_id, state, version, texts)

    async def _broadcast(self, conn: Any, room: Any, players: Sequence[Any], state: dict | None, version: int,
                         status: str) -> None:
        engine = ENGINES[room["game_type"]]
        summary = self._summary(dict(room) | {"status": status}, players, None)
        public_view = engine.public_view(state) if state else None
        public = {"room_id": room["room_id"], "version": version, "status": status, "room": summary,
                  "public": public_view}
        seated = [p for p in players if p["left_at"] is None]
        users = [p["user_id"] for p in seated]
        room_lang = self._room_lang(room)
        # D104: тілі бөлменікінен басқа ойыншыға — жеке арнамен оның тіліндегі ортақ көрініс те (`public`).
        texts: dict[str, dict[str, dict[str, Any]]] = {}
        if state:
            for lang in {normalize_lang(_value(p, "lang") or room_lang) for p in seated} - {room_lang}:
                views = [public_view] + [engine.private_view(state, p["user_id"]) for p in seated]
                try:
                    texts[lang] = await self._texts(conn, views, lang)
                except Exception as exc:  # noqa: BLE001 — аударма жоқ болса, бөлменің тілінде
                    logger.warning("room texts in %s unavailable: %s", lang, type(exc).__name__)
        private = []
        for p in seated:
            uid = p["user_id"]
            mine = engine.private_view(state, uid) if state else {}
            payload: dict[str, Any] = {"room_id": room["room_id"], "version": version}
            lang_texts = texts.get(normalize_lang(_value(p, "lang") or room_lang))
            if lang_texts:
                payload |= {"private": localize(mine, lang_texts), "public": localize(public_view, lang_texts)}
            else:
                payload["private"] = mine
            private.append(json.dumps(payload, ensure_ascii=False))
        await conn.fetchval(Q.BROADCAST, room["room_id"], json.dumps(public, ensure_ascii=False), users, private)

    def _ensure_langs(self, room: Any, langs: Sequence[str]) -> None:
        """D104: колоданың бөлме тілінен басқа тілдердегі аудармасы фонда (кэш, бір рет). Сәтсіз болса — бөлме тілі."""
        scope = _json(room["scope"]) or {}
        ids = [str(d["id"]) for d in scope.get("deck") or [] if d.get("src") == "examiner"]
        # D104: kk та керек болуы мүмкін — ru/en-де құрылған тапсырманың қазақшасы (қазақ түпнұсқаға ештеңе жасалмайды).
        wanted = sorted({normalize_lang(lang) for lang in langs} - {self._room_lang(room)})
        if not ids or not wanted:
            return

        async def run() -> None:
            try:
                examiner = await self._examiner()
                for lang in wanted:
                    await examiner.ensure_translations(ids, lang)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("room translations were not prepared: %s", type(exc).__name__)

        self._spawn(run())

    async def _persist(self, conn: Any, room: Any, players: Sequence[Any], outcome: Outcome,
                       alerts: dict[int, str] | None = None) -> int:
        engine = ENGINES[room["game_type"]]
        state = outcome.state
        version = await conn.fetchval(Q.SAVE_STATE, room["room_id"], json.dumps(state, ensure_ascii=False),
                                      engine.deadline(state))
        await self._write_log(conn, room, outcome.log)
        for entry in outcome.entries:
            await conn.execute(Q.INSERT_DEBATE_ENTRY, room["room_id"], entry["user_id"], entry["round"], entry["text"],
                               entry["moderation"], (alerts or {}).get(entry["round"]))
        if outcome.record:
            await conn.execute(Q.UPSERT_RECORD, outcome.record["user_id"], outcome.record["score"],
                               outcome.record["correct"])
        status = room["status"]
        if outcome.finished:
            status = "finished"
            await conn.execute(Q.SET_STATUS, room["room_id"], status,
                               json.dumps({"results": engine.results(state)}, ensure_ascii=False))
        await self._broadcast(conn, room, players, state, version, status)
        return version

    async def _write_log(self, conn: Any, room: Any, log: Sequence[AnswerLog]) -> None:
        rows = [entry for entry in log if _is_uuid(entry.user_id)]
        if not rows:
            return
        scope = _json(room["scope"]) or {}
        deck = scope.get("deck")
        if deck:
            # D98: журналда сұрақтың көзі де жазылады; D102: және таңдалған нұсқа (типтік қателер, эталон).
            sources = sources_of(deck)
            await conn.execute(INSERT_ANSWERS_SOURCED, room["room_id"], [r.user_id for r in rows],
                               [r.question_id for r in rows], [r.correct for r in rows],
                               [sources.get(r.question_id, "game") for r in rows], [r.option for r in rows])
            bank = [r for r in rows if sources.get(r.question_id) == "examiner"]
            if bank:
                self._spawn(self._record_practice(str(room["room_id"]), room["game_type"],
                                                  scope.get("lang", "kk"), bank))
            return
        await conn.execute(Q.INSERT_ANSWERS, room["room_id"], [r.user_id for r in rows],
                           [r.question_id for r in rows], [r.correct for r in rows])

    def _spawn(self, coro: Any) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def drain(self) -> None:
        """Фондық жазуларды күту (тест пен сервис жабылғанда)."""
        while self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)

    async def _record_practice(self, room_id: str, game: str, lang: str, rows: Sequence[AnswerLog]) -> None:
        """D104: банк тапсырмасы емтихан жағына: көрсетілгені — exposure, жауабы — practice_answers (бағаға кірмейді).
        Ойын транзакциясынан тыс және міндетті емес: қате журналға ғана түседі."""
        entries = [PracticeEntry(r.user_id, r.question_id, None if r.correct is None else int(r.correct),
                                 r.answer_payload() if r.correct is not None else None, lang, room_id, game)
                   for r in rows]
        try:
            examiner = await self._examiner()
            await examiner.record_practice(entries)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — статистика ойынды тоқтатпайды
            logger.warning("practice answers were not recorded: %s", type(exc).__name__)

    async def _locked(self, conn: Any, room_id: str) -> tuple[Any, list[Any]]:
        room = await conn.fetchrow(Q.ROOM_FOR_UPDATE, room_id)
        if room is None:
            raise not_found()
        return room, list(await conn.fetch(Q.PLAYERS, room_id))

    async def _start_engine(self, conn: Any, room: Any, players: Sequence[Any]) -> Outcome:
        engine = ENGINES[room["game_type"]]
        scope = _json(room["scope"]) or {}
        options = engine.settings(_json(room["settings"]) or {})
        infos = [PlayerInfo(p["user_id"], p["seat"], p["display_name"]) for p in players if p["left_at"] is None]
        if room["mode"] == "bot":
            infos.append(PlayerInfo(BOT_ID, 1, BOT_NAME, bot=True))
        ctx = self._ctx(conn, room)
        topics, labels = scope.get("topic_ids") or [], scope.get("labels") or []
        if room["game_type"] == "debate":
            topic = await DbQuestions(conn).debate_topic(topics, [p.user_id for p in infos])
            if topic is None:
                raise GamesError(409, "BANK_EMPTY", "Бұл тақырыптарға дебат тақырыбы әлі дайын емес.")
            outcome = await debate.start(infos, topics, labels, options, ctx, topic=topic)
            outcome.log += [AnswerLog(topic["qid"], p.user_id, None) for p in infos]
            return outcome
        return await engine.start(infos, topics, labels, options, ctx)

    # ------------------------------------------------------------------ «Пәндер» (D102)

    async def subjects(self, lang: str = "kk") -> list[dict[str, Any]]:
        """Банкте тесті бар не оқулығы RAG базасында бар пәндер; `can_generate` — тапшылықты оқулықтан құра ала ма.
        D103: атауы сұраныстың тілінде."""
        return [s.to_json() for s in await self._bank.subjects(lang)]

    async def preview(self, user_id: str, req: PreviewRequest, lang: str = "kk") -> dict[str, Any]:
        """Бөлме ашпай: банкте қанша сұрақ (не карта элементі) бар, ойынға қанша керек, генерация керек пе.
        LLM де, вектор да шақырылмайды (тек метадерек), сондықтан нақты бөлмеде табылғаны одан көп болуы мүмкін."""
        game = req.game_type
        subject_id = _uuid(req.subject_id)
        if game in CARD_GAMES:
            data = await self._bank.card_preview(subject_id, req.topic_query, fmt=deck_format(game),
                                                 need=CARD_MIN[game])
            return {"source": SOURCE, "game": game, **data}
        data = await self._examiner_call(self._bank.preview(user_id, subject_id, req.topic_query,
                                                            needed=MIN_BANK[game], lang=lang,
                                                            formats=task_formats(game)))
        return {"source": SOURCE, **data}

    # ------------------------------------------------------------------ бөлмелер

    async def create_room(self, user_id: str, role: str, req: CreateRoomRequest, lang: str = "kk") -> dict[str, Any]:
        if role not in ("student", "teacher"):
            raise forbidden("Ойын бөлмесін тек оқушы не мұғалім ашады.")
        game = req.game_type
        engine = ENGINES[game]
        if req.mode not in MODES[game]:
            raise GamesError(422, "INVALID_MODE", "Бұл ойында мұндай режим жоқ.")
        if role == "teacher" and req.mode != "multi":
            raise forbidden("Мұғалім ойынға қатыспайды, тек сыныпқа бөлме ашады.")
        try:
            options = engine.settings(req.settings)
        except GameRuleError as exc:
            raise _rule_error(exc) from None
        if game in HIDDEN_GAMES:
            raise GamesError(409, "GAME_UNAVAILABLE", HIDDEN_GAMES[game])
        # D102: колода бөлмені ашатын байланыстан бұрын құрылады (генерация керек болса, LLM шақырылады —
        # ол кезде games_svc байланысы ұсталмайды).
        subject_id = _uuid(req.subject_id)
        # D103: бөлменің тілі — ашқан адамның тілі (сұрақ ортақ арнада бәріне бірдей көрсетіледі).
        lang = normalize_lang(lang)
        if game not in CARD_GAMES and await self._examiner_call(self._bank.needs_generation(
                user_id, subject_id, req.topic_query, min_bank=MIN_BANK[game], lang=lang,
                formats=task_formats(game))):
            # D104: генерация бір минуттан асуы мүмкін — бөлме бірден ашылады, колода фонда құрылады.
            return await self._open_preparing(user_id, role, req, options, subject_id, lang)
        if game in CARD_GAMES:
            deck = await self._deck(self._bank.subject_cards(subject_id, req.topic_query, fmt=deck_format(game),
                                                             need=CARD_MIN[game], lang=lang))
        else:
            deck = await self._deck(self._bank.subject_deck(user_id, subject_id, req.topic_query,
                                                            min_bank=MIN_BANK[game], lang=lang,
                                                            formats=task_formats(game)))
        scope = deck.scope(SOURCE, subject_id=subject_id, book=None)
        async with self._pool.acquire() as conn:
            name = _short_name(await conn.fetchval(Q.DISPLAY_NAME, user_id) or "", 0)
            multi = req.mode == "multi"
            async with conn.transaction():
                room_id = await self._insert_room(conn, game, req.mode, user_id, role, scope, options, multi)
                if role == "student":
                    await conn.execute(Q.INSERT_PLAYER, room_id, user_id, 0, name, lang)
                if not multi:
                    room, players = await self._locked(conn, room_id)
                    outcome = await self._start(conn, room, players)
                    room = await conn.fetchrow(Q.ROOM, room_id)
                    return self._view(room, players, user_id, outcome.state, 1)
            room = await conn.fetchrow(Q.ROOM, room_id)
            players = await conn.fetch(Q.PLAYERS, room_id)
        return self._view(room, players, user_id, None, 0)

    # ------------------------------------------------------------------ D104: фондық дайындау

    async def _open_preparing(self, user_id: str, role: str, req: CreateRoomRequest, options: dict,
                              subject_id: str, lang: str) -> dict[str, Any]:
        """Бөлме «preparing» күйінде ашылады (колодасыз), колода фонда құрылады: дайын болса — lobby (сыныптық) не
        бірден ойын (жеке, ботпен), сәтсіз болса — abandoned (себебімен). Сыныптастар осы кезде де кіре алады."""
        scope = {"source": SOURCE, "subject_id": subject_id, "book": None, "topic_ids": [], "labels": [],
                 "deck": [], "topic_query": clean_query(req.topic_query), "preparing": True,
                 **({"lang": lang} if lang != "kk" else {})}
        multi = req.mode == "multi"
        async with self._pool.acquire() as conn:
            name = _short_name(await conn.fetchval(Q.DISPLAY_NAME, user_id) or "", 0)
            async with conn.transaction():
                room_id = await self._insert_room(conn, req.game_type, req.mode, user_id, role, scope, options, multi,
                                                  status="preparing")
                if role == "student":
                    await conn.execute(Q.INSERT_PLAYER, room_id, user_id, 0, name, lang)
            room = await conn.fetchrow(Q.ROOM, room_id)
            players = await conn.fetch(Q.PLAYERS, room_id)
        self._spawn(self._prepare(room_id, user_id, req, subject_id, lang))
        return self._view(room, players, user_id, None, 0)

    async def _prepare(self, room_id: str, user_id: str, req: CreateRoomRequest, subject_id: str, lang: str) -> None:
        game = req.game_type
        try:
            deck = await asyncio.wait_for(
                self._deck(self._bank.subject_deck(user_id, subject_id, req.topic_query, min_bank=MIN_BANK[game],
                                                   lang=lang, formats=task_formats(game))),
                PREPARE_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except GamesError as exc:
            await self._fail_preparing(room_id, exc.code, exc.message)
            return
        except Exception as exc:  # noqa: BLE001 — оқушыға хабар, журналға себебі
            logger.warning("game room preparation failed: %s", type(exc).__name__)
            await self._fail_preparing(room_id, "PREPARE_FAILED", PREPARE_FAILED)
            return
        scope = deck.scope(SOURCE, subject_id=subject_id, book=None)
        try:
            async with self._pool.acquire() as conn:
                async with conn.transaction():
                    room, players = await self._locked(conn, room_id)
                    if room["status"] != "preparing":
                        return   # бөлме иесі шығып кетті: колода банкте қалады, бөлме жабық
                    await conn.execute(Q.SET_SCOPE, room_id, json.dumps(scope, ensure_ascii=False))
                    room = await conn.fetchrow(Q.ROOM_FOR_UPDATE, room_id)
                    if room["mode"] == "multi":
                        await conn.execute(Q.SET_STATUS, room_id, "lobby", None)
                        await self._broadcast(conn, dict(room) | {"status": "lobby"}, players, None, 0, "lobby")
                    else:
                        await self._start(conn, room, [p for p in players if p["left_at"] is None])
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("game room could not start after preparation: %s", type(exc).__name__)
            await self._fail_preparing(room_id, "PREPARE_FAILED", PREPARE_FAILED)

    async def _fail_preparing(self, room_id: str, code: str, message: str) -> None:
        try:
            async with self._pool.acquire() as conn:
                async with conn.transaction():
                    room, players = await self._locked(conn, room_id)
                    if room["status"] != "preparing":
                        return
                    result = {"error": {"code": code, "message": message}}
                    await conn.execute(Q.SET_STATUS, room_id, "abandoned", json.dumps(result, ensure_ascii=False))
                    await self._broadcast(conn, dict(room) | {"status": "abandoned", "result": result}, players,
                                          None, 0, "abandoned")
        except Exception as exc:  # noqa: BLE001
            logger.warning("failed room preparation was not recorded: %s", type(exc).__name__)

    async def _abandon_stale_preparing(self) -> None:
        """Сервер қайта қосылса, фондық құру жоғалады: ұзақ «дайындалып жатқан» бөлме жабылып, хабар таратылады."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(Q.ABANDON_STALE_PREPARING, PREPARE_STALE_MINUTES)
            for row in rows or []:
                room = await conn.fetchrow(Q.ROOM, row["room_id"])
                players = list(await conn.fetch(Q.PLAYERS, row["room_id"]))
                if room is not None:
                    await self._broadcast(conn, room, players, None, 0, "abandoned")

    @staticmethod
    async def _examiner_call(call: Any) -> Any:
        """Емтихан сервисінің қатесі (пән жоқ, сервис қолжетімсіз) ойынның API қатесіне айналады."""
        try:
            return await call
        except ExaminerError as exc:
            raise GamesError(exc.status, exc.code, exc.message, exc.details, retry_after=exc.retry_after) from None

    async def _deck(self, build: Any) -> Any:
        try:
            return await self._examiner_call(build)
        except BankShort as exc:
            raise GamesError(409, "BANK_EMPTY", f"Бұл таңдауда ойынға {exc.unit} жеткіліксіз: "
                             f"{exc.found} / {exc.needed}. "
                             "Тақырыпты басқаша жазып көріңіз немесе бос қалдырып, бүкіл пәннен ойнаңыз.") from None
        except GenerationLimit:
            raise GamesError(429, "GENERATION_LIMIT", "Бүгін жаңа сұрақ құру шегі бітті. Банкте сұрағы көп "
                             "тақырыпты таңдаңыз не тақырыпты бос қалдырыңыз, ертең қайта көріңіз.") from None

    async def _insert_room(self, conn: Any, game: str, mode: str, user_id: str, role: str, scope: dict,
                           options: dict, multi: bool, *, status: str | None = None) -> str:
        status = status or ("lobby" if multi else "playing")
        for _ in range(CODE_ATTEMPTS if multi else 1):
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6)) if multi else None
            try:
                async with conn.transaction():
                    row = await conn.fetchrow(Q.INSERT_ROOM, game, mode, user_id, role,
                                              json.dumps(scope, ensure_ascii=False), json.dumps(options), code, status)
                    return row["room_id"]
            except asyncpg.UniqueViolationError:
                continue
        raise GamesError(503, "CODE_UNAVAILABLE", "Бөлме кодын жасау мүмкін болмады. Қайталап көріңіз.")

    async def _start(self, conn: Any, room: Any, players: Sequence[Any]) -> Outcome:
        try:
            outcome = await self._start_engine(conn, room, players)
        except GameRuleError as exc:
            raise _rule_error(exc) from None
        engine = ENGINES[room["game_type"]]
        await conn.execute(Q.INSERT_STATE, room["room_id"], json.dumps(outcome.state, ensure_ascii=False),
                           engine.deadline(outcome.state))
        await conn.execute(Q.SET_STATUS, room["room_id"], "playing", None)
        await self._write_log(conn, room, outcome.log)
        started = dict(room) | {"status": "playing", "started_at": room["started_at"] or self._clock()}
        await self._broadcast(conn, started, players, outcome.state, 1, "playing")
        return outcome

    async def join(self, user_id: str, role: str, code: str, lang: str = "kk") -> dict[str, Any]:
        if role != "student":
            raise forbidden("Ойынға тек оқушы қосылады.")
        code = code.strip().upper()
        lang = normalize_lang(lang)   # D104: ойыншының тілі — тапсырма оған осы тілде көрсетіледі
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                room_id = await conn.fetchval(Q.ROOM_BY_CODE, code)
                if room_id is None:
                    raise GamesError(404, "ROOM_NOT_FOUND", "Мұндай кодпен ашық бөлме жоқ.")
                room, players = await self._locked(conn, room_id)
                mine = next((p for p in players if p["user_id"] == user_id), None)
                if mine is not None and mine["left_at"] is None:
                    return await self._localized_view(room, players, user_id, _json(room["state"]),
                                                      room["version"] or 0, lang, conn)
                if room["status"] not in ("lobby", "preparing"):   # D104: дайындалып жатқанда да кіруге болады
                    raise GamesError(409, "ROOM_STARTED", "Ойын басталып кеткен.")
                if room["host_id"] != user_id and not await conn.fetchval(Q.CAN_JOIN, room["host_id"], user_id):
                    raise forbidden("Бұл бөлмеге тек бөлме иесімен бір сыныпта оқитын оқушылар кіре алады.")
                engine = ENGINES[room["game_type"]]
                seated = [p for p in players if p["left_at"] is None]
                if len(seated) >= engine.MAX_PLAYERS:
                    raise GamesError(409, "ROOM_FULL", "Бөлме толы.")
                taken = {p["seat"] for p in players}
                seat = next(s for s in range(6) if s not in taken)
                name = _short_name(await conn.fetchval(Q.DISPLAY_NAME, user_id) or "", seat)
                await conn.execute(Q.INSERT_PLAYER, room_id, user_id, seat, name, lang)
                players = list(await conn.fetch(Q.PLAYERS, room_id))
                await self._broadcast(conn, room, players, None, 0, room["status"])
        self._ensure_langs(room, [lang])
        return self._view(room, players, user_id, None, 0)

    async def room(self, user_id: str, room_id: str, lang: str | None = None) -> dict[str, Any]:
        room_id = _uuid(room_id)
        async with self._pool.acquire() as conn:
            room = await conn.fetchrow(Q.ROOM, room_id)
            if room is None:
                raise not_found()
            players = list(await conn.fetch(Q.PLAYERS, room_id))
            if room["host_id"] != user_id and not any(p["user_id"] == user_id for p in players):
                raise not_found()
            if lang is not None:
                lang = normalize_lang(lang)
                stored = self._player_lang(players, user_id)
                if stored is not None and stored != lang:   # D104: ойыншы тіл баптауын өзгертті
                    await conn.execute(Q.SET_PLAYER_LANG, room_id, user_id, lang)
                    players = list(await conn.fetch(Q.PLAYERS, room_id))
                    self._ensure_langs(room, [lang])
            return await self._localized_view(room, players, user_id, _json(room["state"]), room["version"] or 0,
                                              lang, conn)

    async def start(self, user_id: str, room_id: str, lang: str | None = None) -> dict[str, Any]:
        room_id = _uuid(room_id)
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                room, players = await self._locked(conn, room_id)
                if room["host_id"] != user_id:
                    raise forbidden("Ойынды тек бөлме иесі бастайды.")
                if room["status"] != "lobby":
                    raise GamesError(409, "ROOM_STARTED", "Ойын басталып кеткен.")
                engine = ENGINES[room["game_type"]]
                seated = [p for p in players if p["left_at"] is None]
                if not engine.MIN_PLAYERS <= len(seated) <= engine.MAX_PLAYERS:
                    raise GamesError(409, "NOT_ENOUGH_PLAYERS",
                                     f"Бұл ойынға {engine.MIN_PLAYERS}–{engine.MAX_PLAYERS} ойыншы керек.")
                outcome = await self._start(conn, room, seated)
                room = await conn.fetchrow(Q.ROOM, room_id)
                return await self._localized_view(room, players, user_id, outcome.state, 1, lang, conn)

    async def leave(self, user_id: str, room_id: str) -> dict[str, Any]:
        room_id = _uuid(room_id)
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                room, players = await self._locked(conn, room_id)
                me = next((p for p in players if p["user_id"] == user_id), None)
                is_host = room["host_id"] == user_id
                if me is None and not is_host:
                    raise not_found()
                status = room["status"]
                if status in ("lobby", "preparing"):
                    if is_host:
                        await conn.execute(Q.SET_STATUS, room_id, "abandoned", None)
                        await self._broadcast(conn, room, players, None, 0, "abandoned")
                    else:
                        await conn.execute(Q.DELETE_PLAYER, room_id, user_id)
                        players = [p for p in players if p["user_id"] != user_id]
                        await self._broadcast(conn, room, players, None, 0, status)
                    return {"left": True}
                if status == "playing" and me is not None and me["left_at"] is None:
                    await conn.execute(Q.MARK_LEFT, room_id, user_id)
                    state = _json(room["state"])
                    try:
                        outcome = await ENGINES[room["game_type"]].leave(state, user_id, self._ctx(conn, room))
                    except GameRuleError as exc:
                        raise _rule_error(exc) from None
                    players = list(await conn.fetch(Q.PLAYERS, room_id))
                    await self._persist(conn, room, players, outcome)
                elif me is not None:
                    await conn.execute(Q.MARK_LEFT, room_id, user_id)
                return {"left": True}

    async def act(self, user_id: str, room_id: str, req: ActionRequest, lang: str | None = None) -> dict[str, Any]:
        room_id = _uuid(room_id)
        action = req.payload()
        request_id = str(req.client_request_id)
        moderation: str | None = None
        if action["type"] == "submit":
            # Security audit H4: moderation is a paid model call, so it runs only for a player who is in a
            # playing text game, within the per-user limit. The locked checks below still decide the move.
            await self._check_text_submit(room_id, user_id)
            moderation = await self._moderate(room_id, user_id, action.get("text") or "")
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                room, players = await self._locked(conn, room_id)
                me = next((p for p in players if p["user_id"] == user_id), None)
                if me is None:
                    raise not_found()
                if room["status"] != "playing" or me["left_at"] is not None:
                    raise GamesError(409, "NOT_PLAYING", "Бұл ойын жүріп жатқан жоқ.")
                state = _json(room["state"])
                if remember_request(state, user_id, request_id):
                    return await self._localized_view(room, players, user_id, _json(room["state"]), room["version"],
                                                      lang, conn)
                alerts: dict[int, str] = {}
                if moderation is not None:
                    action["moderation"] = moderation
                    if moderation != "SAFE":
                        alert = await self._alert(conn, room_id, user_id, action.get("text") or "", moderation,
                                                  state.get("round"), game=room["game_type"])
                        if alert:
                            alerts[int(state.get("round") or 1)] = alert
                try:
                    outcome = await ENGINES[room["game_type"]].act(state, user_id, action, self._ctx(conn, room))
                except GameRuleError as exc:
                    raise _rule_error(exc) from None
                version = await self._persist(conn, room, players, outcome, alerts)
                status = "finished" if outcome.finished else room["status"]
                return await self._localized_view(dict(room) | {"status": status}, players, user_id, outcome.state,
                                                  version, lang, conn)

    async def _check_text_submit(self, room_id: str, user_id: str) -> None:
        """Cheap unlocked read before a paid moderation call: a stranger's room is 404 (as everywhere), a room
        that is not playing is 409, a game without text answers is 422, and the user's rate limit applies."""
        async with self._pool.acquire() as conn:
            room = await conn.fetchrow(Q.ROOM, room_id)
            players = list(await conn.fetch(Q.PLAYERS, room_id)) if room is not None else []
        me = next((p for p in players if p["user_id"] == user_id), None)
        if room is None or me is None:
            raise not_found()
        if room["status"] != "playing" or me["left_at"] is not None:
            raise GamesError(409, "NOT_PLAYING", "Бұл ойын жүріп жатқан жоқ.")
        if room["game_type"] not in TEXT_GAMES:
            raise GamesError(422, "VALIDATION_ERROR", "Бұл ойында мәтін жіберілмейді.")
        try:
            rate_limit.limiter.check("games.text", f"user:{user_id}", rate_limit.GAME_TEXT.per_user)
        except rate_limit.RateLimited as exc:
            raise GamesError(429, "RATE_LIMITED", "Тым жиі жазып жатырсың. Сәл күте тұр.",
                             retry_after=exc.retry_after) from None

    async def _moderate(self, room_id: str, user_id: str, text: str) -> str:
        """Дебат мәтіні (D52): код сүзгісі — 422, модерация — санат (ережені бұзса, мәтін қарсыласқа көрсетілмейді)."""
        from ..examiner.session.input_filter import check_code_filter, moderate_text

        problem = check_code_filter(text)
        if problem:
            raise GamesError(422, "TEXT_FILTERED", problem)
        decision = await moderate_text(self._llm(), text, topic_context="тарих пәнінен оқушылар дебаты")
        return decision.category

    @staticmethod
    async def _alert(conn: Any, room_id: str, user_id: str, text: str, category: str, round_no: Any,
                     *, game: str = "debate") -> str | None:
        alert_id = str(uuid.uuid4())
        try:
            async with conn.transaction():
                await conn.execute(Q.ALERT, alert_id, user_id, category, text[:4000],
                                   json.dumps({"room_id": room_id, "game": game, "round": round_no}))
            return alert_id
        except asyncpg.PostgresError as exc:
            logger.warning("games alert was not written: %s", type(exc).__name__)
            return None

    async def my_rooms(self, user_id: str) -> list[dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(Q.MY_ROOMS, user_id)
        return [{"room_id": r["room_id"], "game_type": r["game_type"], "mode": r["mode"], "status": r["status"],
                 "join_code": r["join_code"] if r["status"] in ("lobby", "playing") else None,
                 "is_host": r["is_host"], "players": r["players"], "created_at": r["created_at"].isoformat()}
                for r in rows]

    async def record(self, user_id: str) -> dict[str, Any]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(Q.RECORD, user_id)
        if row is None:
            return {"best_score": None, "best_correct": None, "achieved_at": None}
        return {"best_score": row["best_score"], "best_correct": row["best_correct"],
                "achieved_at": row["achieved_at"].isoformat()}

    # ------------------------------------------------------------------ таймер

    async def sweep_once(self, limit: int = SWEEP_BATCH) -> int:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(Q.DUE, limit)
        done = 0
        for row in rows:
            try:
                done += await self._tick(row["room_id"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — бір бөлменің қатесі қалғандарын тоқтатпайды
                logger.warning("games tick failed for a room: %s", type(exc).__name__)
        return done

    async def _tick(self, room_id: str) -> int:
        judge_job: tuple[int, dict[str, Any]] | None = None
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                room = await conn.fetchrow(Q.ROOM_FOR_UPDATE_NOWAIT, room_id)
                if room is None:
                    return 0
                state = _json(room["state"])
                if room["status"] != "playing" or state is None:
                    await conn.execute(Q.LEASE_DEADLINE, room_id, room["version"], None)
                    return 0
                engine = ENGINES[room["game_type"]]
                due = engine.deadline(state)
                now = self._clock()
                if due is None or due > now:
                    await conn.execute(Q.LEASE_DEADLINE, room_id, room["version"], due)
                    return 0
                if room["game_type"] == "debate" and state.get("phase") == "judging":
                    leased = await conn.fetchval(Q.LEASE_DEADLINE, room_id, room["version"],
                                                 now + timedelta(seconds=JUDGE_LEASE_S))
                    if leased is None:
                        return 0
                    judge_job = (room["version"], state)
                else:
                    players = list(await conn.fetch(Q.PLAYERS, room_id))
                    outcome = await engine.timeout(state, self._ctx(conn, room))
                    await self._persist(conn, room, players, outcome)
                    return 1
        if judge_job is not None:
            await self._judge(room_id, *judge_job)
            return 1
        return 0

    async def _judge(self, room_id: str, version: int, state: dict[str, Any]) -> None:
        verdict = None
        try:
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(Q.DEBATE_REFERENCE, state["topic"]["qid"])
            reference = row["reference_context"] if row else ""
            gateway = self._llm()
            if gateway is not None:
                verdict = await judge_debate(gateway, state["topic"]["statement"], reference,
                                             debate.transcript(state))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — төреші қолжетімсіз болса, кейін қайталанады
            logger.warning("debate judge failed: %s", type(exc).__name__)
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                room = await conn.fetchrow(Q.ROOM_FOR_UPDATE, room_id)
                current = _json(room["state"]) if room else None
                if room is None or room["version"] != version or (current or {}).get("phase") != "judging":
                    return
                players = list(await conn.fetch(Q.PLAYERS, room_id))
                outcome = (debate.apply_verdict(current, verdict) if verdict
                           else debate.judge_failed(current, self._ctx(conn, room)))
                await self._persist(conn, room, players, outcome)

    async def run_sweeper(self, interval: float = SWEEP_INTERVAL_S) -> None:
        loop = asyncio.get_running_loop()
        next_stale = loop.time()
        while True:
            try:
                if loop.time() >= next_stale:
                    next_stale = loop.time() + STALE_CHECK_S
                    await self._abandon_stale_preparing()
                await self.sweep_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — база уақытша қолжетімсіз болса, цикл тоқтамайды
                logger.warning("games sweeper error: %s", type(exc).__name__)
            await asyncio.sleep(interval)

    def start_sweeper(self) -> None:
        if self._sweeper is None or self._sweeper.done():
            self._sweeper = asyncio.create_task(self.run_sweeper())

    async def close(self) -> None:
        await self.drain()
        if self._sweeper is not None:
            self._sweeper.cancel()
            try:
                await self._sweeper
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._sweeper = None
