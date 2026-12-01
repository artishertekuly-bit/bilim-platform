"""Ойын сервисі (geimifikatsiya §5–§7): бөлме, кіру ережесі (D52), әрекет, таймер, хабар тарату (D67), дебат."""

from __future__ import annotations

import asyncio
import json
import random
import unittest
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app import rate_limit
from app.examiner.session.input_filter import ModerationSchema
from app.examiner.session.retrieval import McqAssembly
from app.examiner.session.tasks import TaskAssembly, TaskRef
from app.games.dto import ActionRequest, CreateRoomRequest
from app.games.errors import GamesError
from app.games.judge import JudgeVerdict, SideScore
from app.games.service import GamesService

T0 = datetime(2026, 11, 25, 9, 0, tzinfo=timezone.utc)
SUBJECT = str(uuid.uuid4())
HOST, MATE, STRANGER, TEACHER = (str(uuid.uuid4()) for _ in range(4))
CLASS = str(uuid.uuid4())
OPTIONS = [{"id": x, "text": x.upper()} for x in "abcd"]


def run(coro):
    return asyncio.run(coro)


def exam_rows(subject: str, n: int, *, eras=("Ежелгі дәуір", "Орта ғасырлар", "Жаңа заман"), topic=None,
              tier=None) -> list[dict]:
    """Емтихан банкінің жолдары (импортталған): дәуір мен тақырыпшасы бар, §-ке байланбаған."""
    return [{"question_id": str(uuid.uuid4()), "topic_id": topic, "era": eras[i % len(eras)],
             "subtopic": f"Тақырыпша {i % 5}", "tier": tier or ("X1" if i % 2 else "X2"), "subject": subject,
             "origin": "imported"}
            for i in range(n)]


def matches(row: dict, query: str | None) -> bool:
    """Жалған метадерек іздеуі: тақырып сөздерінің түбірі дәуір не тақырыпшада кездессе."""
    stems = [w[:5] for w in (query or "").casefold().split() if len(w) >= 3]
    text = f"{row.get('era') or ''} {row.get('subtopic') or ''}".casefold()
    return not stems or any(s in text for s in stems)


class FakeExaminer:
    """ExaminerService-тің ойынға керек бөлігі (D102): гибридті іздеу мен тапшылыққа ғана генерация.
    Генерация сұрақты банкке (db.exam_pool) жазады — §-ке байланған, дәуірі жоқ, нақты банктегідей."""

    def __init__(self, db: "FakeDB") -> None:
        self.db = db
        self.calls: list[dict] = []
        self.generated: list[int] = []
        self.translated: list[tuple] = []
        self.used_today = 0
        self.practice: list = []   # D104: емтихан жағына жазылған жаттығу жазбалары

    async def record_practice(self, entries):
        self.practice.extend(entries)
        return sum(e.answered for e in entries), sum(not e.answered for e in entries)

    async def assemble_mcqs(self, student_id, subject_id, query_text, count, *, bank_only=False, tiers=None,
                            taken=(), lang="kk", fill_to=None):
        self.calls.append({"subject": subject_id, "query": query_text, "count": count, "bank_only": bank_only,
                           "fill_to": fill_to})
        pool = [r for r in self.db.exam_pool if r["subject"] == subject_id and (tiers is None or r["tier"] in tiers)
                and matches(r, query_text)]
        chosen = [r["question_id"] for r in pool[:count]]
        from_bank, generated = len(chosen), 0
        if not bank_only:
            missing = max(0, min(count, count if fill_to is None else fill_to) - from_bank)
            if missing:
                fresh = [{"question_id": str(uuid.uuid4()), "topic_id": "hist8#§5", "era": None, "subtopic": None,
                          "tier": "X1", "subject": subject_id, "origin": "generated"} for _ in range(missing)]
                self.db.exam_pool += fresh
                self.generated.append(missing)
                chosen += [r["question_id"] for r in fresh]
                generated = missing
        return McqAssembly(tuple(chosen), from_bank, generated, not (query_text or "").strip())

    async def assemble_tasks(self, student_id, subject_id, query_text, count, *, formats=(), lang="kk",
                             generate=True, cap=12, bank_only=False):
        """D104: аралас жинақтың жалғаны — банктен ойынның форматтары, жетпегені `cap`-қа дейін генерация (тест)."""
        self.calls.append({"subject": subject_id, "query": query_text, "count": count, "bank_only": bank_only,
                           "generate": generate, "cap": cap, "formats": list(formats)})
        pool = [r for r in self.db.exam_pool if r["subject"] == subject_id and r.get("format", "mcq") in formats
                and matches(r, query_text)]
        refs = [TaskRef(r["question_id"], r.get("level", 1), r.get("format", "mcq"), r["tier"], r.get("topic_id"))
                for r in pool[:count]]
        from_bank = len(refs)
        missing = min(cap, max(0, count - from_bank)) if generate else 0
        broad = not (query_text or "").strip()
        if bank_only:
            return TaskAssembly(tuple(refs), from_bank, 0, broad, deficit=missing)
        if missing:
            fresh = [{"question_id": str(uuid.uuid4()), "topic_id": "hist8#§5", "era": None, "subtopic": None,
                      "tier": "X1", "subject": subject_id, "origin": "generated"} for _ in range(missing)]
            self.db.exam_pool += fresh
            self.generated.append(missing)
            refs += [TaskRef(r["question_id"], 1, "mcq", "X1", r["topic_id"]) for r in fresh]
        return TaskAssembly(tuple(refs), from_bank, missing, broad)

    async def on_demand_used_today(self, student_id):
        return self.used_today

    async def ensure_translations(self, question_ids, lang):
        """D103: жетпейтін аудармаларды «жасайды» (db.translations); сан — жаңа аударма."""
        self.translated.append((list(question_ids), lang))
        new = 0
        for qid in question_ids:
            row = next((r for r in self.db.exam_pool if r["question_id"] == qid), None)
            # D104: түпнұсқасы сол тілде тұрған тапсырма аударылмайды (MISSING_TRANSLATIONS: q.lang <> $2)
            if row is None or (qid, lang) in self.db.translations or row.get("lang", "kk") == lang:
                continue
            tag = lang.upper()
            self.db.translations[(qid, lang)] = {
                "era": f"{tag} {row['era']}" if row.get("era") else None,
                "subtopic": f"{tag} {row['subtopic']}" if row.get("subtopic") else None,
                "stem": f"{tag} сұрақ {qid[:4]}?"}
            new += 1
        return new


