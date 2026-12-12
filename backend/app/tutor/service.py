"""Tutor сервисі: диалог, екі шақыру контуры, бұғат және лимиттер (personarag §5–§7, api §4, D70, D86–D88).

Хабарламаның жолы (бір оқу қадамы — 6 SQL statement, бәрі queries.py-да; VECTOR_HITS пен NODE_CHUNKS — RAG
базасында, қалғаны Supabase-те):
  1. INTAKE: диалог иесі, қайталанған сұраныс, бұғат, лимиттер, тарих; рұқсат болса, екі хабарлама жазылады.
  0. Үміткерлер n1…n8: мәтінде аты аталған түйіндер (aliases.py, жадтағы кэш) + entity векторлары + алдыңғы
     фокус. Іздеу режимі хабарламаға қарай: қысқа жауапта алдыңғы фокус сақталса не «не үйрендік?» болса —
     эмбеддинг те, векторлық іздеу де жоқ; атау табылса — тек оқушы мәтінінің векторы (D87, D88). VECTOR_HITS
     (RAG) → CANDIDATES (Supabase).
  1. Тег қою (кіші модель, Structured Outputs). Онымен қатар GRAPH: үміткерлердің графы мен оқушы күйі.
  2. Кіріс қақпасы (§6, PROMPT_INJECTION қоса) және маршрут (§5) — таза Python (engine.py), БД-сыз.
  3. Контекст: NODE_CHUNKS (кілт сөз басымдығымен) не DIGEST. EMPATHY, INJECTION, META-да оқулық жоқ.
  4. Жауап — stream; жеңіл сценарийлер арзан модельге (`light`). Ағын біткен соң FINALIZE: ағаш
     (compare-and-swap), диалог күйі, жауап және токен лимиті бір statement-те (§3.5): жауап үзілсе, ағаш
     өзгермейді, ал сол client_request_id-мен қайталау қайта есептейді.
Клиент байланысты үзсе де, жауап фондық тапсырмада аяғына дейін жазылады (api §2.5).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import asyncpg

from .. import rag_db
from ..subject_names import subject_titles
from ..llm_gateway import (
    LLMGateway,
    LLMRequestError,
    LLMStreamInterrupted,
    LLMUnavailableError,
    Task,
    get_gateway,
)
from . import engine as E
from . import queries as Q
from . import retrieval as R
from . import visuals as V
from .aliases import AliasCache, AliasIndex, is_short_reply, mentions
from .dto import (
    BlockState,
    Conversation,
    MessagesPage,
    ReviewTopic,
    SendMessageRequest,
    TutorMessage,
    TutorSubject,
)
from .errors import TutorError, not_found
from ..i18n_messages import localize
from ..lang import normalize_lang
from ..translate import translate_query_to_kk
from .prompts import (
    BLOCKED_TEXT,
    CLAIM_NOTE,
    DEFERRAL_NOTE,
    DIRECT_ANSWER_SCENARIOS,
    HOLD_NOTE,
    NO_QUESTION_NOTE,
    NO_TEXTBOOK_SCENARIOS,
    PASTE_NOTE,
    RECENT_ERRORS_NOTE,
    REPLY_PROMPT_REF,
    SCOPE_NOTES,
    SSE_INTERNAL,
    SSE_PENDING,
    SSE_UNAVAILABLE,
    NodeLine,
    build_reply_messages,
    not_in_database_reply,
    reply_variant,
    safety_texts,
    suggestions_for,
    test_item_note,
)
from .reply_filter import ReplyFilter
from .routing import RouterCache, named_subject
from .contracts import DecisionPlan, DomainPack, TurnDiagnostics
from .domain import HISTORY, SubjectSlugs
# GAP-Core Phase A: тарихтың алғышарт ережелері пакетке көшті; бұрынғы атаулар кері үйлесімділік үшін қалады.
from .domain.generic import PREREQ_GRADE_GAP, PREREQ_HUB_FANOUT  # noqa: F401
from .domain.history import (  # noqa: F401
    _CENTURY_RE,
    _ROMAN,
    _YEAR_ANCHOR_RE,
    ANACHRONISM_YEARS,
    PREREQ_EXCLUDED_TYPES,
    TIMELINE_TYPES,
    _roman,
    prereq_eligible,
    time_anchor,
)
from .targets import resolve_targets, target_names
from .trace import build_trace, pending_from, resolve_prev
from .diagnostics import SPECIAL_SCENARIOS, decide, diagnose
from .validation import DEFERRAL_ALLOWED_SCENARIOS, QuestionGuard, chunk_title, filter_visuals, validate_reply
from ..evidence import record_evidence, remediation_topics, tutor_evidence
from ..student_grade import student_grade
from .tags import (
    TAGS_PROMPT_REF,
    Candidate,
    TagSchema,
    apply_help_guard,
    build_tags_messages,
    canonical_fact,
    tags_meta,
    to_tags,
)

logger = logging.getLogger("bilim.tutor")

CONVERSATION_MESSAGES = 30
RATE_LIMIT_PER_MINUTE = 6
COOLDOWN = timedelta(minutes=30)
SECOND_ALERT_WINDOW = timedelta(hours=24)
EPISODIC_K = 4           # жауап промптына соңғы 4 хабарлама (тьютордікі қысқартылып, D88)
GRADE_TTL_S = 600        # D107: оқушы сыныбы мен әлсіз тақырыптарының жадтағы мерзімі
REMEDIATION_LIMIT = 3
REMEDIATION_NOTE = ("The student recently got this topic wrong in an exam or a game: stress the core facts and end "
                    "with 1 question that checks understanding. Never mention the exam or the game.")
HISTORY_ROWS = 6         # тьютордың соңғы сұрағын табу үшін сәл көбірек
PENDING_WAIT_S = 90.0
CHARS_PER_TOKEN = 2.5
DEFAULT_DAILY_TOKENS = 200_000
ALERT_CATEGORIES = frozenset({"TOXIC", "TROLLING", "PROFANITY", "AGGRESSION"})
TUTOR_TAIL_CHARS = 500
STUDENT_VECTOR_NODES = 3
JOINT_VECTOR_NODES = 3
# «Не үйрендім / үйрендік?» — бірінші жақтағы қорытынды сұрауы. «Абылай не үйренді?» сияқты тақырып сұрағы кірмейді.
# D103: ru/en чиптері мен сұраулары да («Что мы изучили?», «What have we learned?»).
_META_RE = re.compile(
    r"не\s+(?:үйрендім|үйрендік|білдім|білдік|өттік)|қорытындыла"
    r"|что\s+мы\s+(?:изучили|выучили|прошли|узнали)|подведи\s+итог"
    r"|what\s+(?:have\s+)?we\s+(?:learned|learnt|covered)|summari[sz]e\s+(?:what|my|our)",
    re.IGNORECASE,
)


def _sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _loads(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else (value or {})


def _rows(value: Any) -> list[Any]:
    return json.loads(value) if isinstance(value, str) else list(value or [])


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


TEST_FOLLOWUP_MAX_WORDS = 8    # тест ұсталғанда атаусыз қысқа сұрау тест түйінінде қалады

# GAP-Core Phase A: байланыс/салыстыру сұрағының мақсаттары (targets.resolve_targets). off — есептелмейді;
# shadow (әдепкі) — есептеліп, meta["gap_targets"]-ке жазылады, маршрут пен контекст өзгермейді; on — қолданылады.
GAP_TARGETS_ENV = "TUTOR_GAP_TARGETS"
# GAP-Core Phase B: үш класты диагностика + сұрақ саясаты (notes) және шығыс/сурет тексерісі (QuestionGuard, сүзгі).
GAP_DIAGNOSTICS_ENV = "TUTOR_GAP_DIAGNOSTICS"
GAP_VALIDATION_ENV = "TUTOR_GAP_VALIDATION"
GAP_TARGETS_MODES = ("off", "shadow", "on")


def gap_flag(env: str) -> str:
    value = os.getenv(env, "shadow").strip().lower()
    return value if value in GAP_TARGETS_MODES else "shadow"


def gap_targets_mode() -> str:
    return gap_flag(GAP_TARGETS_ENV)


def _test_hold(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or _int(value.get("node")) is None:
        return None
    turns = value.get("turns")
    options = value.get("options")
    return {
        "node": value["node"],
        "turns": turns if isinstance(turns, int) and not isinstance(turns, bool) else 0,
        "options": [str(o) for o in options][: E.MAX_OPTIONS] if isinstance(options, list) else [],
    }


def answer_leak_suspect(reply: str, options: Sequence[str]) -> bool:
    """D108: жауапта тест нұсқасының мәтіні бар ма (сөз басынан; қазақша жалғау — «Әбілқайырдың» — да саналады)."""
    text = reply.casefold()
    for option in options:
        value = option.strip().casefold()
        if value and re.search(r"(?<!\w)" + re.escape(value) + (r"(?!\d)" if value[-1:].isdigit() else ""), text):
            return True
    return False


def daily_token_limit() -> int:
    try:
        return max(1, int(os.getenv("TUTOR_DAILY_TOKEN_LIMIT", str(DEFAULT_DAILY_TOKENS))))
    except ValueError:
        return DEFAULT_DAILY_TOKENS


def _message(row: Any) -> TutorMessage:
    return TutorMessage(
        message_id=str(row["message_id"]), role=row["role"], text=row["text"], created_at=row["created_at"],
        visuals=V.visuals_from_meta(row.get("visuals")),
    )


@dataclass
class TurnPlan:
    """2-қадамның нәтижесі: жауап промптына керектің бәрі және ағаш жаңартуының кірісі."""

    scenario: str
    style: str
    gate: str = "NONE"
    status: str | None = None
    focal: int | None = None
    parent: int | None = None
    bridge: int | None = None
    tag_bridge: int | None = None
    paste_suspect: bool = False
    update_focal: bool = False
    nodes: list[NodeLine] = field(default_factory=list)
    chunk_entities: list[str] = field(default_factory=list)
    digest: str | None = None
    notes: list[str] = field(default_factory=list)
    next_state: dict[str, Any] = field(default_factory=dict)
    pair: int | None = None         # GAP-Core Phase A: осы жауапта фокуспен байланыстырылатын екінші мақсат
    coverage: float | None = None   # D105: жауап жаңа фокус түйіннің ақпаратын қаншалық қамтыды (ашу шарты)
    test_item: bool = False         # D105/D108: оқушы тест сұрағын жіберді (кез келген сценарийде танылады)
    test_hold: bool = False         # Red-team C2: осы қадамда тест ұстауы белсенді (жаңа сұрақ не алдыңғысының ізі)
    options: list[str] = field(default_factory=list)   # D108: тест нұсқалары (тыйым тізімі, answer_leak_suspect)


@dataclass
class _Usage:
    """Тәуліктік лимитке жазылатын токен (толық бағамен есептелетіні: кэштен өткен префикс кірмейді)."""

    tokens: int = 0
    recorded: bool = False


@dataclass
class _Turn:
    """INTAKE-тен кейінгі бір қадамның кірісі."""

    student_id: str
    conversation_id: str
    state: dict[str, Any]
    text: str
    history: list[dict[str, Any]]
    lengths: list[int]
    student_message_id: str
    tutor_message_id: str
    subject_id: str | None = None   # диалогтың пәні: корпус оқулары осы пәнмен сүзіледі
    lang: str = "kk"                # D103: оқушының тілі (X-Lang); корпус пен іздеу қазақша қалады


class TutorService:
    def __init__(
        self,
        pool: asyncpg.Pool,
        *,
        rag_pool: asyncpg.Pool | None = None,
        gateway: LLMGateway | None = None,
        clock=None,
        aliases: AliasCache | None = None,
        visuals: V.VisualFinder | None = None,
    ) -> None:
        self._pool = pool
        self._visuals = visuals  # D105: мәтіндік сурет үміткерлері (RAG пулы); None — өшірулі
        # Векторлық іздеу мен чанк мәтіні (RAG_DATABASE_URL); берілмесе — tutor_svc пулының өзі.
        self._rag = rag_pool or pool
        self._gateway_instance = gateway
        self._clock = clock or (lambda: datetime.now(UTC))
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._aliases = aliases or AliasCache(self._load_aliases)
        self._subjects = SubjectSlugs()   # GAP-Core: subject_id → пән пакеті (warm-да жүктеледі)
        self._router = RouterCache(self._rag)   # хабарламаны пәнге бағыттау (оқуға жарайтын пән ≥ 2 болса)

    async def _load_aliases(self) -> list[tuple[str, int, str | None]]:
        async with self._pool.acquire() as conn:
            return await R.alias_rows(conn)

    async def warm(self) -> None:
        """Іске қосылғанда фонда: атаулар индексі бірінші хабарламаны күттірмейді (D88). Пән slug-тары да осында
        бір рет жүктеледі (GAP-Core): оқу қадамына жаңа SQL қосылмайды."""
        await self._aliases.warm()
        await self._subjects.load(self._rag)
        index = await self._aliases.get()
        if index is not None:
            await self._router.warm(self._subjects.with_books(index.books))

    def _gateway(self) -> LLMGateway:
        if self._gateway_instance is None:
            self._gateway_instance = get_gateway()
        return self._gateway_instance

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def close(self) -> None:
        for task in list(self._bg_tasks):
            if not task.done():
                task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self._bg_tasks.clear()
        await self._aliases.close()
        await self._router.close()

    # ============================================================== каталог және диалог

    async def subjects(self, lang: str = "kk") -> list[TutorSubject]:
        """Оқуға жарайтын түйіні бар пәндер: кітаптар Supabase-тен (tutor_nodes), пәні мен сыныбы RAG базасынан.
        D103: пән атауы сұраныстың тілінде, Supabase-тен (RAG базасындағы көшірме ескі болуы мүмкін)."""
        books = [r["book"] for r in await self._pool.fetch(Q.LEARNABLE_BOOKS)]
        if not books:
            return []
        rows = await self._rag.fetch(Q.SUBJECTS, books)
        titles = await subject_titles(self._pool, [r["id"] for r in rows], lang)
        return [TutorSubject(id=r["id"], title=titles.get(r["id"], r["title"]), grade=r["grade"]) for r in rows]

    async def _corpus_subject(self, turn: _Turn) -> str | None:
        """Диалогтың пәні; ол белгісіз болса — Қазақстан тарихы (бұрынғы жалғыз корпус)."""
        if turn.subject_id:
            return turn.subject_id
        return await rag_db.subject_id_for(self._rag)

    def _route(self, turn: _Turn, search: str, index: AliasIndex | None) -> tuple[list[int], dict[str, Any] | None]:
        """Хабарламаның пәні (routing.py): `turn.subject_id` соған ауысады. Қайтарады: сол пәнде аты аталған түйіндер
        және meta жазбасы. Ағымдағы пән — алдыңғы қадамдікі (`state.subject`), ол жоқ болса — диалогтікі. Ешқандай
        түйін атамайтын қысқа жауап («иә», «түсінбедім») пәнді ауыстырмайды."""
        if index is None:
            return [], None
        routable = self._subjects.with_books(index.books)
        if len(routable) < 2:
            return [m.node_id for m in index.match(search)], None
        current = turn.state.get("subject")
        if current not in routable:
            current = turn.subject_id
        router = self._router.get(routable)
        asked = next((s for s in routable if self._subjects.slug_for(s) == named_subject(search)), None)
        chosen, margin = asked or current, 0.0
        if asked is None and router is not None and not (is_short_reply(search) and not index.match(search, limit=1)):
            route = router.route(
                search, current, lambda s: bool(index.match(search, limit=1, books=self._subjects.books_for(s))))
            chosen, margin = route.subject_id, route.margin
        turn.subject_id = chosen
        books = self._subjects.books_for(chosen)
        lexical = [m.node_id for m in index.match(search, books=books or None)]
        return lexical, {"from": self._subjects.slug_for(current), "to": self._subjects.slug_for(chosen),
                         "margin": margin, "subject_id": chosen, "previous": current, "asked": asked is not None}

    async def current_conversation(self, student_id: str, subject_id: str | None = None) -> Conversation:
        """Without `subject_id` (D93) the student has one conversation for every subject: the most recent one,
        or a new one keyed by the main subject (Қазақстан тарихы). The subject of every message is found by `_route`."""
        subjects = await self.subjects()
        if subject_id is not None and not any(s.id == subject_id for s in subjects):
            raise not_found()
        async with self._pool.acquire() as conn:
            conv_id: str | None = None
            if subject_id is None:
                latest = await conn.fetchrow(
                    "/* tutor:latest_conversation */ select conversation_id::text as conversation_id, "
                    "subject_id::text as subject_id from tutor.conversations where student_id = $1::uuid "
                    "order by last_message_at desc nulls last, created_at desc limit 1",
                    student_id,
                )
                if latest is not None:
                    conv_id, subject_id = latest["conversation_id"], latest["subject_id"]
                elif subjects:
                    # Жаңа диалог негізгі пәннен басталады; әр хабарламаның пәнін тьютор өзі анықтайды (_route).
                    default = await rag_db.subject_id_for(self._rag) if len(subjects) > 1 else None
                    subject_id = next((s.id for s in subjects if s.id == default), subjects[0].id)
                else:
                    raise not_found()
            if conv_id is None:
                await conn.execute(
                    "insert into tutor.conversations (student_id, subject_id) values ($1::uuid, $2::uuid) "
                    "on conflict (student_id, subject_id) do nothing",
                    student_id, subject_id,
                )
                conv_id = await conn.fetchval(
                    "select conversation_id::text from tutor.conversations where student_id = $1::uuid "
                    "and subject_id = $2::uuid",
                    student_id, subject_id,
                )
            rows = await conn.fetch(
                """
                select message_id, role, text, created_at, meta -> 'visuals' as visuals from tutor.messages
                where conversation_id = $1::uuid and status = 'complete'
                order by created_at desc, role desc limit $2
                """,
                conv_id, CONVERSATION_MESSAGES,
            )
            until, reason = await self._block(conn, student_id)
        return Conversation(
            conversation_id=conv_id,
            subject=next((s for s in subjects if s.id == subject_id), None),
            messages=[_message(r) for r in reversed(rows)],
            blocked_until=until,
            blocked_reason=reason,
            review_topics=await self._review_topics(student_id),
        )

    async def _review_topics(self, student_id: str) -> list[ReviewTopic]:
        """D107: тьютор әлсіз тақырыпты өзі ұсынады — оқушы «Не үйрендік?» деп сұрағанша күтпейді. § атауы RAG
        базасынан; атауы табылмаған тақырып көрсетілмейді."""
        topics = await self._remediation(student_id)
        if not topics:
            return []
        try:
            rows = await self._rag.fetch(Q.PARAGRAPH_TITLES, [t.node_id for t in topics])
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError) as exc:
            logger.warning("review topic titles unavailable: %s", type(exc).__name__)
            return []
        titles = {r["topic_id"]: r["paragraph_title"] for r in rows if r["paragraph_title"]}
        return [ReviewTopic(topic_id=t.node_id, title=titles[t.node_id]) for t in topics if t.node_id in titles]

    async def messages(self, student_id: str, conversation_id: str, before: str | None, limit: int) -> MessagesPage:
        async with self._pool.acquire() as conn:
            await self._conversation(conn, student_id, conversation_id)
            anchor = None
            if before:
                anchor = await conn.fetchval(
                    "select created_at from tutor.messages where message_id = $1::uuid and conversation_id = $2::uuid",
                    before, conversation_id,
                )
                if anchor is None:
                    raise not_found()
            rows = await conn.fetch(
                """
                select message_id, role, text, created_at, meta -> 'visuals' as visuals from tutor.messages
                where conversation_id = $1::uuid and status = 'complete'
                  and ($2::timestamptz is null or created_at < $2::timestamptz)
                order by created_at desc, role desc limit $3
                """,
                conversation_id, anchor, limit + 1,
            )
        has_more = len(rows) > limit
        return MessagesPage(messages=[_message(r) for r in reversed(rows[:limit])], has_more=has_more)

    async def _conversation(self, conn: Any, student_id: str, conversation_id: str) -> Any:
        row = await conn.fetchrow(
            "select conversation_id::text as conversation_id, subject_id::text as subject_id, state "
            "from tutor.conversations where conversation_id = $1::uuid and student_id = $2::uuid",
            conversation_id, student_id,
        )
        if row is None:
            raise not_found()
        return row

    # ============================================================== бұғат (§6.3, D70)

    async def _block(self, conn: Any, student_id: str) -> tuple[datetime | None, str | None]:
        row = await conn.fetchrow(
            "select blocked_until, blocked_reason from tutor.student_blocks where student_id = $1::uuid", student_id
        )
        if row is None or row["blocked_reason"] is None:
            return None, None
        if row["blocked_reason"] == "cooldown" and row["blocked_until"] <= self._clock():
            return None, None  # таймер бітті: диалог өзі ашылады
        return row["blocked_until"], row["blocked_reason"]

    @staticmethod
    def _raise_blocked(intake: Any) -> None:
        if not intake["blocked"]:
            return
        until, reason = intake["blocked_until"], intake["blocked_reason"]
        raise TutorError(
            423, "TUTOR_BLOCKED", BLOCKED_TEXT[reason],
            {"blocked_until": until.isoformat() if until else None, "blocked_reason": reason},
        )

    @staticmethod
    def _raise_limits(intake: Any, now: datetime) -> None:
        if intake["rate_limited"]:
            first = intake["rate_first_at"]
            wait = 60 - int((now - first).total_seconds()) if first is not None else 60
            raise TutorError(429, "RATE_LIMITED", "Тым жиі жазып жатырсың. Сәл күте тұр.", retry_after=max(1, wait))
        if intake["over_budget"]:
            tomorrow = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
            raise TutorError(
                429, "RATE_LIMITED", "Бүгінгі тьютор лимиті бітті. Ертең қайта жалғастырайық.",
                {"limit": "daily_tokens"}, retry_after=max(60, int((tomorrow - now).total_seconds())),
            )

    async def _hard_alert(
        self, *, turn: _Turn, parsed: TagSchema, category: str, gate: E.Gate, usage: _Usage
    ) -> tuple[datetime | None, str, str]:
        """Дабыл (ALERT) + бұғат, журнал, тұрақты жауап, токен (BLOCK). Дабыл жазылмаса да бұғат сақталады:
        оқушының қауіпсіздігі бірінші (ortaq §5)."""
        now = self._clock()
        alert_id: str | None = str(uuid.uuid4())
        safety = safety_texts(turn.lang)  # D103: тұрақты жауап оқушының тілінде сақталады
        async with self._pool.acquire() as conn:
            try:
                await conn.execute(
                    Q.ALERT, alert_id, turn.student_id, category if category in ALERT_CATEGORIES else "TOXIC",
                    turn.text[:4000],
                    json.dumps({"conversation_id": turn.conversation_id, "message_id": turn.student_message_id}),
                )
            except asyncpg.PostgresError as exc:
                logger.warning("tutor security alert was not written: %s", type(exc).__name__)
                alert_id = None
            row = await conn.fetchrow(
                Q.BLOCK, turn.student_id, now - SECOND_ALERT_WINDOW, now + COOLDOWN, category, alert_id,
                turn.student_message_id, turn.tutor_message_id, safety["cooldown"], safety["teacher"],
                json.dumps({"gate": gate.value, "tags": tags_meta(parsed)}, ensure_ascii=False), now.date(),
                usage.tokens,
            )
        usage.recorded = True
        return row["blocked_until"], row["reason"], row["text"]

    # ============================================================== мұғалім (api §4.1)

    async def _require_teacher_link(self, conn: Any, teacher_id: str, student_id: str) -> None:
        linked = await conn.fetchval(
            """
            select exists (
              select 1 from public.class_members m join public.classes c on c.class_id = m.class_id
              where c.teacher_id = $1::uuid and m.student_id = $2::uuid
            )
            """,
            teacher_id, student_id,
        )
        if not linked:
            raise not_found()

    async def teacher_block_state(self, teacher_id: str, student_id: str) -> BlockState:
        async with self._pool.acquire() as conn:
            await self._require_teacher_link(conn, teacher_id, student_id)
            until, reason = await self._block(conn, student_id)
        return BlockState(student_id=student_id, blocked_until=until, blocked_reason=reason)

    async def teacher_set_block(self, teacher_id: str, student_id: str, *, lock: bool) -> BlockState:
        async with self._pool.acquire() as conn:
            await self._require_teacher_link(conn, teacher_id, student_id)
            async with conn.transaction():
                await conn.execute(
                    """
                    insert into tutor.student_blocks (student_id, blocked_until, blocked_reason, updated_at, updated_by)
                    values ($1::uuid, null, $2, now(), $3::uuid)
                    on conflict (student_id) do update set
                      blocked_until = null, blocked_reason = excluded.blocked_reason,
                      updated_at = now(), updated_by = excluded.updated_by
                    """,
                    student_id, "teacher" if lock else None, teacher_id,
                )
                await conn.execute(
                    "insert into tutor.safety_events (student_id, action, actor_id) values ($1::uuid, $2, $3::uuid)",
                    student_id, "lock" if lock else "unblock", teacher_id,
                )
            until, reason = await self._block(conn, student_id)
        return BlockState(student_id=student_id, blocked_until=until, blocked_reason=reason)

    # ============================================================== лимит (сәтсіз қадамның токені)

    async def _add_tokens(self, student_id: str, tokens: int, day: date) -> None:
        if tokens <= 0:
            return
        try:
            await self._pool.execute(
                """
                insert into tutor.token_usage (student_id, day, tokens) values ($1::uuid, $2, $3)
                on conflict (student_id, day) do update set tokens = tutor.token_usage.tokens + excluded.tokens
                """,
                student_id, day, tokens,
            )
        except asyncpg.PostgresError as exc:
            logger.warning("tutor token usage was not recorded: %s", type(exc).__name__)

    # ============================================================== хабарлама (SSE)

    async def send(self, student_id: str, conversation_id: str, request: SendMessageRequest,
                   lang: str = "kk") -> AsyncIterator[str]:
        lang = normalize_lang(lang)
        text = request.text.strip()
        if not text:
            raise TutorError(400, "VALIDATION_ERROR", "Хабарлама бос.", {"fields": ["text"]})
        request_id = str(request.client_request_id)
        request_hash = _hash(text)
        now = self._clock()

        async with self._pool.acquire() as conn:
            intake = await conn.fetchrow(
                Q.INTAKE, conversation_id, student_id, text, request_id, request_hash, now, now.date(),
                now - timedelta(seconds=60), RATE_LIMIT_PER_MINUTE, daily_token_limit(), HISTORY_ROWS,
            )
            if not intake["conv_ok"]:
                raise not_found()
            if intake["has_prior"]:
                return await self._resume(conn, intake, student_id, conversation_id, text, request_hash, lang)
        self._raise_blocked(intake)
        self._raise_limits(intake, now)
        return self._start(_Turn(
            student_id=student_id, conversation_id=conversation_id, state=_loads(intake["state"]), text=text,
            history=_rows(intake["history"]), lengths=[int(n) for n in _rows(intake["lengths"])],
            student_message_id=intake["student_message_id"], tutor_message_id=intake["tutor_message_id"],
            subject_id=intake["subject_id"], lang=lang,
        ))

    async def _resume(
        self, conn: Any, intake: Any, student_id: str, conversation_id: str, text: str, request_hash: str,
        lang: str = "kk",
    ) -> AsyncIterator[str]:
        """Сол client_request_id қайта келді (сирек жол): дайын жауапты қайталау, генерацияны күту не қайта жасау."""
        if intake["prior_hash"] != request_hash:
            raise TutorError(409, "DUPLICATE_REQUEST", "Бұл сұраныс id-і басқа мәтінмен жіберілген.")
        student_message_id = intake["prior_id"]
        reply = await conn.fetchrow(
            "/* tutor:reply_of */ select message_id::text as message_id, text, status, meta from tutor.messages "
            "where reply_to = $1::uuid and role = 'tutor'",
            student_message_id,
        )
        if reply is not None and reply["status"] == "complete":
            return self._replay(reply)
        if reply is not None and reply["status"] == "pending":
            return self._await_pending(reply["message_id"], lang)
        self._raise_blocked(intake)
        if reply is not None:
            await conn.execute(
                "update tutor.messages set status = 'pending', text = '', meta = '{}'::jsonb, created_at = now() "
                "where message_id = $1::uuid",
                reply["message_id"],
            )
            tutor_message_id = reply["message_id"]
        else:
            tutor_message_id = await conn.fetchval(
                """
                insert into tutor.messages (conversation_id, student_id, role, text, status, reply_to)
                values ($1::uuid, $2::uuid, 'tutor', '', 'pending', $3::uuid)
                returning message_id::text
                """,
                conversation_id, student_id, student_message_id,
            )
        history = await conn.fetch(
            """
            select role, text from tutor.messages
            where conversation_id = $1::uuid and status = 'complete' and message_id <> $2::uuid
            order by created_at desc, role desc limit $3
            """,
            conversation_id, student_message_id, HISTORY_ROWS,
        )
        lengths = await conn.fetch(
            "select char_length(text) as n from tutor.messages where conversation_id = $1::uuid "
            "and role = 'student' and message_id <> $2::uuid order by created_at desc limit 10",
            conversation_id, student_message_id,
        )
        return self._start(_Turn(
            student_id=student_id, conversation_id=conversation_id, state=_loads(intake["state"]), text=text,
            history=[{"role": r["role"], "text": r["text"]} for r in reversed(history)],
            lengths=[int(r["n"]) for r in lengths],
            student_message_id=student_message_id, tutor_message_id=tutor_message_id,
            subject_id=intake["subject_id"], lang=lang,
        ))

    def _start(self, turn: _Turn) -> AsyncIterator[str]:
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        self._spawn(self._produce(queue, turn))

        async def _stream() -> AsyncIterator[str]:
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield _sse(*event)

        return _stream()

    def _replay(self, reply: Any) -> AsyncIterator[str]:
        meta = _loads(reply["meta"])

        async def _gen() -> AsyncIterator[str]:
            blocked = meta.get("blocked")
            if blocked:
                yield _sse("blocked", {**blocked, "message": reply["text"]})
                return
            if reply["text"]:
                yield _sse("token", {"text": reply["text"]})
            yield _sse("done", {"message_id": reply["message_id"], "suggestions": meta.get("suggestions", []),
                                "visuals": V.visuals_from_meta(meta.get("visuals"))})

        return _gen()

    def _await_pending(self, tutor_message_id: str, lang: str = "kk") -> AsyncIterator[str]:
        """Сол сұраныс әлі генерацияланып жатыр (басқа вкладка не үзілген байланыс): бітуін күтеміз."""

        async def _gen() -> AsyncIterator[str]:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + PENDING_WAIT_S
            while loop.time() < deadline:
                row = await self._pool.fetchrow(
                    "select message_id::text as message_id, text, status, meta from tutor.messages "
                    "where message_id = $1::uuid",
                    tutor_message_id,
                )
                if row is None or row["status"] == "failed":
                    break
                if row["status"] == "complete":
                    async for chunk in self._replay(row):
                        yield chunk
                    return
                await asyncio.sleep(0.5)
            yield _sse("error", {"code": "SERVICE_UNAVAILABLE", "message": localize(SSE_PENDING, lang)})

        return _gen()

    async def _produce(self, queue: asyncio.Queue[tuple[str, dict[str, Any]] | None], turn: _Turn) -> None:
        usage = _Usage()
        day = self._clock().date()
        try:
            await self._turn(queue, turn, usage)
        except (LLMUnavailableError, LLMRequestError, LLMStreamInterrupted) as exc:
            logger.warning("tutor turn failed: %s", type(exc).__name__)
            await self._mark_failed(turn.tutor_message_id)
            await queue.put(("error", {"code": "SERVICE_UNAVAILABLE", "message": localize(SSE_UNAVAILABLE, turn.lang)}))
        except Exception as exc:  # noqa: BLE001
            logger.exception("tutor turn unexpected failure: %s", type(exc).__name__)
            await self._mark_failed(turn.tutor_message_id)
            await queue.put(("error", {"code": "INTERNAL_ERROR", "message": localize(SSE_INTERNAL, turn.lang)}))
        finally:
            if not usage.recorded:
                await self._add_tokens(turn.student_id, usage.tokens, day)
            await queue.put(None)

    async def _cached(self, name: str, student_id: str, load: Any) -> Any:
        """D107: оқушыға қатысты баяу өзгеретін дерек GRADE_TTL_S ішінде жадтан — әр қадамға бөлек сұрау жоқ."""
        cache: dict[str, tuple[float, Any]] = self.__dict__.setdefault(f"_{name}_cache", {})
        now = time.monotonic()
        hit = cache.get(student_id)
        if hit is not None and now - hit[0] < GRADE_TTL_S:
            return hit[1]
        value = await load()
        cache[student_id] = (now, value)
        return value

    async def _student_grade(self, student_id: str) -> int | None:
        return await self._cached("grade", student_id,
                                  lambda: student_grade(self._pool, student_id, label="tutor:grade"))

    async def _remediation(self, student_id: str) -> list[Any]:
        """D107: соңғы 14 күнде емтихан мен ойында қате кеткен § (дәлелдер журналынан)."""
        async def load() -> list[Any]:
            async with self._pool.acquire() as conn:
                return await remediation_topics(conn, student_id, limit=REMEDIATION_LIMIT, label="tutor:remediation")
        return await self._cached("remediation", student_id, load)

    async def _mark_failed(self, tutor_message_id: str) -> None:
        try:
            await self._pool.execute(
                "update tutor.messages set status = 'failed' where message_id = $1::uuid and status = 'pending'",
                tutor_message_id,
            )
        except asyncpg.PostgresError:
            pass

    # ============================================================== бір қадам

    async def _turn(self, queue: asyncio.Queue[tuple[str, dict[str, Any]] | None], turn: _Turn, usage: _Usage) -> None:
        gw = self._gateway()
        now = self._clock()
        text = turn.text
        state = turn.state
        prev_focus = _int(state.get("focus"))
        active_bridge = _int(state.get("bridge"))
        recent_styles = tuple(state.get("styles") or ())
        unanswered = int(state.get("unanswered") or 0)
        withheld = _int(state.get("withheld")) or 0
        no_progress = _int(state.get("no_progress")) or 0
        test_hold = _test_hold(state.get("test_hold"))
        held = test_hold["node"] if test_hold is not None else None   # тест ұсталған түйін үміткерден түспейді
        prev_candidates = [i for i in (state.get("candidates") or []) if _int(i) is not None]
        tutor_last = next((h["text"] for h in reversed(turn.history) if h["role"] == "tutor"), "")
        episodic = [(h["role"], h["text"]) for h in turn.history[-EPISODIC_K:]]
        # D103: ru/en-да іздеу (атау, вектор, тегтің кілт сөздері, қазақша эвристикалар) — сұраудың қазақша
        # аудармасымен; жауап моделіне — түпнұсқа мәтін. kk-да аударма мүлде жоқ: search == text.
        search = await translate_query_to_kk(text, turn.lang, gateway=gw) if turn.lang != "kk" else text

        # 0-қадам: үміткерлер. Реті: мәтінде аты аталған түйіндер → оқушы мәтінінің векторы → алдыңғы фокус пен
        # көпір → (қысқа жауапта) алдыңғы үміткерлер → біріккен вектор (§7.1) → алдыңғы фокустың алғышарттары.
        index = await self._aliases.get()
        lexical, route = self._route(turn, search, index)
        meta_like = bool(_META_RE.search(text) or _META_RE.search(search))
        short = is_short_reply(text) and not lexical
        if meta_like or (short and prev_focus is not None):
            mode = "none"      # эмбеддинг те, векторлық іздеу де жоқ (D88)
        elif short:
            mode = "joint"     # тек тьютордың сұрағымен біріккен вектор (D87)
        elif lexical:
            mode = "student"   # атау табылды: екінші векторлық іздеу артық (D88)
        else:
            mode = "both"
        vectors, chunk_vector = await self._vectors(gw, search, tutor_last, mode)
        kept = prev_candidates if short else []
        cdata = R.CandidateData()
        subject_id = await self._corpus_subject(turn)
        # GAP-Core: пәннің пакеті мен кітаптары warm-да жүктелген кэштен (қадамға SQL қосылмайды). Кітаптар белгілі
        # болса, CANDIDATES сол пәнмен шектеледі (Phase C); белгісіз болса — бұрынғы шектелмеген сұрау.
        pack, pack_source = self._subjects.pack_for(turn.subject_id)
        subject_books = self._subjects.books_for(subject_id)
        if not meta_like:
            # Векторлық бөлігі RAG базасында, түйіндері Supabase-те: Supabase қосылымы вектор сұрауын күтпейді.
            cdata = await R.candidates(
                self._pool, [v for _, v in vectors], chunk_vector=chunk_vector,
                explicit_ids=[*lexical, prev_focus, held, active_bridge, *kept], prev_focus=prev_focus,
                subject_id=subject_id, rag=self._rag, books=subject_books,
            )
        kinds = [k for k, _ in vectors]
        by_student = cdata.ranked.get(kinds.index("student") + 1, []) if "student" in kinds else []
        by_joint = cdata.ranked.get(kinds.index("joint") + 1, []) if "joint" in kinds else []
        order = [
            *lexical, *by_student[:STUDENT_VECTOR_NODES], prev_focus, held, active_bridge, *kept,
            *by_joint[:JOINT_VECTOR_NODES], *cdata.prev_prereqs[:2],
            *by_student[STUDENT_VECTOR_NODES:], *by_joint[JOINT_VECTOR_NODES:],
        ]
        ordered: list[int] = []
        for node_id in order:
            if node_id in cdata.nodes and node_id not in ordered:
                ordered.append(node_id)
        ordered = ordered[: R.MAX_CANDIDATES]
        info: dict[int, R.NodeInfo] = {i: cdata.nodes[i] for i in ordered}
        candidates = [
            Candidate(f"n{k + 1}", n.node_id, n.name, n.entity_type, n.grade, n.paragraph_no,
                      fact=canonical_fact(n.description, n.name, n.entity_type))
            for k, n in enumerate(info.values())
        ]
        alias_to_node = {c.alias: c.node_id for c in candidates}

        # 1-қадам: тег, онымен қатар граф пен оқушы күйі (бір барып-қайту, тег уақытының ішінде).
        graph_task = asyncio.create_task(self._graph(turn.student_id, ordered))
        try:
            result = await gw.complete(
                Task.TUTOR_TAGS, TAGS_PROMPT_REF,
                build_tags_messages(candidates, tutor_last, text, kk_text=search if search != text else None),
                schema=TagSchema,
            )
        except BaseException:
            await asyncio.gather(graph_task, return_exceptions=True)  # сұрауды үзбейміз: қосылым таза қалады
            raise
        usage.tokens += max(0, result.input_tokens - result.cached_tokens) + result.output_tokens
        parsed = result.parsed if isinstance(result.parsed, TagSchema) else TagSchema.model_validate_json(result.text)
        # ru/en-да маркерлер түпнұсқада да, қазақша аудармада да ізделеді («не знаю, объясни»).
        guard_text = search if search == text else f"{text}\n{search}"
        tags = apply_help_guard(to_tags(parsed, alias_to_node), guard_text, tutor_asked="?" in tutor_last[-300:])
        graph = await graph_task

        # GAP-Core Phase A: байланыс/салыстыру сұрағының мақсаттары (пәннің басымдығымен, LLM-сіз).
        gap_mode = gap_targets_mode()
        diag =self._diagnose_targets(gap_mode, tags, lexical, info, guard_text, pack) if not meta_like else None
        pair: int | None = None
        if gap_mode == "on" and diag is not None and diag.pair is not None:
            pair = diag.pair
            tags = replace(tags, focal_node=diag.focal, bridge_node=pair)

        # 2-қадам: кіріс қақпасы.
        gate = E.gate(tags)
        if gate is E.Gate.HARD_ALERT:
            until, reason, reply_text = await self._hard_alert(
                turn=turn, parsed=parsed, category=tags.toxicity_category, gate=gate, usage=usage
            )
            blocked = {"blocked_until": until.isoformat() if until else None, "blocked_reason": reason}
            await queue.put(("blocked", {**blocked, "message": reply_text}))
            return

        plan = await self._plan(
            student_id=turn.student_id, tags=tags, gate=gate, info=info, candidates=candidates, graph=graph,
            now=now, prev_focus=prev_focus, recent_styles=recent_styles, unanswered=unanswered, text=text,
            lengths=turn.lengths, prev_recall=_int(state.get("recall")), withheld=withheld,
            no_progress=no_progress, test_hold=test_hold,
            remediation=frozenset(t.node_id for t in await self._remediation(turn.student_id)),
            pair=pair, pack=pack,
        )

        # GAP-Core Phase B: үш класты диагностика және бір сұрақ саясаты. shadow — тек meta; on — <notes>-қа қосылады
        # (бар ескертпелер сөзбе-сөз сақталады, тұрақты SYSTEM префиксі өзгермейді). Жаңа SQL жоқ.
        diag_mode, val_mode = gap_flag(GAP_DIAGNOSTICS_ENV), gap_flag(GAP_VALIDATION_ENV)
        tutor_history = [h["text"] for h in turn.history if h["role"] == "tutor"]
        decided = (self._decide(tags, plan, guard_text, tutor_last, tutor_history, diag)
                   if diag_mode != "off" or val_mode != "off" else None)
        turn_diag, decision = decided if decided is not None else (None, None)
        if diag_mode == "on" and decision is not None and decision.notes:
            plan.notes = [*plan.notes, *decision.notes]
        if (val_mode == "on" and plan.scenario not in SPECIAL_SCENARIOS
                and plan.scenario not in DEFERRAL_ALLOWED_SCENARIOS):
            plan.notes = [*plan.notes, DEFERRAL_NOTE]

        # 3-қадам: контекст. 1-қадамның кілт сөздері — сүзгі емес, басымдық (D87).
        chunks: list[str] = []
        # D105: контекст пен жауап көлемі сұраудың ауқымына қарай (нақты сұрақ — шағын, кең — толық).
        context_scope = R.context_scope(tags.intent, tags.evidence_mode, text, search)
        scope_notes = ([SCOPE_NOTES[context_scope]]
                       if context_scope in SCOPE_NOTES and plan.scenario in DIRECT_ANSWER_SCENARIOS else [])
        shown_visuals = V.shown_ids(state)
        since_visual = V.since_visual(state)
        # Оқушы суретті өзі сұраса, ырғақ (70/30) шетке қойылады, бірақ алдымен сурет нақты дерек бере ме тексеріледі.
        visual_request = self._visuals is not None and V.wants_visual(text, search)
        visual_paced = not visual_request and not V.pace_allows(since_visual)
        visual_candidates: list[V.VisualCandidate] = []
        visual_dropped: dict[str, str] = {}
        per_target: dict[int, int] = {}
        visual_notes: list[str] = []
        terms: list[tuple[str, int]] = []
        if plan.scenario not in NO_TEXTBOOK_SCENARIOS:
            terms = R.keyword_terms(parsed.hl_keywords, parsed.ll_keywords, expand=pack.expand_term)
            # Аты аталған ұғымдар мен алдыңғы фокустың чанктары да кілт сөз бойынша таңдалады (D87).
            extra_entities = [e for i in [*lexical, prev_focus] if i in info for e in info[i].entity_ids]
            limit, max_chars = R.CONTEXT_BUDGETS[context_scope]
            focal_info = info.get(plan.focal) if plan.focal is not None else None
            # GAP-Core Phase A: жұп мақсат (тек `on`) фокуспен бірдей деңгейде ізделеді.
            pair_info = info.get(plan.pair) if plan.pair is not None and focal_info is not None else None
            primary_infos = [n for n in (focal_info, pair_info) if n is not None]
            node_chunk_rows: list[tuple[str, str, int, int]] = []
            if plan.chunk_entities or extra_entities:
                # D105: чанктар граф қашықтығы бойынша (фокус → көрші → басқа); бюджетті фокустың өзі толтыра алады.
                node_chunk_rows = await R.node_chunks(
                    self._rag, plan.chunk_entities, terms, subject_id=subject_id, extra_entity_ids=extra_entities[:40],
                    focal_entity_ids=[e for n in primary_infos for e in n.entity_ids] if primary_infos else (),
                    limit=R.NODE_CANDIDATES,
                )
            chunk_rows = R.compose_chunk_rows(
                node_chunk_rows, cdata.chunks, terms, limit=limit, max_chars=max_chars,
                focal_names=[n.name for n in primary_infos] if primary_infos else (),
                focal_description=focal_info.description if focal_info else "",
                target_names=[target_names(n.name) for n in primary_infos] if pair_info is not None else (),
            )
            chunks = [content for _, content in chunk_rows]
            if primary_infos and (gap_mode != "off" or diag_mode != "off" or val_mode != "off"):
                # Phase C trace: промпттағы чанктардың қаншасы әр мақсатты атайды (тек сан, мәтін жоқ).
                per_target = {
                    n.node_id: sum(1 for c in chunks if any(mentions(c, name) for name in target_names(n.name)))
                    for n in primary_infos
                }
            if self._visuals is not None and chunks and not visual_paced:
                # Промптағы чанктар бірінші, қалған табылғандары кейін (сурет рейтингі осы ретпен).
                prompt_ids = [cid for cid, _ in chunk_rows]
                chunk_ids = list(dict.fromkeys(
                    prompt_ids + [r[0] for r in node_chunk_rows] + [c[0] for c in cdata.chunks]
                ))
                vterms = V.query_terms([t for t, _ in terms], search)
                visual_candidates = await self._find_visuals(
                    subject_id, chunk_ids, vterms, shown_visuals, pool=V.REQUEST_POOL if visual_request else None
                )
                if visual_candidates and val_mode != "off":
                    # GAP-Core Phase B: промпт чанкына не мақсат атауына байланбаған, § тақырыбы сәйкес емес, сұрауға
                    # қайшы («ішкі» ↔ «сыртқы») не соңғы суреттің қайталауы — shadow-да тек meta, on-да алынады.
                    kept_visuals, visual_dropped = filter_visuals(
                        visual_candidates, prompt_ids=prompt_ids,
                        prompt_titles=[t for t in (chunk_title(c) for _, c in chunk_rows) if t],
                        target_names=[name for n in primary_infos for name in target_names(n.name)],
                        # Мақсат атаулары да контекст: «Рсеймен» опечаткасында да «Ресей» шет мемлекет болып танылады.
                        query_texts=list(dict.fromkeys([text, search, *(n.name for n in primary_infos)])), pack=pack,
                        recent_ids=shown_visuals[-2:],
                    )
                    if val_mode == "on":
                        visual_candidates = kept_visuals
                if visual_request:
                    visual_candidates = [c for c in visual_candidates if V.informative(c, prompt_ids, vterms)]
                    visual_notes = [V.REQUEST_NOTE if visual_candidates else V.NO_VISUAL_NOTE]
                visual_candidates = visual_candidates[: V.MAX_CANDIDATES]

        # D105 (гибрид): «бөгде сұрақ па» деген мағыналық шешімді тег моделі (LLM) береді — фокус түйін жоқ, ал ниеті
        # нақты дерек не тақырып сұрау. Бэкенд оны іздеумен бекітеді: тегтің кілт сөзі бірде-бір чанкқа түспесе, жауап
        # моделі шақырылмай, дайын «дерекқорда жоқ» хабары қайтады (жалған жауап та, шығын да жоқ).
        not_in_database = (
            plan.scenario == "GENERAL" and tags.intent in ("FACT_LOOKUP", "TOPIC_EXPLORE")
            and not any(R.keyword_score(chunk, terms) > 0 for chunk in chunks)
        )

        # 4-қадам: жауап ағыны. Жеңіл сценарийлер — арзан модель (D88).
        variant = reply_variant(plan.scenario, context_scope)
        # D108: [[VISUAL:…]], ішкі белгілер мен `**`/`__` клиентке де, сақталатын мәтінге де бармайды.
        tag_filter = ReplyFilter(pack=pack)   # Phase C: пәннің код/формула аралықтары өзгермейді
        # GAP-Core Phase B: сұрақ саясаты ағында (тек on және max_questions == 0 болса мәтінді өзгертеді).
        qguard = QuestionGuard(decision.questions.max_questions if decision is not None else 1,
                               enforce=val_mode == "on")
        messages: list[Any] = []
        if not_in_database:
            visual_candidates = []
            reply_text = not_in_database_reply(turn.lang)
            await queue.put(("token", {"text": reply_text}))
        else:
            # D107: жауап оқушының сыныбына бейімделеді; сыныбы көрсетілмесе — негізгі тақырыптың оқулығының сыныбы.
            grade = await self._student_grade(turn.student_id)
            if grade is None:
                grade = next((n.grade for n in plan.nodes if n.role == "focal" and n.grade), None)
            messages = build_reply_messages(
                scenario=plan.scenario, style=plan.style, nodes=plan.nodes, chunks=chunks, episodic=episodic,
                student_text=text, digest=plan.digest, notes=[*plan.notes, *scope_notes, *visual_notes],
                lang=turn.lang, visuals=[c.prompt_line() for c in visual_candidates], grade=grade,
            )
            started = False
            async for piece in gw.stream(Task.TUTOR_REPLY, REPLY_PROMPT_REF, messages, variant=variant):
                if not piece:
                    continue
                if not started:
                    piece = piece.lstrip()
                    if not piece:
                        continue
                    started = True
                clean = qguard.feed(tag_filter.feed(piece))
                if clean:
                    await queue.put(("token", {"text": clean}))
            tail = qguard.feed(tag_filter.finish()) + qguard.finish()
            if tail:
                await queue.put(("token", {"text": tail}))
            reply_text = qguard.text.rstrip() or "…"
        visual = V.pick(tag_filter.ids, visual_candidates)
        # Жүйелік промпт тұрақты әрі кэштен өтеді: лимитке тек өзгеретін бөлігі мен жауап жазылады.
        dynamic_chars = sum(len(m.content) for m in messages if m.role != "system")
        usage.tokens += math.ceil((dynamic_chars + len(reply_text)) / CHARS_PER_TOKEN)

        if plan.focal is not None and plan.focal in info and plan.focal not in graph.states:
            plan.coverage = round(E.coverage(reply_text, info[plan.focal].description), 2)
        next_state = self._settle_focus(plan, info, reply_text)
        next_state["candidates"] = ordered
        if route is not None:
            # Фокус жаңа пәнге көшпесе (сәлемдесу, шағым), күй ескі пәнде қалады: фокус пен пән бір-біріне сай болады.
            moved = plan.focal is not None or route["previous"] is None or route["asked"]
            next_state["subject"] = route["subject_id"] if moved else route["previous"]
        if visual is not None or shown_visuals:
            next_state["shown_visuals"] = V.remember(shown_visuals, visual.id) if visual else shown_visuals
        since_next = V.next_since(since_visual, visual is not None)
        if since_next is not None:
            next_state["since_visual"] = since_next
        visual_meta = [visual.meta()] if visual is not None else []
        suggestions = suggestions_for(plan.scenario, turn.lang)
        rows, report = self._compute_updates(tags, plan, graph.states, now)
        meta = {
            "gate": plan.gate, "scenario": plan.scenario, "style": plan.style, "status": plan.status,
            "focal": plan.focal, "parent": plan.parent, "bridge": plan.bridge, "paste_suspect": plan.paste_suspect,
            "tags": tags_meta(parsed), "suggestions": suggestions, "mastery": report,
            "candidates": [c.name for c in candidates], "lexical": lexical, "search": mode, "chunks": len(chunks),
            "context_scope": context_scope,
            "variant": variant or "default",
            "prompt_versions": {"tags": TAGS_PROMPT_REF.version, "reply": REPLY_PROMPT_REF.version},
        }
        if turn.lang != "kk":  # D103: kk жазбасы бұрынғыдай; ru/en-да тіл мен іздеудің қазақша сұрауы
            meta["lang"] = turn.lang
            meta["search_kk"] = search[:500]
        if route is not None:
            meta["subject_route"] = {k: route[k] for k in ("from", "to", "margin")}
        if visual_candidates:  # D105
            meta["visual_candidates"] = [c.id for c in visual_candidates]
            meta["visuals"] = visual_meta
        if visual_request:
            meta["visual_request"] = True
        elif visual_paced:
            meta["visual_paced"] = True
        if not_in_database:
            meta["not_in_database"] = True
        if plan.test_item:
            meta["test_item"] = True
        if plan.test_hold:
            meta["test_hold"] = True
        if next_state.get("no_progress"):
            meta["no_progress"] = next_state["no_progress"]
        # GAP-Core Phase C: Phase A/B нәтижелері бір `meta["gap"]` v1 конвертінде (тек код пен id, ≤ 1 KB).
        # Осы қадамның GAP-тары `pending_gaps` болып FINALIZE-тың өз күй жазбасымен келесі қадамға өтеді.
        next_state.pop("pending_gaps", None)
        if gap_mode != "off" or diag_mode != "off" or val_mode != "off":
            gaps_now = turn_diag if turn_diag is not None else diag
            checked = (validate_reply(reply_text, scenario=plan.scenario,
                                      previous_tutor=tutor_history[-1] if tutor_history else "",
                                      question_flags=qguard.flags)
                       if messages and val_mode != "off" else None)
            meta["gap"] = build_trace(
                subject=self._subjects.slug_for(turn.subject_id), pack=pack,
                modes={"targets": gap_mode, "diagnostics": diag_mode, "validation": val_mode},
                diag=gaps_now, decision=decision if diag_mode != "off" else None, scenario=plan.scenario,
                targets_applied=pair is not None, chunks=len(chunks), per_target=per_target,
                visual_dropped=visual_dropped, validation_flags=checked.flags if checked else (),
                prev=resolve_prev(state.get("pending_gaps"), current=gaps_now, tags=tags, text=guard_text),
            )
            pending = pending_from(gaps_now)
            if pending:
                next_state["pending_gaps"] = pending
        # D108: жауап сапасының арзан метрикалары (LLM-сіз).
        meta["question_marks"] = reply_text.count("?") + reply_text.count("？")
        meta["label_stripped"] = tag_filter.label_stripped
        if plan.options:
            meta["options"] = plan.options
            meta["answer_leak_suspect"] = answer_leak_suspect(reply_text, plan.options)
        async with self._pool.acquire() as conn:
            ok = await self._finalize(conn, turn, rows, next_state, reply_text, meta, now.date(), usage.tokens)
        usage.recorded = True
        if not ok:
            await self._slow_finalize(turn, tags, plan, next_state, reply_text, meta, now)
        # D107: оқушының тексерілген пікірі не қатесі — дәлелдер журналына (салмағы 0.70, § кілтімен).
        if plan.update_focal and not plan.paste_suspect and plan.focal in info:
            evidence = tutor_evidence(
                student_id=turn.student_id, node_id=info[plan.focal].topic_id, evidence_mode=tags.evidence_mode,
                arg_depth=tags.arg_depth, error_type=tags.error_type, item_id=turn.tutor_message_id,
                session_id=turn.conversation_id,
            )
            if evidence is not None:
                async with self._pool.acquire() as conn:
                    await record_evidence(conn, [evidence], label="tutor:evidence")
        await queue.put(("done", {"message_id": turn.tutor_message_id, "suggestions": suggestions,
                                  "visuals": V.visuals_from_meta(visual_meta)}))

    @staticmethod
    def _diagnose_targets(
        mode: str, tags: E.Tags, lexical: Sequence[int], info: dict[int, R.NodeInfo], text: str, pack: DomainPack,
    ) -> TurnDiagnostics | None:
        """GAP-Core Phase A. `off` — None. Қате болса да қадам жалғасады (бұрынғы мінез-құлық): бұл диагностика."""
        if mode == "off" or not info:
            return None
        try:
            return resolve_targets(tags, lexical=lexical, info=info, text=text, pack=pack)
        except Exception as exc:  # noqa: BLE001
            logger.warning("tutor target resolution failed: %s", type(exc).__name__)
            return None

    @staticmethod
    def _decide(tags: E.Tags, plan: TurnPlan, text: str, tutor_last: str, tutor_history: list[str],
                base: TurnDiagnostics | None) -> tuple[TurnDiagnostics, DecisionPlan] | None:
        """GAP-Core Phase B. Қате болса да қадам бұрынғыдай жалғасады: бұл диагностика."""
        try:
            diagnostics = diagnose(tags, text=text, tutor_last=tutor_last, tutor_history=tutor_history, base=base)
            return diagnostics, decide(diagnostics, plan, tutor_last=tutor_last)
        except Exception as exc:  # noqa: BLE001
            logger.warning("tutor gap diagnostics failed: %s", type(exc).__name__)
            return None

    async def _find_visuals(
        self, subject_id: str | None, chunk_ids: list[str], terms: list[str], shown: list[str],
        *, pool: int | None = None,
    ) -> list[V.VisualCandidate]:
        """Сурет — қосымша: кесте жоқ не база баяу болса да, жауап суретсіз жалғасады."""
        assert self._visuals is not None
        try:
            return await self._visuals.find(subject_id, chunk_ids, terms, shown, pool=pool)
        except Exception as exc:  # noqa: BLE001
            logger.warning("tutor visual lookup failed: %s", type(exc).__name__)
            return []

    async def _vectors(
        self, gw: LLMGateway, text: str, tutor_last: str, mode: str
    ) -> tuple[list[tuple[str, list[float]]], int]:
        """Бір эмбеддинг шақыруы: `student` — оқушы мәтінінің өзі, `joint` — тьютордың соңғы сұрағымен бірге (§7.1).
        Қайтарады: [(түрі, вектор)] және чанк ізделетін вектордың реті (1-ден; біріккені болса — сол)."""
        if mode == "none":
            return [], 0
        tail = tutor_last.strip()[-TUTOR_TAIL_CHARS:]
        joint_text = f"{tail}\n{text}" if tail else text
        if mode == "joint":
            inputs = [("joint", joint_text)]
        elif mode == "student":
            inputs = [("student", text)]
        else:
            inputs = [("student", text)] + ([("joint", joint_text)] if tail else [])
        try:
            vectors = await gw.embed([t for _, t in inputs], model_key="corpus")
        except (LLMUnavailableError, LLMRequestError, ValueError) as exc:
            logger.warning("tutor embedding failed: %s", type(exc).__name__)
            return [], 0
        pairs = [(kind, vec) for (kind, _), vec in zip(inputs, vectors)]
        kinds = [k for k, _ in pairs]
        return pairs, (kinds.index("joint") + 1 if "joint" in kinds else 1) if pairs else 0

    async def _graph(self, student_id: str, node_ids: list[int]) -> R.GraphData:
        if not node_ids:
            return R.GraphData()
        async with self._pool.acquire() as conn:
            return await R.graph(conn, student_id, node_ids)

    @staticmethod
    def _settle_focus(plan: TurnPlan, info: dict[int, R.NodeInfo], reply_text: str) -> dict[str, Any]:
        """Келесі фокус (D87): 5, 6А, 9-сценарийлерде фокус аталық не көпір түйінге ауысады, бірақ тек жауап
        шынымен сол ұғымға бұрылса. textbook_order алғышарттары әлі тексерілмеген, сондықтан жауапта аталмаған
        аталыққа көшу диалогты бөтен тақырыпқа апарады («Абылай хан» → «Ресей»)."""
        state = dict(plan.next_state)
        if plan.parent is not None and state.get("focus") == plan.parent:
            parent = info.get(plan.parent)
            if parent is None or not mentions(reply_text, parent.name):
                state["focus"] = plan.focal
        if plan.bridge is not None and state.get("bridge") == plan.bridge:
            bridge = info.get(plan.bridge)
            if bridge is None or not mentions(reply_text, bridge.name):
                state["bridge"] = None
        return state

    # ============================================================== ағашты жазу (§3.5)

    @staticmethod
    def _compute_updates(
        tags: E.Tags, plan: TurnPlan, states: dict[int, E.NodeState], now: datetime
    ) -> tuple[list[tuple[int, E.NodeState, datetime | None]], dict[str, Any]]:
        """Жаңа күйлер: (node_id, жаңа күй, күтілетін last_interaction — compare-and-swap үшін)."""
        if plan.focal is None or plan.gate != "NONE":
            return [], {}
        rows: list[tuple[int, E.NodeState, datetime | None]] = []
        report: dict[str, Any] = {}
        if plan.update_focal:
            before = states.get(plan.focal)
            # D105: тек тьютор түсіндірген жаңа түйін ақпаратының ≥ 70%-ы жауапта болса ғана «танысты» деп ашылады.
            thin = (before is None and plan.coverage is not None and plan.coverage < E.COVERAGE_MIN
                    and E.opens_by_exposure(tags))
            after = None if thin else E.update_node(before, tags, now=now, paste_suspect=plan.paste_suspect)
            if after is not None:
                rows.append((plan.focal, after, before.last_interaction if before else None))
            report["focal"] = {
                "before": round(E.effective_mastery(before, now), 4) if before else None,
                "after": after.mastery if after else None,
            }
            if plan.coverage is not None:
                report["focal"]["coverage"] = plan.coverage
        if plan.tag_bridge and plan.tag_bridge != plan.focal:
            before = states.get(plan.tag_bridge)
            after = E.update_node(before, tags, now=now, weight=E.W_BRIDGE, paste_suspect=plan.paste_suspect)
            if after is not None:
                rows.append((plan.tag_bridge, after, before.last_interaction if before else None))
            report["bridge"] = {"after": after.mastery if after else None}
        return rows, report

    @staticmethod
    async def _finalize(
        conn: Any, turn: _Turn, rows: Sequence[tuple[int, E.NodeState, datetime | None]],
        next_state: dict[str, Any], reply_text: str, meta: dict[str, Any], day: date, tokens: int,
    ) -> bool:
        row = await conn.fetchrow(
            Q.FINALIZE, turn.student_id,
            [r[0] for r in rows], [r[1].mastery for r in rows], [r[1].bloom_level for r in rows],
            [r[1].review_count for r in rows], [r[1].fail_streak for r in rows], [r[1].error_type for r in rows],
            [r[1].last_interaction for r in rows], [r[2] for r in rows],
            turn.conversation_id, json.dumps(next_state), turn.tutor_message_id, reply_text[:8000],
            json.dumps(meta, ensure_ascii=False, default=str), day, tokens,
        )
        return bool(row["ok"])

    async def _slow_finalize(
        self, turn: _Turn, tags: E.Tags, plan: TurnPlan, next_state: dict[str, Any], reply_text: str,
        meta: dict[str, Any], now: datetime,
    ) -> None:
        """Compare-and-swap сәтсіз болды (сол оқушының параллель қадамы ағашты өзгертті): жолдар FOR UPDATE-пен
        құлыпталып, ΔM жаңа күйден қайта есептеледі. Токен FINALIZE-та жазылып қойған."""
        ids = [plan.focal] + ([plan.tag_bridge] if plan.tag_bridge and plan.tag_bridge != plan.focal else [])
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                locked = await R.states(conn, turn.student_id, ids, lock=True)
                rows, report = self._compute_updates(tags, plan, locked, now)
                meta["mastery"] = report
                for node_id, after, _ in rows:
                    await R.save_state(conn, turn.student_id, node_id, after)
                await conn.execute(
                    "update tutor.conversations set state = $2::jsonb, last_message_at = now() "
                    "where conversation_id = $1::uuid",
                    turn.conversation_id, json.dumps(next_state),
                )
                await self._complete(conn, turn.tutor_message_id, reply_text, meta)

    async def _complete(self, conn: Any, tutor_message_id: str, text: str, meta: dict[str, Any]) -> None:
        await conn.execute(
            "update tutor.messages set text = $2, status = 'complete', meta = $3::jsonb, created_at = now() "
            "where message_id = $1::uuid",
            tutor_message_id, text[:8000], json.dumps(meta, ensure_ascii=False, default=str),
        )

    # ============================================================== маршрут (БД-сыз, тек META-да дайджест)

    async def _plan(
        self,
        *,
        student_id: str,
        tags: E.Tags,
        gate: E.Gate,
        info: dict[int, R.NodeInfo],
        candidates: Sequence[Candidate],
        graph: R.GraphData,
        now: datetime,
        prev_focus: int | None,
        recent_styles: tuple[str, ...],
        unanswered: int,
        text: str,
        lengths: list[int],
        prev_recall: int | None = None,
        remediation: frozenset[str] = frozenset(),
        withheld: int = 0,
        no_progress: int = 0,
        test_hold: dict[str, Any] | None = None,
        pair: int | None = None,
        pack: DomainPack = HISTORY,
    ) -> TurnPlan:
        """2-қадам: маршрут пен контекст түйіндері. Граф пен күй GRAPH-тан келді; ағаш мұнда жазылмайды (§3.5).
        `pack` — пәннің ережелері (алғышарт сүзгісі); `pair` — GAP-Core Phase A жұп мақсаты (тек `on`).
        Тікелей шақыру (тесттер) үшін әдепкі пакет — тарих, бұрынғы мінез-құлықпен бірдей."""
        alias = {c.node_id: c.alias for c in candidates}
        next_unanswered = E.next_unanswered(unanswered, tags)
        st = graph.states
        prereq = graph.prereqs
        test_hold = _test_hold(test_hold)
        # Red-team H3: кіріс қақпасы мен фокуссыз хабарлама санауыштар мен тест ұстауын нөлдемейді — әйтпесе
        # «Шаршадым» сияқты бір хабарлама жауапты ұстау циклінің шығу жолын қайта-қайта жабады.
        kept = {"withheld": withheld, "no_progress": no_progress, "test_hold": test_hold}

        def eligible(node_id: int, p: int) -> bool:
            if p not in info or node_id not in info:
                return False
            return pack.prereq_eligible(info[node_id], info[p], graph.fanout.get(p, 0))

        def node_line(node_id: int, role: str, with_prereqs: bool = True) -> NodeLine:
            node = info[node_id]
            name = alias.setdefault(node_id, f"n{len(alias) + 1}")
            return NodeLine(
                alias=name, name=node.name, code=E.state_code(name, st.get(node_id), now), role=role,
                description=node.description, grade=node.grade, paragraph_no=node.paragraph_no,
                # D105: алғышарттар атауымен (id жауап промптына бармайды), ең көбі 3; H4 сүзгісінен өткендері ғана.
                prerequisites=tuple(info[p].name for p in prereq.get(node_id, []) if eligible(node_id, p))[:3]
                if with_prereqs else (),
            )

        if gate is E.Gate.PROMPT_INJECTION:
            # Рөл сақталады, оқулық пен түйін сипаттамасы берілмейді, ағаш өзгермейді (D87).
            route = E.special_route("INJECTION", recent_styles)
            return TurnPlan(
                scenario=route.scenario, style=route.style, gate=gate.value,
                next_state=self._next_state(prev_focus, None, recent_styles, route.style, next_unanswered, **kept),
            )
        if gate is E.Gate.META_REFLECTION:
            route = E.special_route("META", recent_styles)
            async with self._pool.acquire() as conn:
                digest = await R.digest(conn, student_id, now)
            return TurnPlan(
                scenario=route.scenario, style=route.style, gate=gate.value, digest=digest,
                next_state=self._next_state(prev_focus, None, recent_styles, route.style, next_unanswered, **kept),
            )
        if gate is E.Gate.OPEN_EMPATHETIC_DIALOG:
            route = E.special_route("EMPATHY", recent_styles)
            return TurnPlan(
                scenario=route.scenario, style=route.style, gate=gate.value,
                next_state=self._next_state(prev_focus, None, recent_styles, route.style, next_unanswered, **kept),
            )

        focal = tags.focal_node
        if focal is None and prev_focus in info and (
                (tags.alignment == 1 and tags.intent == "ANSWER") or tags.warm_help):
            focal = prev_focus
        # Live check D110: тест ұсталып тұрғанда жаңа атауы жоқ қысқа сұрау («Тек жылын айтшы, тексеремін») тест
        # түйінінде қалады. Әйтпесе GENERAL «дерекқорда мәлімет жоқ» дейді.
        if (focal is None and test_hold is not None and test_hold["turns"] > 0 and test_hold["node"] in info
                and tags.intent != "SMALL_TALK" and len(text.split()) <= TEST_FOLLOWUP_MAX_WORDS):
            focal = test_hold["node"]
        if focal is None or focal not in info:
            route = E.special_route("GENERAL", recent_styles)
            nodes = [node_line(c.node_id, "candidate", with_prereqs=False) for c in candidates[:4]]
            return TurnPlan(
                scenario=route.scenario, style=route.style, nodes=nodes,
                next_state=self._next_state(prev_focus, None, recent_styles, route.style, next_unanswered, **kept),
            )

        # Red-team M1: фокус түйін ауысса, ұстау мен прогрессіз қатар жаңа тақырыпқа ауыспайды.
        if prev_focus is not None and focal != prev_focus:
            withheld, no_progress = 0, 0
        no_progress = E.next_no_progress(no_progress, tags, text)
        # Red-team C2: тест сұрағы түйінге байланады және сол түйін бойынша келесі TEST_HOLD_TURNS қадамда да
        # жауап ұсталады («Сонда C ма?», «Тек жылын айтшы»). Тақырып ауысса — ұстау түседі.
        test_item = E.is_test_item(text)
        if test_item:
            options = E.option_values(text)
            test_active = True
            next_hold: dict[str, Any] | None = {"node": focal, "turns": E.TEST_HOLD_TURNS, "options": options}
        elif test_hold is not None and test_hold["node"] == focal and test_hold["turns"] > 0:
            options = list(test_hold["options"])
            test_active = True
            left = test_hold["turns"] - 1
            next_hold = {"node": focal, "turns": left, "options": options} if left > 0 else None
        else:
            options, test_active, next_hold = [], False, None

        focal_prereqs = prereq.get(focal, [])
        deps = graph.deps.get(focal, [])
        info.update({i: graph.nodes[i] for i in [*focal_prereqs, *deps] if i not in info and i in graph.nodes})

        focal_state = st.get(focal)
        m_eff = E.effective_mastery(focal_state, now)
        paste = E.paste_suspect(text, lengths)
        update_focal = not (tags.alignment == 0 and focal == prev_focus)
        new_focal = E.update_node(focal_state, tags, now=now, paste_suspect=paste) if update_focal else None
        fail_streak = new_focal.fail_streak if new_focal else (focal_state.fail_streak if focal_state else 0)
        status = E.node_status(focal_state, m_eff, tags.error_type)

        m_new = None
        if (status is E.Status.UNSEEN and new_focal is not None and tags.error_type == "NONE"
                and tags.evidence_mode == "ACTIVE_CLAIM" and E.GAMMA_ARG.get(tags.arg_depth, 0.0) > 0):
            m_new = new_focal.mastery

        prereq_in_tree = [p for p in focal_prereqs if eligible(focal, p)]
        parent = min(prereq_in_tree, key=lambda p: E.effective_mastery(st.get(p), now), default=None)
        parent_m = E.effective_mastery(st.get(parent), now) if parent is not None else None

        def unmastered(node_id: int) -> bool:
            return node_id != focal and node_id in info and E.effective_mastery(st.get(node_id), now) < E.MASTERED_MIN

        bridge = next(
            (n for n in [tags.bridge_node, *deps, *(c.node_id for c in candidates)] if n is not None and unmastered(n)),
            None,
        )

        # Оқушы көрген түйін = ағашта жолы бар түйін. Байланыстыру мен <nodes> үміткерлері тек солардан (D105).
        neighbors = [n for n in [*(c.node_id for c in candidates), *focal_prereqs, *deps] if n != focal]
        known_neighbor = any(n in st for n in neighbors)

        last_seen = focal_state.last_interaction if focal_state is not None else None
        # D107: тақырыптан жақында емтиханда/ойында қате кетсе — бұл маршруттың қате сериясына бір қадам қосылады
        # (ағашқа жазылмайды) және жауапқа ескерту беріледі.
        remediate = info[focal].topic_id in remediation if info[focal].topic_id else False
        route = E.route(E.RouteInput(
            status=status, tags=tags, m_new=m_new, fail_streak=fail_streak + int(remediate),
            has_prerequisite=parent is not None, parent_m_eff=parent_m, bridge_available=bridge is not None,
            known_neighbor=known_neighbor, unanswered_questions=unanswered, recent_styles=recent_styles,
            recall_pending=prev_recall is not None and prev_recall == focal,
            recently_seen=last_seen is not None and now - last_seen < E.RECALL_MIN_GAP,
            withheld_streak=withheld, no_progress_streak=no_progress, test_hold=test_active,
        ))
        # D105: тест сұрағы көшірілсе, тікелей жауап беретін сценарий жетелеуге (4) ауысады — модель тануын күтпейміз.
        # D108: тест сұрағы кез келген сценарийде танылады (ескертпе мен нұсқалар тізімі бәрінде беріледі).
        # Red-team C2: тест ұстауының келесі қадамдарында да.
        if test_active and route.scenario in DIRECT_ANSWER_SCENARIOS:
            route = replace(route, scenario="4", graph_action="STAY",
                            style=E.apply_rhythm(E.SCENARIO_STYLE["4"], recent_styles))
        elif tags.warm_help and not test_active:
            # Red-team C3: шаршап тұрып түсіндіруді сұраса — жылы бір сөйлем және оқулықтан 2–3 нақты дерек, сұрақсыз.
            route = replace(route, scenario="EMPATHY_HELP", graph_action="STAY",
                            style=E.apply_rhythm(E.SCENARIO_STYLE["EMPATHY_HELP"], recent_styles))

        roles: dict[int, str] = {focal: "focal"}
        if route.graph_action == "BACKWARD" and parent is not None:
            roles[parent] = "parent"
        if route.graph_action == "FORWARD" and bridge is not None:
            roles[bridge] = "bridge"
        pair = pair if pair is not None and pair != focal and pair in info else None
        if pair is not None:
            # GAP-Core Phase A: байланыс сұрағының екінші мақсаты осы жауапта түсіндіріледі («келесі тақырып» емес).
            roles[pair] = "pair"
        if route.scenario == "2":
            # D105: 2-сценарийдің байланыстыратын тақырыбын бэкенд таңдайды: оқушы көрген көршілердің ішінен граф
            # бойынша ең жақыны (алғышарт/тәуелді), содан кейін ең жақсы меңгергені. Модель өзі іздемейді.
            graph_near = set(focal_prereqs) | set(deps)
            known = [n for n in dict.fromkeys(neighbors) if n in st and n in info]
            link = min(known, key=lambda n: (n not in graph_near, -E.effective_mastery(st.get(n), now)), default=None)
            if link is not None:
                roles[link] = "link"
        for node in [c.node_id for c in candidates] + prereq_in_tree[:2]:
            # Көрмеген үміткер (U) жауап промптына берілмейді: модель оған секіріп, оқушы білмейтін ұғымнан сұрайды.
            if node in info and node in st and node not in roles and len(roles) < R.MAX_CANDIDATES:
                roles[node] = "candidate"
        nodes = [node_line(n, role) for n, role in roles.items()]

        notes: list[str] = []
        if test_active:
            notes.append(test_item_note(options))
        # D108: дайын жауапты ұстау мен қысқалық — динамикалық <notes> ішінде (кэш префиксі өзгермейді).
        # Red-team: HOLD тек 7/8-де және тест ұстауында (3B-де емес); M2: емтихан қатесін түзеткенде HOLD жоқ —
        # «негізгі деректерді баса айт» пен «жауапты айтпа» бір қадамда қайшы.
        hold = (test_active or route.scenario in E.HOLD_SCENARIOS) and not remediate
        if hold:
            notes.append(HOLD_NOTE)
        if remediate:
            notes.append(REMEDIATION_NOTE)
        if (not hold and route.scenario not in ("1", "EMPATHY_HELP")
                and (no_progress >= E.NO_PROGRESS_CAP or next_unanswered >= E.NO_PROGRESS_CAP)):
            # Red-team H2: оқушы қатарынан сұраққа жауап бермей не ілгерілемей тұр — бұл жауапта сұрақ жоқ.
            notes.append(NO_QUESTION_NOTE)
        if paste:
            notes.append(PASTE_NOTE)
        if route.scenario == "3B" and tags.evidence_mode == "ACTIVE_CLAIM":
            notes.append(CLAIM_NOTE)
        errors = [f"{name} ({kind})" for name, kind in graph.errors if name != info[focal].name]
        if errors:
            # Толық дайджест тек META-да; мұнда — тек соңғы қате түсініктер (D88).
            notes.append(RECENT_ERRORS_NOTE.format(errors=", ".join(errors[:3])))

        chunk_entities = list(info[focal].entity_ids)
        if route.graph_action == "BACKWARD" and parent is not None:
            chunk_entities = list(info[parent].entity_ids) + chunk_entities
        elif route.graph_action == "FORWARD" and bridge is not None:
            chunk_entities += list(info[bridge].entity_ids)
        if pair is not None:
            chunk_entities += [e for e in info[pair].entity_ids if e not in chunk_entities]

        if route.graph_action == "BACKWARD" and parent is not None:
            next_focus, next_bridge = parent, None
        elif route.graph_action == "FORWARD" and bridge is not None:
            next_focus, next_bridge = focal, bridge
        else:
            next_focus, next_bridge = focal, None

        return TurnPlan(
            scenario=route.scenario, style=route.style, status=status.value, focal=focal,
            parent=parent if route.graph_action == "BACKWARD" else None,
            bridge=bridge if route.graph_action == "FORWARD" else None, pair=pair,
            tag_bridge=tags.bridge_node, paste_suspect=paste, update_focal=update_focal, test_item=test_item,
            test_hold=test_active, options=options, nodes=nodes, chunk_entities=chunk_entities[:40], notes=notes,
            next_state=self._next_state(next_focus, next_bridge, recent_styles, route.style, next_unanswered,
                                        recall=focal if route.scenario == "7" else None,
                                        withheld=E.next_withheld(withheld, route.scenario, tags),
                                        no_progress=no_progress, test_hold=next_hold),
        )

    @staticmethod
    def _next_state(focus: int | None, bridge: int | None, styles: tuple[str, ...], style: str,
                    unanswered: int, *, recall: int | None = None, withheld: int = 0, no_progress: int = 0,
                    test_hold: dict[str, Any] | None = None) -> dict[str, Any]:
        """`recall` (D107): осы қадамда еске түсіру тірегі берілген түйін; келесі қадамда «білмеймін» — тікелей жауап.
        `withheld` (D108): қатарынан жауап ұсталған қадамдар. `no_progress` пен `test_hold` (red-team H2, C2).
        Кіріс қақпасы мен фокуссыз хабарлама үшеуін де өзгертпей береді (H3); фокус ауысса — `_plan` нөлдейді (M1)."""
        return {"focus": focus, "bridge": bridge, "styles": list(E.push_style(styles, style)), "unanswered": unanswered,
                "recall": recall, "withheld": withheld, "no_progress": no_progress, "test_hold": test_hold}