def examiner_factory(fake: FakeExaminer):
    async def factory():
        return fake
    return factory


class FakeDB:
    """Жадтағы база: сервистің сұраулары `/* games:<атау> */` белгісі бойынша өңделеді."""

    def __init__(self, clock) -> None:
        self.clock = clock
        self.rooms: dict[str, dict] = {}
        self.players: dict[str, list[dict]] = {}
        self.states: dict[str, dict] = {}
        self.questions: list[dict] = []
        self.answers: list[tuple] = []
        self.entries: list[tuple] = []
        self.alerts: list[tuple] = []
        self.records: dict[str, tuple] = {}
        self.broadcasts: list[dict] = []
        self.calls: list[str] = []
        self.paragraphs = {f"t{i}": {"topic_id": f"t{i}", "paragraph_no": str(i), "paragraph_title": f"Тақырып {i}"}
                           for i in range(1, 4)}
        self.classes = {CLASS: TEACHER}
        self.members = {(CLASS, HOST)}
        self.names = {HOST: "Әлия Серікқызы Нұрова", MATE: "Дәулет", STRANGER: "Бөтен"}
        # D102: емтихан банкі (көпір) және RAG базасындағы оқулықтар.
        self.exam_pool: list[dict] = []
        self.bank = [{"subject_id": SUBJECT, "title": "Қазақстан тарихы"}]
        self.textbooks = {SUBJECT: "Қазақстан тарихы"}
        self.subject_names: dict[str, dict[str, str]] = {}   # D103: corpus.subjects атаулары (id → name_*)
        self.rooms_generated_today = 0
        self.options: list = []
        self.translations: dict[tuple[str, str], dict] = {}

    def add_questions(self, n: int = 40, topics=("t1", "t2"), debate: int = 2) -> None:
        options = [{"id": x, "text": x.upper()} for x in "abcd"]
        for i in range(n):
            self.questions.append({"question_id": str(uuid.uuid4()), "kind": "mcq", "topic_id": topics[i % len(topics)],
                                   "paragraph": "§1", "difficulty": 1 + (i // len(topics)) % 3,
                                   "content": json.dumps({"stem": f"Сұрақ {i}?", "options": options}),
                                   "answer_key": json.dumps({"correct_option_id": "b"})})
        for i in range(debate):
            self.questions.append({"question_id": str(uuid.uuid4()), "kind": "debate_topic", "topic_id": topics[0],
                                   "paragraph": "§1", "difficulty": 2,
                                   "content": json.dumps({"statement": f"Тұжырым {i}"}), "answer_key": "{}",
                                   "reference_context": "Оқулық мәтіні"})

    # ----------------------------------------------------------------- көмекші

    def _room(self, room_id: str) -> dict | None:
        room = self.rooms.get(room_id)
        if room is None:
            return None
        state = self.states.get(room_id)
        return room | {"state": state["state"] if state else None, "version": state["version"] if state else None}

    def handle(self, sql: str, args: tuple):
        if "/* subjects:names */" in sql:  # D103: пән атауы сұраныстың тілінде (app/subject_names.py)
            self.calls.append("subject_names")
            return [{"id": s} | names for s, names in self.subject_names.items() if s in args[0]]
        name = sql.split("/* games:", 1)[1].split(" */", 1)[0]
        self.calls.append(name)
        return getattr(self, "q_" + name)(*args)

    # RAG базасы: оқулығы бар пәндер, § атаулары
    def q_rag_subjects(self):
        return [{"subject_id": s, "title": t} for s, t in self.textbooks.items()]

    def q_rag_paragraph_labels(self, topic_ids):
        return [{"topic_id": t, "paragraph_no": "5", "paragraph_title": "Абылай хан"} for t in topic_ids]

    # Supabase: емтихан банкінің оқу көпірі (games.examiner_*)
    def q_bank_subjects(self):
        return [b | {"mcq": sum(1 for r in self.exam_pool if r["subject"] == b["subject_id"])} for b in self.bank]

    def q_examiner_pool(self, subject, topics, patterns, limit):
        rows = [r for r in self.exam_pool if (subject is None or r["subject"] == subject)
                and (topics is None or r["topic_id"] in topics)]
        if patterns:
            stems = [p.strip("%") for p in patterns]
            rows = [r for r in rows if any(s in f"{r['era'] or ''} {r['subtopic'] or ''}".lower() for s in stems)]
        return rows[:limit]

    def _exam_item(self, row):
        return row | {"content": {"stem": f"Емтихан сұрағы {row['question_id'][:4]}?", "options": OPTIONS},
                      "correct_option_id": "b"}

    def q_examiner_meta(self, ids):
        return [dict(r) for r in self.exam_pool if r["question_id"] in ids]

    def q_examiner_items(self, ids):
        return next((self._exam_item(r) for r in self.exam_pool if r["question_id"] in ids), None)

    def q_card_facts_examiner(self, ids):
        return [self._exam_item(r) for r in self.exam_pool if r["question_id"] in ids]

    # D103: көпірдің тілді нұсқасы (games.examiner_mcq_items(ids, lang)) — аударма болса, соның мәтіні
    def _translated(self, row, lang):
        t = self.translations.get((row["question_id"], lang))
        if t is None:
            return self._exam_item(row)
        item = self._exam_item(row)
        return item | {"era": t["era"] or row["era"], "subtopic": t["subtopic"] or row["subtopic"],
                       "content": {"stem": t["stem"], "options": OPTIONS}}

    def q_examiner_meta_lang(self, ids, lang):
        return [{k: v for k, v in self._translated(r, lang).items() if k not in ("content", "correct_option_id")}
                for r in self.exam_pool if r["question_id"] in ids]

    def q_examiner_items_lang(self, ids, lang):
        return next((self._translated(r, lang) for r in self.exam_pool if r["question_id"] in ids), None)

    # D104: games.examiner_task_items(ids, lang) — кез келген код форматы, кілті бөлек (тест — correct_option_id)
    def q_task_items(self, ids, lang):
        rows = []
        for r in self.exam_pool:
            if r["question_id"] not in ids:
                continue
            fmt = r.get("format", "mcq")
            item = self._exam_item(r) if lang == "kk" else self._translated(r, lang)
            content = item["content"] if fmt == "mcq" else r["content"]
            key = {"correct_option_id": item["correct_option_id"]} if fmt == "mcq" else r["key"]
            rows.append({"question_id": r["question_id"], "topic_id": r.get("topic_id"), "era": item.get("era"),
                         "subtopic": item.get("subtopic"), "level": r.get("level", 1), "format": fmt,
                         "tier": r["tier"], "content": content, "key": key, "explanation": r.get("explanation")})
        return rows

    def q_card_facts_lang(self, ids, lang):
        return [self._translated(r, lang) for r in self.exam_pool if r["question_id"] in ids]

    def q_rooms_generated_today(self, uid):
        return self.rooms_generated_today

    def q_display_name(self, uid):
        return self.names.get(uid)

    def q_can_join(self, host, uid):
        for class_id, teacher in self.classes.items():
            if (class_id, uid) in self.members and (teacher == host or (class_id, host) in self.members):
                return True
        return False

    def q_insert_room(self, game, mode, host, role, scope, settings, code, status):
        room_id = str(uuid.uuid4())
        self.rooms[room_id] = {"room_id": room_id, "game_type": game, "mode": mode, "host_id": host,
                               "host_role": role, "scope": scope, "settings": settings, "join_code": code,
                               "status": status, "result": None, "created_at": self.clock(),
                               "started_at": self.clock() if status == "playing" else None, "finished_at": None}
        self.players[room_id] = []
        return {"room_id": room_id, "created_at": self.clock()}

    def q_insert_player(self, room_id, uid, seat, name, lang="kk"):
        self.players[room_id].append({"user_id": uid, "seat": seat, "display_name": name,
                                      "joined_at": self.clock(), "left_at": None, "lang": lang})

    def q_set_player_lang(self, room_id, uid, lang):
        for p in self.players[room_id]:
            if p["user_id"] == uid:
                p["lang"] = lang

    def q_room(self, room_id):
        return self._room(room_id)

    q_room_for_update = q_room
    q_room_tick = q_room

    def q_room_by_code(self, code):
        return next((r["room_id"] for r in self.rooms.values()
                     if r["join_code"] == code and r["status"] in ("preparing", "lobby", "playing")), None)

    def q_set_scope(self, room_id, scope):
        if self.rooms[room_id]["status"] == "preparing":
            self.rooms[room_id]["scope"] = scope

    def q_abandon_stale_preparing(self, minutes):
        stale = [r for r in self.rooms.values() if r["status"] == "preparing"
                 and r["created_at"] < self.clock() - timedelta(minutes=minutes)]
        for room in stale:
            room["status"] = "abandoned"
            room["result"] = json.dumps({"error": {"code": "PREPARE_STALE", "message": "үзілді"}})
        return [{"room_id": r["room_id"]} for r in stale]

    def q_players(self, room_id):
        return sorted((dict(p) for p in self.players.get(room_id, [])), key=lambda p: p["seat"])

    def q_delete_player(self, room_id, uid):
        self.players[room_id] = [p for p in self.players[room_id] if p["user_id"] != uid]

    def q_mark_left(self, room_id, uid):
        for p in self.players[room_id]:
            if p["user_id"] == uid and p["left_at"] is None:
                p["left_at"] = self.clock()

    def q_insert_state(self, room_id, state, deadline):
        self.states[room_id] = {"state": state, "version": 1, "deadline": deadline}

    def q_save_state(self, room_id, state, deadline):
        entry = self.states[room_id]
        entry.update(state=state, version=entry["version"] + 1, deadline=deadline)
        return entry["version"]

    def q_lease(self, room_id, version, deadline):
        entry = self.states.get(room_id)
        if entry is None or entry["version"] != version:
            return None
        entry["deadline"] = deadline
        return version

    def q_set_status(self, room_id, status, result):
        room = self.rooms[room_id]
        room["status"] = status
        if result is not None:
            room["result"] = result

    def q_due(self, limit):
        due = [rid for rid, s in self.states.items() if s["deadline"] is not None and s["deadline"] <= self.clock()]
        return [{"room_id": rid} for rid in due[:limit]]

    def q_my_rooms(self, uid):
        return []

    def q_pick_question(self, topics, viewers, exclude, difficulty):
        pool = [q for q in self.questions if q["kind"] == "mcq" and q["topic_id"] in topics
                and q["question_id"] not in exclude]
        pool.sort(key=lambda q: abs(q["difficulty"] - difficulty))
        return pool[0] if pool else None

    def q_pick_debate_topic(self, topics, viewers):
        return next((q for q in self.questions if q["kind"] == "debate_topic" and q["topic_id"] in topics), None)

    def q_debate_reference(self, qid):
        q = next(q for q in self.questions if q["question_id"] == qid)
        return {"reference_context": q.get("reference_context", ""), "content": q["content"]}

    def q_insert_answers(self, room_id, users, qids, corrects):
        self.answers += list(zip(users, qids, corrects))

    def q_game_items(self, ids):
        return next((q for q in self.questions if q["question_id"] in ids and q["kind"] == "mcq"), None)

    def q_seen(self, viewers, ids):
        return []

    def q_insert_answers_sourced(self, room_id, users, qids, corrects, sources, options):
        self.answers += list(zip(users, qids, corrects))
        self.sources = getattr(self, "sources", []) + list(sources)
        self.options += list(zip(users, qids, options))

    def q_insert_debate_entry(self, room_id, uid, round_no, text, moderation, alert_id):
        self.entries.append((uid, round_no, text, moderation, alert_id))

    def q_alert(self, alert_id, uid, category, text, context):
        self.alerts.append((alert_id, uid, category, text))

    def q_upsert_record(self, uid, score, correct):
        if uid not in self.records or self.records[uid][0] < score:
            self.records[uid] = (score, correct)

    def q_record(self, uid):
        return None

    def q_broadcast(self, room_id, public, users, private):
        self.broadcasts.append({"room_id": room_id, "public": json.loads(public),
                                "private": {u: json.loads(p) for u, p in zip(users, private)}})
        return 1 + len(users)


class FakeConn:
    def __init__(self, db: FakeDB) -> None:
        self.db = db

    async def fetch(self, sql, *args):
        return self.db.handle(sql, args) or []

    async def fetchrow(self, sql, *args):
        result = self.db.handle(sql, args)
        if isinstance(result, list):     # бір сұрау fetch-ке де, fetchrow-ға да (games:task_items)
            return result[0] if result else None
        return result

    async def fetchval(self, sql, *args):
        return self.db.handle(sql, args)

    async def execute(self, sql, *args):
        self.db.handle(sql, args)
        return "OK"

    @asynccontextmanager
    async def transaction(self):
        yield


class FakePool:
    def __init__(self, db: FakeDB) -> None:
        self.conn = FakeConn(db)

    @asynccontextmanager
    async def acquire(self):
        yield self.conn

    # asyncpg.Pool-дағыдай тікелей сұрау (RAG пулы ретінде: § метадерегі)
    async def fetch(self, sql, *args):
        return await self.conn.fetch(sql, *args)

    async def fetchrow(self, sql, *args):
        return await self.conn.fetchrow(sql, *args)

    async def fetchval(self, sql, *args):
        return await self.conn.fetchval(sql, *args)


class FakeGateway:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def complete(self, task, prompt, messages, *, schema=None, variant=None):
        self.calls.append(str(task))
        if schema is ModerationSchema:
            return SimpleNamespace(parsed=ModerationSchema(category="PROFANITY", reason="балағат"))
        if schema is JudgeVerdict:
            score = SideScore(logic=4, facts=3, response=3)
            return SimpleNamespace(parsed=JudgeVerdict(winner="con", pro=SideScore(logic=1, facts=1, response=1),
                                                       con=score, tip_pro="Дерек келтір.", tip_con="Жарайсың.",
                                                       summary="Қарсылас жақ дәлелдірек."))
        raise AssertionError(schema)


class ServiceCase(unittest.TestCase):
    def setUp(self) -> None:
        rate_limit.limiter.reset()  # the text-submit limit is process-wide
        self.now = T0
        self.db = FakeDB(lambda: self.now)
        self.db.add_questions()           # ескі (D98-ге дейінгі) дебат бөлмесі үшін
        self.db.exam_pool = exam_rows(SUBJECT, 40)
        self.gateway = FakeGateway()
        self.examiner = FakeExaminer(self.db)
        self.service = GamesService(FakePool(self.db), gateway=self.gateway, clock=lambda: self.now,
                                    rng=random.Random(5), examiner=examiner_factory(self.examiner))

    def create(self, game="baige", mode="multi", user=HOST, role="student", topic=None, settings=None,
               subject=SUBJECT):
        req = CreateRoomRequest(game_type=game, mode=mode, subject_id=subject, topic_query=topic,
                                settings=settings or {})
        return run(self.service.create_room(user, role, req))

    def act(self, user, room_id, **fields):
        return run(self.service.act(user, room_id, ActionRequest(client_request_id=uuid.uuid4(), **fields)))

    def assert_clean_broadcasts(self):
        for message in self.db.broadcasts:
            text = json.dumps(message["public"], ensure_ascii=False)
            for key in ('"correct"', '"answer_key"', '"reference_context"', '"ships"', '"my_ships"', '"secret"',
                        '"my_cards"'):
                self.assertNotIn(key, text)


class RoomTest(ServiceCase):
    def test_validation(self):
        with self.assertRaises(GamesError) as err:
            self.create(game="checkers", mode="bot", user=TEACHER, role="teacher")
        self.assertEqual(err.exception.status, 403)
        with self.assertRaises(GamesError) as err:
            self.create(game="conquest", mode="bot")
        self.assertEqual(err.exception.code, "INVALID_MODE")
        self.db.textbooks = {}   # оқулығы жоқ пән: тек банк, генерация жоқ
        with self.assertRaises(GamesError) as err:
            self.create(topic="Жоңғар шапқыншылығы")
        self.assertEqual(err.exception.code, "BANK_EMPTY")
        self.assertEqual(self.examiner.generated, [])
        with self.assertRaises(GamesError) as err:
            self.create(subject="not-a-uuid")
        self.assertEqual(err.exception.status, 404)
        with self.assertRaises(GamesError) as err:
            self.create(user=HOST, role="parent")
        self.assertEqual(err.exception.status, 403)

    def test_join_rules_and_start(self):
        view = self.create()
        room_id = view["room"]["room_id"]
        code = view["room"]["join_code"]
        self.assertEqual(len(code), 6)
        self.assertEqual(view["room"]["players"][0]["name"], "Әлия Серікқызы")
        with self.assertRaises(GamesError) as err:
            run(self.service.join(STRANGER, "student", code))
        self.assertEqual(err.exception.status, 403)
        with self.assertRaises(GamesError) as err:
            run(self.service.start(HOST, room_id))
        self.assertEqual(err.exception.code, "NOT_ENOUGH_PLAYERS")
        self.db.members.add((CLASS, MATE))
        joined = run(self.service.join(MATE, "student", code.lower()))
        self.assertEqual(joined["me"]["seat"], 1)
        self.assertEqual(self.db.broadcasts[-1]["public"]["status"], "lobby")
        with self.assertRaises(GamesError):
            run(self.service.start(MATE, room_id))
        started = run(self.service.start(HOST, room_id))
        self.assertEqual(started["room"]["status"], "playing")
        self.assertEqual(started["public"]["phase"], "question")
        message = self.db.broadcasts[-1]
        self.assertEqual(set(message["private"]), {HOST, MATE})
        self.assertEqual(message["private"][MATE]["private"]["riding"], True)
        with self.assertRaises(GamesError) as err:
            run(self.service.join(STRANGER, "student", code))
        self.assertIn(err.exception.code, ("ROOM_STARTED", "FORBIDDEN"))
        self.assert_clean_broadcasts()
        self.assertEqual(len(self.db.answers), 2)  # екеуі де сұрақты көрді

    def test_actions_idempotent_and_logged(self):
        self.db.members.add((CLASS, MATE))
        room_id = self.create()["room"]["room_id"]
        run(self.service.join(MATE, "student", self.db.rooms[room_id]["join_code"]))
        run(self.service.start(HOST, room_id))
        request_id = uuid.uuid4()
        first = run(self.service.act(HOST, room_id, ActionRequest(client_request_id=request_id, type="answer",
                                                                  option="b")))
        again = run(self.service.act(HOST, room_id, ActionRequest(client_request_id=request_id, type="answer",
                                                                  option="b")))
        self.assertEqual(first["version"], again["version"])
        self.assertEqual(first["private"]["my_answer"], "b")
        after = self.act(MATE, room_id, type="answer", option="c")
        self.assertEqual(after["public"]["phase"], "decide")
        self.assertIn((HOST, after["public"]["last"]["qid"], True), self.db.answers)
        self.assertIn((MATE, after["public"]["last"]["qid"], False), self.db.answers)
        with self.assertRaises(GamesError) as err:
            self.act(STRANGER, room_id, type="answer", option="b")
        self.assertEqual(err.exception.status, 404)
        self.assert_clean_broadcasts()

    def test_teacher_room_and_projector_view(self):
        self.db.members.add((CLASS, MATE))
        view = self.create(game="conquest", user=TEACHER, role="teacher", settings={"size": 5})
        room_id = view["room"]["room_id"]
        self.assertEqual(view["room"]["players"], [])
        self.assertTrue(view["room"]["is_host"])
        for uid in (HOST, MATE):
            run(self.service.join(uid, "student", view["room"]["join_code"]))
        with self.assertRaises(GamesError):
            run(self.service.join(STRANGER, "student", view["room"]["join_code"]))
        with self.assertRaises(GamesError) as err:
            run(self.service.start(TEACHER, room_id))
        self.assertEqual(err.exception.code, "NOT_ENOUGH_PLAYERS")  # Әдіс жорығына кемінде 3 ойыншы
        self.db.members.add((CLASS, STRANGER))
        run(self.service.join(STRANGER, "student", view["room"]["join_code"]))
        started = run(self.service.start(TEACHER, room_id))
        self.assertIsNone(started["me"]["seat"])
        self.assertEqual(started["private"], {})
        self.assertEqual(len(started["public"]["cells"]), 25)
        self.assertEqual(set(self.db.broadcasts[-1]["private"]), {HOST, MATE, STRANGER})

    def test_leave_lobby_and_playing(self):
        self.db.members.add((CLASS, MATE))
        room_id = self.create(game="checkers")["room"]["room_id"]
        code = self.db.rooms[room_id]["join_code"]
        run(self.service.join(MATE, "student", code))
        run(self.service.leave(MATE, room_id))
        self.assertEqual([p["user_id"] for p in self.db.players[room_id]], [HOST])
        run(self.service.join(MATE, "student", code))
        run(self.service.start(HOST, room_id))
        run(self.service.leave(MATE, room_id))
        self.assertEqual(self.db.rooms[room_id]["status"], "finished")
        view = run(self.service.room(HOST, room_id))
        self.assertEqual(view["public"]["finish_reason"], "opponent_left")
        host_room = self.create()["room"]["room_id"]
        run(self.service.leave(HOST, host_room))
        self.assertEqual(self.db.rooms[host_room]["status"], "abandoned")

    def test_subject_titles_follow_the_request_language(self):
        self.db.subject_names[SUBJECT] = {"name_kk": "Қазақстан тарихы", "name_ru": "История Казахстана",
                                          "name_en": "History of Kazakhstan"}
        titles = {lang: {s["subject_id"]: s["title"] for s in run(self.service.subjects(lang))}[SUBJECT]
                  for lang in ("kk", "ru", "en")}
        self.assertEqual(titles, {"kk": "Қазақстан тарихы", "ru": "История Казахстана", "en": "History of Kazakhstan"})

    def test_subjects_merge_bank_and_textbooks(self):
        world, info = str(uuid.uuid4()), str(uuid.uuid4())
        self.db.bank.append({"subject_id": world, "title": "Дүниежүзі тарихы"})   # банкі бар, оқулығы жоқ
        self.db.textbooks[info] = "Информатика"                                   # оқулығы бар, банкі бос
        subjects = {s["subject_id"]: s for s in run(self.service.subjects())}
        self.assertEqual(subjects[SUBJECT], {"subject_id": SUBJECT, "title": "Қазақстан тарихы", "mcq": 40,
                                             "can_generate": True})
        self.assertEqual((subjects[world]["mcq"], subjects[world]["can_generate"]), (0, False))
        self.assertEqual((subjects[info]["mcq"], subjects[info]["can_generate"]), (0, True))


class TimerTest(ServiceCase):
    def test_bot_game_runs_on_sweeper(self):
        view = self.create(game="battleship", mode="bot")
        room_id = view["room"]["room_id"]
        self.assertEqual(view["room"]["status"], "playing")
        self.assertEqual(view["public"]["phase"], "placement")
        self.act(HOST, room_id, type="auto_place")
        progressed = 0
        for step in range(12):
            self.now += timedelta(seconds=35)
            progressed += run(self.service.sweep_once())
        self.assertGreater(progressed, 3)
        state = json.loads(self.db.states[room_id]["state"])
        self.assertTrue(state["shots"][HOST] or state["phase"] == "finished")
        self.assert_clean_broadcasts()
        for message in self.db.broadcasts:
            self.assertEqual(set(message["private"]), {HOST})

    def test_solo_baige_record(self):
        room_id = self.create(mode="solo", settings={"stages": 3})["room"]["room_id"]
        for _ in range(3):
            self.now += timedelta(seconds=25)
            run(self.service.sweep_once())
        self.assertEqual(self.db.rooms[room_id]["status"], "finished")
        self.assertEqual(self.db.records[HOST], (0, 0))


class DebateServiceTest(ServiceCase):
    """D102: дебат уақытша жабық — жаңа бөлме ашылмайды, бұрын ашылған бөлме бұрынғыша ойналып, аяқталады."""

    def test_new_debate_rooms_are_closed(self):
        with self.assertRaises(GamesError) as err:
            self.create(game="debate")
        self.assertEqual((err.exception.status, err.exception.code), (409, "GAME_UNAVAILABLE"))

    def start_debate(self):
        self.db.members.add((CLASS, MATE))
        scope = json.dumps({"subject_id": SUBJECT, "book": "hist8", "topic_ids": ["t1", "t2"],
                            "labels": ["§1 Тақырып 1", "§2 Тақырып 2"]}, ensure_ascii=False)
        room_id = self.db.q_insert_room("debate", "multi", HOST, "student", scope, "{}", "DB8TE2", "lobby")["room_id"]
        self.db.q_insert_player(room_id, HOST, 0, "Әлия Серікқызы")
        run(self.service.join(MATE, "student", "DB8TE2"))
        run(self.service.start(HOST, room_id))
        return room_id

    def test_moderation_alert_and_judge(self):
        room_id = self.start_debate()
        with self.assertRaises(GamesError) as err:
            self.act(HOST, room_id, type="submit", text="!!!!!!!")
        self.assertEqual(err.exception.code, "TEXT_FILTERED")
        self.act(HOST, room_id, type="submit", text="Сен сука, мен дұрыспын")
        self.assertEqual(self.db.alerts[0][2], "PROFANITY")
        self.assertEqual(self.db.entries[0][3], "PROFANITY")
        self.assertEqual(self.db.entries[0][4], self.db.alerts[0][0])
        view = self.act(MATE, room_id, type="submit", text="Абылай хан бейбітшілік саясатын жүргізді.")
        self.assertNotIn("сука", json.dumps(view["public"], ensure_ascii=False))
        last = self.db.broadcasts[-1]
        self.assertNotIn("сука", json.dumps(last["public"], ensure_ascii=False))
        self.assertNotIn("сука", json.dumps(last["private"][MATE], ensure_ascii=False))
        self.assertTrue(last["private"][HOST]["private"]["my_entries"][0]["hidden"])  # автор өз мәтінін көреді
        for _ in range(2):
            self.now += timedelta(seconds=301)
            run(self.service.sweep_once())
        state = json.loads(self.db.states[room_id]["state"])
        self.assertEqual(state["phase"], "judging")
        run(self.service.sweep_once())
        self.assertEqual(self.db.rooms[room_id]["status"], "finished")
        final = run(self.service.room(MATE, room_id))
        self.assertEqual(final["public"]["verdict"]["winner"], "con")
        self.assertIn("game_judge", self.gateway.calls)

    def test_moderation_needs_a_seat_in_a_playing_text_game(self):
        """Security audit H4: the paid moderation call runs only after the cheap room checks."""
        room_id = self.start_debate()
        before = len(self.gateway.calls)
        for user, room in ((STRANGER, room_id), (HOST, str(uuid.uuid4()))):
            with self.assertRaises(GamesError) as err:
                self.act(user, room, type="submit", text="Абылай хан бейбітшілік саясатын жүргізді.")
            self.assertEqual(err.exception.status, 404)
        lobby = self.create()["room"]["room_id"]
        with self.assertRaises(GamesError) as err:
            self.act(HOST, lobby, type="submit", text="Абылай хан бейбітшілік саясатын жүргізді.")
        self.assertEqual(err.exception.status, 409)
        run(self.service.join(MATE, "student", self.db.rooms[lobby]["join_code"]))
        run(self.service.start(HOST, lobby))
        with self.assertRaises(GamesError) as err:
            self.act(HOST, lobby, type="submit", text="Абылай хан бейбітшілік саясатын жүргізді.")
        self.assertEqual(err.exception.status, 422)
        self.assertEqual(len(self.gateway.calls), before)

    def test_text_submits_are_rate_limited(self):
        room_id = self.start_debate()
        codes = []
        for _ in range(rate_limit.GAME_TEXT.per_user[0].limit + 1):
            try:
                self.act(HOST, room_id, type="submit", text="Абылай хан бейбітшілік саясатын жүргізді.")
                codes.append("ok")
            except GamesError as exc:
                codes.append(exc.code)
        self.assertEqual(codes[-1], "RATE_LIMITED")
        self.assertNotIn("RATE_LIMITED", codes[:-1])

    def test_client_cannot_set_moderation(self):
        with self.assertRaises(Exception):
            ActionRequest(client_request_id=uuid.uuid4(), type="submit", text="x", moderation="SAFE")


if __name__ == "__main__":
    unittest.main()
