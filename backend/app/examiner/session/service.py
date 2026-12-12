"""Examiner сессиясының сервисі (api-kelisimderi.md §3; ai_examiner.md §5, §7; bagalau §2.3–§4.3)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import random
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

import asyncpg

from ...i18n_messages import localize
from ...evidence import record_exam_session
from ...lang import normalize_lang
from ...student_grade import student_grade
from ...llm_gateway import LLMGateway, LLMRequestError, LLMStreamInterrupted, LLMUnavailableError, Task, get_gateway
from ...subject_names import subject_titles
from ...translate import QUESTIONS_PROMPT_REF, SourceQuestion, translate_questions
from ..bank.formats import AI_FORMATS, CACHEABLE_TEXT_FORMATS, CODE_FORMATS, DIALOG_FORMATS, HYBRID_FORMATS
from .ai_grader import (
    GradingDeferredError,
    generate_explanation,
    grade_text_answer,
    verify_candidate_vector,
)
from .cache_filters import answer_hash
from .composition import (
    A_BLOCK_SECONDS,
    AVAILABLE_LEVELS,
    COMPOSITION_VERSION,
    FORMAT_TITLES,
    LAMBDA,
    LEVEL_TITLES,
    THRESHOLDS,
    Composition,
    Slot,
    build_composition,
    code_formats_for_subject,
    level_formats,
)
from .dialog import DIALOG_PROMPT_REF, MAX_DIALOG_TURNS, DialogStreamFilter, build_dialog_messages
from .dto import (
    AbandonRequest,
    AnswerRequest,
    AnswerResult,
    DistractorResponse,
    MisconceptionResponse,
    TopicHeatmapResponse,
    ClassProfilesResponse,
    ClassRatingResponse,
    AppealRequest,
    AppealResponse,
    Book,
    BreakdownRow,
    Chapter,
    ConfirmGradeRequest,
    DialogTurnDTO,
    DialogTurnRequest,
    ExamSession,
    ExplanationResponse,
    FalsePositiveRequest,
    FalsePositiveResponse,
    LevelCard,
    LevelResult,
    LevelsResponse,
    Mix,
    MixedSubject,
    Moderation,
    OverrideGradeRequest,
    Progress,
    ResultItemSummary,
    ReviewQueueResponse,
    Scope,
    ScopeCatalog,
    SessionItem,
    SessionResult,
    StartMixedRequest,
    StartSessionRequest,
    StudentProfile,
    SubjectCatalogItem,
    SubjectInfo,
    SubjectProfile,
    TeacherGradeActionResponse,
    TeacherGradeDetail,
    Topic,
    Total,
    X3Result,
)
from . import messages as _messages  # noqa: F401 — D103: емтихан хабарламаларын каталогқа тіркейді
from .messages import EXPLANATION_AFTER_EXAM, FEYNMAN_TOO_SHORT
from . import mixed, practice, retrieval, tasks
from . import topics as topic_search
from .errors import ExaminerError, not_found, validation
from .grading import AnswerInvalid, check_answer, check_hybrid_answer, extract_text_answer, feynman_too_short
from .input_filter import check_code_filter, moderate_text
from .analytics import (
    class_misconceptions,
    class_profiles,
    class_rating,
    class_top_distractors,
    class_topic_heatmap,
)
from .review import (
    confirm_grade,
    fetch_grade_detail,
    fetch_review_queue,
    mark_false_positive,
    override_grade,
    prior_mastery,
    recompute_session_result,
)
from .scoring import GradedItem, abandoned_level_score, level_score, x3_eligible
from .selection import POOL_CODE, POOL_D_EXPLAIN, Candidate, Picker, level_availability, order_items
from .shuffle import shuffle_content

logger = logging.getLogger("bilim.examiner.session")

IDLE_MINUTES = 60          # D36
LEASE_TAIL = "2 hours"     # T_tail, D14
PREFETCH = 2               # ai_examiner §6
LOCK_ROUNDS = 3

# D93: the bank is filled by the people who use it. When a level lacks questions, the session starts as
# `preparing`, Fast Lane generates the § stock in the background, then the session becomes active.
ON_DEMAND_ENV = "EXAM_ON_DEMAND_GENERATION"   # "0" turns it off (then 409 BANK_NOT_READY, as in D64)
PREPARE_TIMEOUT_S = 15 * 60
# The vector half of topic search runs on the separate RAG database: it is optional, so a lost connection or a
# timeout there falls back to § titles like a missing grant does.
VECTOR_LOOKUP_ERRORS = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, asyncio.TimeoutError)
PREPARE_STALE_MINUTES = 20                    # a preparing session older than this lost its worker (restart)
GENERATION_TOPICS = 3                         # chapter / subject scope: generate for at most this many §
PREPARE_SHORT = "Бұл тақырып бойынша жеткілікті тапсырма құрылмады. Басқа тақырыпты таңдап көр."
PREPARE_FAILED = "Тапсырмаларды дайындау кезінде қате шықты. Сәлден кейін деңгейді қайта бастап көр."
PREPARE_STALE = "Тапсырмаларды дайындау үзіліп қалды. Деңгейді қайта баста."
# Cost guard: one generation fills a § level for everyone (~$0.5, D80 prices), but a single user should not
# start dozens a day. Sessions served from the bank do not count.
ON_DEMAND_DAILY_ENV = "EXAM_ON_DEMAND_DAILY_LIMIT"
# D103: талап бойынша аударма (сұрақ бір тілге бір рет). Күнделікті шек — платформа бойынша жаңа LLM аудармасының
# саны (≈ $0.0015 бір тест үшін, small): 2000 → ≈ $3/күн ең көбі. Шектен кейін сұрақ қазақша беріледі.
TRANSLATION_DAILY_ENV = "TRANSLATION_DAILY_LIMIT"
DEFAULT_TRANSLATION_DAILY = 2000
TRANSLATE_TIMEOUT_S = 45.0

MISSING_TRANSLATIONS = """
select q.question_id::text as question_id, q.question_content, q.explanation, q.era, q.subtopic, q.period_label,
       q.lang
from examiner.questions q
where q.question_id = any($1::text[]::uuid[]) and q.lang <> $2
  and not exists (select 1 from examiner.question_translations t where t.question_id = q.question_id and t.lang = $2)
"""

TRANSLATIONS_TODAY = """
select count(*)::int from examiner.question_translations where source = 'llm' and created_at >= date_trunc('day', now())
"""

INSERT_TRANSLATIONS = """
insert into examiner.question_translations
  (question_id, lang, question_content, era, subtopic, period_label, explanation, source, model, prompt_version)
select r.question_id::uuid, $1, r.content::jsonb, r.era, r.subtopic, r.period_label, r.explanation, 'llm', $8, $9
from unnest($2::text[], $3::text[], $4::text[], $5::text[], $6::text[], $7::text[])
  as r(question_id, content, era, subtopic, period_label, explanation)
on conflict (question_id, lang) do nothing
"""
EXPLANATIONS_READY = """
select e.item_id::text as item_id, e.text
from examiner.explanations e
join examiner.session_items i on i.item_id = e.item_id
where i.session_id = $1::uuid and e.status = 'ready' and e.text is not null
"""

# D107: the modal textbook of a session's items. A subject-wide session used to keep the subject's first textbook
# (grade 5) even when every item came from grades 6–7, so the teacher's per-textbook profile showed it under grade 5.
MODAL_BOOK = """
update examiner.sessions s set book = m.book
from (
  select split_part(q.topic_id, '#', 1) as book, count(*) as n
  from examiner.session_items i
  join examiner.questions q on q.question_id = i.question_id
  where i.session_id = $1::uuid and i.tier <> 'X3' and position('#' in q.topic_id) > 0
  group by 1
  order by n desc, book
  limit 1
) m
where s.session_id = $1::uuid and s.book is distinct from m.book
"""

# D107: a session closes with a result when it completed, or when it was abandoned after at least one answer.
SCORED_STATUSES = "('completed', 'abandoned')"

ABANDONED_ITEMS = """
select i.tier::text as tier, q.format::text as format, i.block, g.s::int as s, g.grade_status,
       exists (select 1 from examiner.answer_log a where a.item_id = i.item_id) as answered
from examiner.session_items i
join examiner.questions q on q.question_id = i.question_id
left join examiner.effective_grades g on g.item_id = i.item_id
where i.session_id = $1::uuid
order by i.position
"""

DEFAULT_ON_DEMAND_DAILY = 5
ON_DEMAND_LIMIT_TEXT = ("Бүгін жаңа тапсырма құру шегі бітті. Тапсырмасы дайын тақырыптарды тапсыра аласың, "
                        "жаңа тақырыпты ертең баста.")

# Session-sized fill (D93): the first on-demand run built the whole § stock (51 requests for 10 items) and took
# 6 minutes. Now each (format, tier) gets what one session needs times a margin for rejections.
SESSION_MARGIN = 1.5            # formats without a measured acceptance rate
# D94, margins by measured acceptance. mcq and matching fill each other's slots (code pool, bagalau §2.4), so the
# pool gets one margin and mcq carries it: 80 % of mcq requests pass against 64 % of matching, and mcq is cheaper
# (~$0.012 vs ~$0.031) and faster. Other code formats of the pool get exactly what the session needs. short_answer
# passes 95 %, so it gets no margin. Level 1: 14 requests instead of 18.
CODE_POOL_MARGIN = 1.3
POOL_CARRIER = "mcq"
FORMAT_MARGIN: dict[str, float] = {"short_answer": 1.0}
# Every request of a session-sized run goes out at once (14 at level 1), so none waits for a slot.
ON_DEMAND_CONCURRENCY = 18

# (scope, level, § to generate for, format applicability, deficit) → fills the bank. Injected in tests.
# deficit (D96): the "tier/format" slots `_pick` could not fill; None means a whole session.
Generator = Callable[["ResolvedScope", int, Sequence[str], Mapping[str, bool], "Sequence[str] | None"],
                     Awaitable[None]]
# (subject_id, query, how many MCQs are missing) → ids of the MCQs it added to the bank (D96). Injected in tests.
McqGenerator = Callable[[str, retrieval.McqQuery, int], Awaitable[Sequence[str]]]
# D96: a learner-written topic also draws level-1 MCQs from the whole subject bank (imported rows included).
HYBRID_POOL_FACTOR = 2   # hybrid candidates per MCQ-capable slot, so the picker still has a choice
QUESTION_EMBEDDING_KEY = "questions"   # the model of examiner.questions.content_embedding (bank.pipeline)
BANK_EXPLANATION_MODEL = "bank"        # explanations.model of a stored explanation reused at $0 (D96)


def _with_margin(count: int, margin: float) -> int:
    return math.ceil(count * margin - 1e-9)


def _pooled_code_targets(need: Mapping[tuple[str, str], int]) -> dict[tuple[str, str], int]:
    """Code formats of one tier share a margin carried by `POOL_CARRIER` (D94); a pool without it (level 2, whose
    formats have no measured acceptance) keeps `SESSION_MARGIN` per format."""
    by_tier: dict[str, dict[str, int]] = defaultdict(dict)
    for (name, tier), count in need.items():
        by_tier[tier][name] = count
    targets: dict[tuple[str, str], int] = {}
    for tier, counts in by_tier.items():
        if POOL_CARRIER not in counts:
            targets.update({(name, tier): _with_margin(count, SESSION_MARGIN) for name, count in counts.items()})
            continue
        others = {name: count for name, count in counts.items() if name != POOL_CARRIER}
        total = _with_margin(sum(counts.values()), CODE_POOL_MARGIN)
        targets[(POOL_CARRIER, tier)] = total - sum(others.values())
        targets.update({(name, tier): count for name, count in others.items()})
    return targets


def _missing_slots(missing: Sequence[str]) -> list[tuple[str, str]]:
    """`BANK_NOT_READY` details ("tier/format") → (format, tier)."""
    slots = []
    for entry in missing:
        tier, _, name = str(entry).partition("/")
        if tier and name:
            slots.append((name, tier))
    return slots


def session_targets(
    level: int, applicable: Mapping[str, bool], missing: Sequence[str] | None = None
) -> list[tuple[int, list[str], dict[tuple[str, str], int]]]:
    """(bank level, formats, (format, tier) → target stock) for one session of `level` (D93, D94).

    X1/X2 slots get a margin by measured acceptance (`CODE_POOL_MARGIN`, `FORMAT_MARGIN`, otherwise
    `SESSION_MARGIN`); the level's X3 item gets 1 (a session runs without it if it is rejected).
    Level 3: the D block from level 3 formats, and the A block (`any_code`) from level 1 code formats.
    `missing` (D96): only the slots the bank could not fill get targets, with the same margins."""
    composition = build_composition(level, applicable)
    plans: list[tuple[int, list[str], dict[tuple[str, str], int]]] = []
    need: dict[tuple[str, str], int] = defaultdict(int)
    code_need: dict[str, int] = defaultdict(int)
    wanted = ([(slot.format, slot.tier) for slot in composition.slots] if missing is None
              else _missing_slots(missing))
    for name, tier in wanted:
        if name == "any_code":
            code_need[tier] += 1
        else:
            need[(name, tier)] += 1
    targets = _pooled_code_targets({key: count for key, count in need.items() if key[0] in CODE_FORMATS})
    targets.update({(name, tier): _with_margin(count, FORMAT_MARGIN.get(name, SESSION_MARGIN))
                    for (name, tier), count in need.items() if name not in CODE_FORMATS})
    formats = level_formats(level, applicable)
    if formats:
        x3_format = next((name for name, _ in need), formats[0])
        targets[(x3_format, "X3")] = targets.get((x3_format, "X3"), 0) + 1
    plans.append((level, formats, targets))
    if code_need:
        code = [name for name in level_formats(1, applicable) if name in CODE_FORMATS]
        code_targets: dict[tuple[str, str], int] = {}
        margin = CODE_POOL_MARGIN if POOL_CARRIER in code else SESSION_MARGIN
        for tier, count in code_need.items():
            # Any code format fills an A block slot; a third stays matching for variety.
            total = _with_margin(count, margin)
            first = math.ceil(total * 2 / 3) if len(code) > 1 else total
            if code:
                code_targets[(code[0], tier)] = first
            if len(code) > 1 and total - first > 0:
                code_targets[(code[1], tier)] = total - first
        plans.append((1, code, code_targets))
    return plans


def on_demand_enabled() -> bool:
    return os.getenv(ON_DEMAND_ENV, "1").strip().lower() not in ("0", "false", "no", "off")


def translation_daily_limit() -> int:
    try:
        return max(0, int(os.getenv(TRANSLATION_DAILY_ENV, str(DEFAULT_TRANSLATION_DAILY))))
    except ValueError:
        return DEFAULT_TRANSLATION_DAILY


def on_demand_daily_limit() -> int:
    try:
        return max(0, int(os.getenv(ON_DEMAND_DAILY_ENV, str(DEFAULT_ON_DEMAND_DAILY))))
    except ValueError:
        return DEFAULT_ON_DEMAND_DAILY


@dataclass(frozen=True)
class ResolvedScope:
    type: str
    api_id: str          # клиент көретін id (D63)
    db_id: str           # sessions.scope_id
    title: str
    book: str
    book_title: str
    grade: int
    subject_id: str
    topics: tuple[str, ...]
    query: str | None = None   # D96: the learner's written topic; MCQ slots also draw from the subject bank
    lang: str = "kk"           # D101: the serving language; translated metadata is matched as well

    def dto(self) -> Scope:
        return Scope(type=self.type, id=self.api_id, title=self.title)


def _loads(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def explanation_visible(session: Any) -> bool:
    """D107: деңгейлік емтихан — жиынтық бағалау. Сессия кезінде ашылған түсіндірме келесі тапсырманың жауабын ашып
    қоюы мүмкін, сондықтан ол тек сессия жабылғанда (нәтиже бетінде) көрінеді. «Пән бойынша тест» (D97) — жаттығу:
    түсіндірме бірден."""
    return _is_mixed(session) or session["status"] in ("completed", "abandoned")


def _is_mixed(session: Any) -> bool:
    """D97: a «Пән бойынша тест» session (composition.mode = 'mixed')."""
    try:
        raw = session["composition"]
    except (KeyError, IndexError):
        return False
    composition = _loads(raw)
    return isinstance(composition, Mapping) and composition.get("mode") == "mixed"


def _start_fields(payload: Mapping[str, Any]) -> dict[str, Any]:
    """A start request's idempotency payload. The default language is left out, so a Kazakh request hashes exactly
    as before D101."""
    return {k: v for k, v in payload.items() if k != "client_request_id" and not (k == "lang" and v == "kk")
            and not (k == "all_grades" and v is False)}   # D107: the default keeps the old hash


def _lang_extra(lang: str) -> dict[str, str]:
    """composition.lang (D101): only a translated session has it; `_items` joins translations by it."""
    return {} if lang == "kk" else {"lang": lang}


def _hash(endpoint: str, payload: Any) -> str:
    raw = json.dumps({"endpoint": endpoint, "payload": payload}, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def _sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


class ExaminerService:
    def __init__(
        self,
        pool: asyncpg.Pool,
        *,
        rag_pool: asyncpg.Pool | None = None,
        gateway: LLMGateway | None = None,
        rng: random.Random | None = None,
        generator: Generator | None = None,
        mcq_generator: McqGenerator | None = None,
    ) -> None:
        self._pool = pool
        # Векторлық іздеу мен чанк мәтіні (RAG_DATABASE_URL); берілмесе — examiner_svc пулының өзі.
        self._rag = rag_pool or pool
        self._gateway_instance = gateway
        self._rng = rng or random.SystemRandom()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._generator: Generator = generator or self._generate_with_pipeline
        self._mcq_generator: McqGenerator = mcq_generator or self._generate_mcq_deficit
        # One generation per (scope, level) at a time in this process: a second learner waits for the first.
        self._prep_locks: dict[tuple[str, str, str, int], asyncio.Lock] = {}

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

    # ============================================================== каталог

    async def catalog(self, lang: str = "kk") -> list[SubjectCatalogItem]:
        # Корпус (оқулықтар, §) тек RAG базасында, барлық пәнімен (PHASE4.md).
        rows = await self._rag.fetch(
            """
            select t.book, t.title, t.grade, t.subject_id::text as subject_id, s.name_kk,
                   exists (select 1 from corpus.paragraphs p where p.book = t.book and p.chapter_no is not null)
                     as has_chapters
            from corpus.textbooks t
            join corpus.subjects s on s.id = t.subject_id
            order by s.sort_order nulls last, s.name_kk, t.grade, t.book
            """
        )
        subjects: dict[str, SubjectCatalogItem] = {}
        for row in rows:
            item = subjects.setdefault(row["subject_id"], SubjectCatalogItem(
                subject_id=row["subject_id"], title=row["name_kk"], books=[]))
            item.books.append(Book(book=row["book"], title=row["title"], grade=row["grade"],
                                   has_chapters=row["has_chapters"]))
        # D103: the name in the request language, from Supabase (the RAG copy of the subjects may be stale).
        titles = await subject_titles(self._pool, subjects, lang)
        return [item.model_copy(update={"title": titles.get(subject_id, item.title)})
                for subject_id, item in subjects.items()]

    async def scopes(self, book: str, lang: str = "kk") -> ScopeCatalog:
        rows = await self._paragraphs(self._rag, book)
        if not rows:
            raise not_found("Оқулық табылмады.")
        first = rows[0]
        subject = await self._pool.fetchval("select name_kk from corpus.subjects where id = $1::uuid",
                                            first["subject_id"])
        subject = (await subject_titles(self._pool, [first["subject_id"]], lang)).get(first["subject_id"], subject)
        chapters: dict[str, Chapter] = {}
        topics = []
        for row in rows:
            chapter_id = None
            if row["chapter_no"] is not None:
                chapter_id = f"{book}#ch{row['chapter_no']}"
                chapters.setdefault(row["chapter_no"], Chapter(
                    id=chapter_id, no=row["chapter_no"], title=row["chapter"] or f"{row['chapter_no']} тарау"))
            topics.append(Topic(id=row["topic_id"], no=row["paragraph_no"],
                                title=row["paragraph_title"] or f"§{row['paragraph_no']}", chapter_id=chapter_id))
        return ScopeCatalog(
            book=Book(book=book, title=first["book_title"], grade=first["grade"], has_chapters=bool(chapters)),
            subject_id=first["subject_id"], subject_title=subject or "",
            chapters=list(chapters.values()), topics=topics,
        )

    async def resolve_topic(self, subject_id: str, query: str) -> str:
        """D93: the learner or teacher writes the topic; the platform itself takes the textbook § that covers it
        (all grades of the subject). Nobody picks from a list: the best match is used, or 404 when the
        database has nothing on the topic. Returns the § topic_id."""
        ranked = await self._rank_topics(subject_id, query, limit=1)
        if not ranked:
            raise ExaminerError(404, "TOPIC_NOT_FOUND", "Бұл тақырып бойынша дерекқорда материал жоқ. "
                                "Тақырыпты басқаша жазып көр.")
        return ranked[0].paragraph.topic_id

    async def _rank_topics(self, subject_id: str, query: str, *, limit: int) -> list[topic_search.Ranked]:
        """§ titles first: when one title contains every word of the topic, it is used at once, without an
        embedding call (the measured test spent 44 of its 51 seconds here waiting for one). Otherwise the vector
        half joins; it is skipped when unavailable. No connection is held during the embedding call."""
        text = topic_search.clean_query(query)
        if len(text) < 2:
            raise validation("Тақырыпты жаз.", {"fields": ["topic"]})
        rows = await self._rag.fetch(
            """
            select topic_id, book, grade::int as grade, book_title, paragraph_no, paragraph_title
            from corpus.paragraphs
            where subject_id = $1::uuid
            order by grade, sort_no, paragraph_no
            """,
            subject_id,
        )
        if not rows:
            raise not_found("Пән табылмады.")
        paragraphs = [
            topic_search.Paragraph(
                topic_id=row["topic_id"], book=row["book"], book_title=row["book_title"], grade=row["grade"],
                paragraph_no=row["paragraph_no"], paragraph_title=row["paragraph_title"] or "",
            )
            for row in rows
        ]
        if limit == 1:
            exact = topic_search.full_title_match(text, paragraphs)
            if exact is not None:
                return [exact]
        distances: dict[str, float] = {}
        try:
            vector = (await self._gateway().embed([text], model_key="corpus"))[0]
        except (LLMUnavailableError, LLMRequestError, ValueError, KeyError, IndexError) as exc:
            logger.warning("topic search embedding unavailable: %s", type(exc).__name__)
        else:
            try:
                hits = await self._rag.fetch(
                    "select topic_id, min(distance)::float8 as distance "
                    "from corpus.match_chunks($1::extensions.halfvec, $2, $3::uuid) where topic_id is not null "
                    "group by topic_id",
                    topic_search.halfvec_literal(vector), topic_search.VECTOR_CHUNKS, subject_id,
                )
                distances = {row["topic_id"]: row["distance"] for row in hits}
            except VECTOR_LOOKUP_ERRORS as exc:
                logger.warning("topic search vector lookup unavailable: %s", type(exc).__name__)
        return topic_search.rank_topics(text, paragraphs, distances, limit=limit)

    async def subject_levels(self, student_id: str, subject_id: str, lang: str = "kk") -> LevelsResponse:
        """D93: the exam is general testing by subject, at any level. The cards show each level's make-up and the
        learner's latest result at that level in this subject, whatever topic it was on. Every level is open, so
        stock is not counted here (it depends on the topic, which is written at start)."""
        async with self._pool.acquire() as conn:
            title = await conn.fetchval("select name_kk from corpus.subjects where id = $1::uuid", subject_id)
            if title is None:
                raise not_found("Пән табылмады.")
            applicable = await self._applicability(conn, subject_id)
            rows = await conn.fetch(
                f"""
                select distinct on (s.level) s.level::int as level, r.p::float8 as p, r.mastered, r.is_final,
                       s.ended_at
                from examiner.sessions s
                join examiner.session_results r on r.session_id = s.session_id
                where s.student_id = $1::uuid and s.subject_id = $2::uuid and s.status in {SCORED_STATUSES}
                order by s.level, s.ended_at desc
                """,
                student_id, subject_id,
            )
        last = {row["level"]: LevelResult(level=row["level"], p=row["p"], mastered=row["mastered"],
                                          is_final=row["is_final"], taken_at=row["ended_at"]) for row in rows}
        cards = []
        for level in (1, 2, 3, 4):
            composition = build_composition(level, applicable)
            cards.append(LevelCard(
                level=level, title=LEVEL_TITLES[level],
                formats=[FORMAT_TITLES[name] for name in composition.formats],
                tasks=composition.n, minutes=composition.minutes, available=True, availability="ready", note=None,
                last=last.get(level, LevelResult(level=level, p=None, mastered=False, is_final=False, taken_at=None)),
            ))
        title = (await subject_titles(self._pool, [subject_id], lang)).get(subject_id, title)
        return LevelsResponse(scope=Scope(type="subject", id=subject_id, title=title), levels=cards)

    @staticmethod
    async def _paragraphs(conn: Any, book: str) -> list[asyncpg.Record]:
        return await conn.fetch(
            """
            select topic_id, book, subject_id::text as subject_id, grade, book_title, chapter_no, chapter,
                   paragraph_no, paragraph_title
            from corpus.paragraphs
            where book = $1
            order by sort_no, paragraph_no
            """,
            book,
        )

    async def resolve_scope(self, conn: Any, scope_type: str, scope_id: str) -> ResolvedScope:
        """§ тізімі RAG базасынан (`conn` — шақырушының Supabase қосылымы, мұнда корпус оқылмайды)."""
        if scope_type == "topic":
            book = scope_id.split("#", 1)[0]
            rows = [row for row in await self._paragraphs(self._rag, book) if row["topic_id"] == scope_id]
            if not rows:
                raise not_found("Тақырып табылмады.")
            row = rows[0]
            title = f"§{row['paragraph_no']} · {row['paragraph_title']}" if row["paragraph_title"] \
                else f"§{row['paragraph_no']}"
            return self._scope(rows, scope_type, scope_id, scope_id, title)
        if scope_type == "chapter":
            book, _, tail = scope_id.partition("#ch")
            if not tail:
                raise validation("Тараудың id-і қате.")
            rows = [row for row in await self._paragraphs(self._rag, book) if row["chapter_no"] == tail]
            if not rows:
                raise not_found("Тарау табылмады.")
            title = rows[0]["chapter"] or f"{tail} тарау"
            return self._scope(rows, scope_type, scope_id, scope_id, title)
        rows = await self._paragraphs(self._rag, scope_id)
        if not rows:
            raise not_found("Оқулық табылмады.")
        return self._scope(rows, "subject", scope_id, rows[0]["subject_id"], rows[0]["book_title"])

    async def resolve_subject(self, subject_id: str, lang: str = "kk", *, max_grade: int | None = None) -> ResolvedScope:
        """D102: the whole subject when no topic is written: every textbook § of it, all grades. MCQ slots also take
        a stratified sample of the whole subject bank (an empty query is broad, D96), so unlinked imported tests
        count too. A subject without textbooks on the RAG database has nothing to generate from: 404.

        D107: `max_grade` (the student's grade) keeps the § of textbooks up to that grade — a grade-5 learner no
        longer gets grade-9 topics. When no textbook is that low, every grade stays (nothing to filter to)."""
        rows = await self._rag.fetch(
            """
            select topic_id, book, subject_id::text as subject_id, grade, book_title
            from corpus.paragraphs
            where subject_id = $1::uuid
            order by grade, sort_no, paragraph_no
            """,
            subject_id,
        )
        if not rows:
            raise ExaminerError(404, "SUBJECT_WITHOUT_TEXTBOOK", "Бұл пәннің оқулығы дерекқорда әлі жоқ. "
                                "«Пән бойынша тест» тапсыра аласың.")
        if max_grade is not None:
            within = [row for row in rows if row["grade"] is not None and int(row["grade"]) <= max_grade]
            rows = within or rows
        title = await self._pool.fetchval("select name_kk from corpus.subjects where id = $1::uuid", subject_id)
        if lang != "kk":  # D103: the session's scope title is shown in the session's language
            title = (await subject_titles(self._pool, [subject_id], lang)).get(subject_id, title)
        first = rows[0]
        return ResolvedScope(
            type="subject", api_id=subject_id, db_id=subject_id, title=title or first["book_title"],
            book=first["book"], book_title=first["book_title"], grade=first["grade"], subject_id=first["subject_id"],
            topics=tuple(dict.fromkeys(row["topic_id"] for row in rows)), query="",
        )

    @staticmethod
    def _scope(rows: Sequence[asyncpg.Record], scope_type: str, api_id: str, db_id: str, title: str) -> ResolvedScope:
        first = rows[0]
        return ResolvedScope(
            type=scope_type, api_id=api_id, db_id=db_id, title=title, book=first["book"],
            book_title=first["book_title"], grade=first["grade"], subject_id=first["subject_id"],
            topics=tuple(dict.fromkeys(row["topic_id"] for row in rows)),
        )

    async def _applicability(self, conn: Any, subject_id: str) -> dict[str, bool]:
        rows = await conn.fetch(
            "select format::text as format, applicable from examiner.format_applicability where subject_id = $1::uuid",
            subject_id,
        )
        return {row["format"]: row["applicable"] for row in rows}

    # ============================================================== деңгей картасы

    async def levels(self, student_id: str, scope_type: str, scope_id: str) -> LevelsResponse:
        async with self._pool.acquire() as conn:
            scope = await self.resolve_scope(conn, scope_type, scope_id)
            applicable = await self._applicability(conn, scope.subject_id)
            last = await self._last_results(conn, student_id, scope)
            cards = []
            for level in (1, 2, 3, 4):
                previous = last.get(level, LevelResult(level=level, p=None, mastered=False, is_final=False,
                                                       taken_at=None))
                composition = build_composition(level, applicable)
                stock = await self._stock(conn, student_id, scope, level, applicable)
                availability = level_availability(composition.slots, stock)
                cards.append(LevelCard(
                    level=level, title=LEVEL_TITLES[level],
                    formats=[FORMAT_TITLES[name] for name in composition.formats],
                    tasks=composition.n, minutes=composition.minutes, available=True, availability=availability,
                    # D93: every level opens; a short bank is filled when the learner starts the level.
                    note="Бұл масштаб бойынша сұрақтар әлі дайындалып жатыр."
                    if availability == "unavailable" and not on_demand_enabled() else None,
                    last=previous,
                ))
        return LevelsResponse(scope=scope.dto(), levels=cards)

    async def _last_results(self, conn: Any, student_id: str, scope: ResolvedScope) -> dict[int, LevelResult]:
        # D107: a subject-wide session's textbook is the modal one of its items, so the subject scope does not
        # filter by the scope's first textbook.
        rows = await conn.fetch(
            f"""
            select distinct on (s.level) s.level::int as level, r.p::float8 as p, r.mastered, r.is_final,
                   s.ended_at
            from examiner.sessions s
            join examiner.session_results r on r.session_id = s.session_id
            where s.student_id = $1::uuid and s.scope_type::text = $2 and s.scope_id = $3
              and ($4::text is null or s.book = $4) and s.status in {SCORED_STATUSES}
            order by s.level, s.ended_at desc
            """,
            student_id, scope.type, scope.db_id, None if scope.type == "subject" else scope.book,
        )
        return {row["level"]: LevelResult(level=row["level"], p=row["p"], mastered=row["mastered"],
                                          is_final=row["is_final"], taken_at=row["ended_at"]) for row in rows}

    async def _stock(
        self, conn: Any, student_id: str, scope: ResolvedScope, level: int, applicable: Mapping[str, bool]
    ) -> dict[tuple[str, str], tuple[int, int]]:
        """(санат, пул) → (Е2-ден өткен сұрақ, оның ішінде бос сұрақ) (D65, bagalau §2.4)."""
        totals: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
        if level == 3:
            d_rows = await conn.fetch(
                """
                select s.x_tier::text as tier, q.format::text as format, count(*)::int as eligible,
                       (count(*) filter (where l.question_id is null))::int as free
                from examiner.questions q
                join examiner.question_state s on s.question_id = q.question_id
                left join examiner.exam_item_leases l on l.question_id = q.question_id and l.leased_until > now()
                left join examiner.student_item_exposure e on e.question_id = q.question_id and e.student_id = $1::uuid
                where q.subject_id = $2::uuid and q.level = 3 and q.topic_id = any($3::text[])
                  and q.format::text = any($4::text[]) and s.status = 'active'
                  and (e.question_id is null
                       or e.last_seen_at < now() - make_interval(days => ceil(e.n * 1.204 / $5::float8)::int))
                group by 1, 2
                """,
                student_id, scope.subject_id, list(scope.topics),
                ["socratic", "feynman", "teach_ai"], LAMBDA[3],
            )
            for row in d_rows:
                pool_key = POOL_D_EXPLAIN if row["format"] in ("feynman", "teach_ai") else row["format"]
                totals[(row["tier"], pool_key)][0] += row["eligible"]
                totals[(row["tier"], pool_key)][1] += row["free"]

            a_code = code_formats_for_subject(applicable)
            a_rows = await conn.fetch(
                """
                select s.x_tier::text as tier, count(*)::int as eligible,
                       (count(*) filter (where l.question_id is null))::int as free
                from examiner.questions q
                join examiner.question_state s on s.question_id = q.question_id
                left join examiner.exam_item_leases l on l.question_id = q.question_id and l.leased_until > now()
                left join examiner.student_item_exposure e on e.question_id = q.question_id and e.student_id = $1::uuid
                where q.subject_id = $2::uuid and q.level in (1, 2) and q.topic_id = any($3::text[])
                  and q.format::text = any($4::text[]) and s.status = 'active'
                  and (e.question_id is null
                       or e.last_seen_at < now() - make_interval(days => ceil(e.n * 1.204 / (
                           case when q.level = 1 then $5::float8 else $6::float8 end
                       ))::int))
                group by 1
                """,
                student_id, scope.subject_id, list(scope.topics), a_code, LAMBDA[1], LAMBDA[2],
            )
            for row in a_rows:
                totals[(row["tier"], POOL_CODE)][0] += row["eligible"]
                totals[(row["tier"], POOL_CODE)][1] += row["free"]
            return {k: (v[0], v[1]) for k, v in totals.items()}

        formats = level_formats(level, applicable)
        rows = await conn.fetch(
            """
            select s.x_tier::text as tier, q.format::text as format, count(*)::int as eligible,
                   (count(*) filter (where l.question_id is null))::int as free
            from examiner.questions q
            join examiner.question_state s on s.question_id = q.question_id
            left join examiner.exam_item_leases l on l.question_id = q.question_id and l.leased_until > now()
            left join examiner.student_item_exposure e on e.question_id = q.question_id and e.student_id = $1::uuid
            where q.subject_id = $2::uuid and q.level = $3::smallint and q.topic_id = any($4::text[])
              and q.format::text = any($5::text[]) and s.status = 'active'
              and (e.question_id is null
                   or e.last_seen_at < now() - make_interval(days => ceil(e.n * 1.204 / $6::float8)::int))
            group by 1, 2
            """,
            student_id, scope.subject_id, level, list(scope.topics), formats, LAMBDA[level],
        )
        for row in rows:
            pool_key = POOL_CODE if row["format"] in CODE_FORMATS else row["format"]
            totals[(row["tier"], pool_key)][0] += row["eligible"]
            totals[(row["tier"], pool_key)][1] += row["free"]
        return {k: (v[0], v[1]) for k, v in totals.items()}

    # ============================================================== қайталанған сұраныс

    async def _replay(self, conn: Any, user_id: str, request_id: str, request_hash: str) -> dict | None:
        row = await conn.fetchrow(
            "select request_hash, response from examiner.request_log where user_id = $1::uuid "
            "and client_request_id = $2::uuid",
            user_id, request_id,
        )
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise ExaminerError(409, "DUPLICATE_REQUEST", "Бұл сұраныстың id-і басқа мазмұнмен қолданылған.")
        return _loads(row["response"])

    @staticmethod
    async def _remember(conn: Any, user_id: str, request_id: str, endpoint: str, request_hash: str,
                        response: dict) -> None:
        await conn.execute(
            """
            insert into examiner.request_log (user_id, client_request_id, endpoint, request_hash, status_code, response)
            values ($1::uuid, $2::uuid, $3, $4, 200, $5::jsonb)
            """,
            user_id, request_id, endpoint, request_hash, json.dumps(response, ensure_ascii=False, default=str),
        )

    # ============================================================== сессия өмірі

    async def _abandon_idle(self, conn: Any, student_id: str) -> None:
        # A preparing session whose worker died (restart) would wait forever: close it with a notice (D93).
        await conn.execute(
            f"""
            update examiner.sessions
            set status = 'abandoned', ended_at = now(),
                composition = composition || jsonb_build_object('notice', $2::text)
            where student_id = $1::uuid and status = 'preparing'
              and created_at < now() - interval '{PREPARE_STALE_MINUTES} minutes'
            """,
            student_id, PREPARE_STALE,
        )
        rows = await conn.fetch(
            f"""
            update examiner.sessions set status = 'abandoned', ended_at = now()
            where student_id = $1::uuid and status in ('preparing', 'active')
              and last_activity_at < now() - interval '{IDLE_MINUTES} minutes'
            returning session_id
            """,
            student_id,
        )
        for row in rows:
            await self._release_leases(conn, row["session_id"])
            await self._score_abandoned(conn, row["session_id"])

    @staticmethod
    async def _release_leases(conn: Any, session_id: Any) -> None:
        await conn.execute(
            f"""
            update examiner.exam_item_leases l
            set session_id = coalesce(o.session_id, l.session_id),
                leased_until = case when o.session_id is null then now() + interval '{LEASE_TAIL}'
                                    else 'infinity'::timestamptz end
            from examiner.exam_item_leases cur
            left join lateral (
              select i.session_id
              from examiner.session_items i
              join examiner.sessions s on s.session_id = i.session_id
              where i.question_id = cur.question_id and i.session_id <> cur.session_id
                and s.status in ('preparing', 'active', 'blocked')
              limit 1
            ) o on true
            where cur.session_id = $1::uuid and l.question_id = cur.question_id
            """,
            str(session_id),
        )

    async def start(self, student_id: str, request: StartSessionRequest) -> ExamSession:
        session = await self._start_level(student_id, request)
        return await self._serve_translated(student_id, session, request.lang)  # D103

    async def _start_level(self, student_id: str, request: StartSessionRequest) -> ExamSession:
        if request.level not in AVAILABLE_LEVELS:
            raise ExaminerError(409, "LEVEL_NOT_AVAILABLE", "Мұндай деңгей жоқ.", {"level": request.level})
        payload = request.model_dump(mode="json")
        request_id = str(request.client_request_id)
        request_hash = _hash("POST /sessions", _start_fields(payload))
        # D93: a written topic is turned into its textbook § before the transaction (the embedding is a network
        # call; examiner_svc closes transactions idle for 30 s).
        topic_text: str | None = None
        topic_id: str | None = None
        subject_scope: ResolvedScope | None = None
        if request.topic is not None and request.subject_id is not None:
            topic_text = topic_search.clean_query(request.topic)
            topic_id = await self.resolve_topic(str(request.subject_id), topic_text)
        elif request.subject_id is not None:
            # D102: no topic, the whole subject (D103: its title in the request language). D107: up to the student's
            # grade unless the learner asked for every grade (`all_grades`). A written topic is the learner's own
            # choice and is not filtered.
            max_grade = None if request.all_grades else await student_grade(self._pool, student_id)
            subject_scope = await self.resolve_subject(str(request.subject_id), normalize_lang(request.lang),
                                                       max_grade=max_grade)
        async with self._pool.acquire() as conn:
            try:
                async with conn.transaction():
                    replay = await self._replay(conn, student_id, request_id, request_hash)
                    if replay is not None:
                        return ExamSession.model_validate(replay)
                    await self._abandon_idle(conn, student_id)
                    open_id = await conn.fetchval(
                        "select session_id::text from examiner.sessions where student_id = $1::uuid "
                        "and status in ('preparing', 'active', 'blocked')",
                        student_id,
                    )
                    if open_id:
                        raise ExaminerError(409, "ACTIVE_SESSION_EXISTS", "Сенде аяқталмаған емтихан бар.",
                                            {"session_id": open_id})
                    extra: dict[str, Any] | None = None
                    if topic_id is not None and topic_text is not None:
                        scope = await self.resolve_scope(conn, "topic", topic_id)
                        extra = {"topic_text": topic_text, "paragraph": scope.title}
                        # The learner sees their own words; MCQ slots also search the subject bank by them (D96).
                        scope = replace(scope, title=topic_text, query=topic_text)
                    elif subject_scope is not None:
                        scope = subject_scope
                    else:
                        scope = await self.resolve_scope(conn, str(request.scope_type), str(request.scope_id))
                    if request.lang != "kk":  # D101: served from translations, same question_ids
                        scope = replace(scope, lang=request.lang)
                        extra = {**(extra or {}), **_lang_extra(request.lang)}
                    applicable = await self._applicability(conn, scope.subject_id)
                    composition = build_composition(request.level, applicable)
                    chosen: list[tuple[Slot, Candidate]] | None
                    missing: list[str] | None = None
                    try:
                        chosen = await self._pick(conn, student_id, scope, request.level,
                                                  list(composition.slots), applicable)
                    except ExaminerError as exc:
                        # A Python-side error does not abort the transaction: the session row can still be written.
                        if exc.code != "BANK_NOT_READY" or not on_demand_enabled():
                            raise
                        started_today = await conn.fetchval(
                            "select count(*)::int from examiner.sessions where student_id = $1::uuid "
                            "and created_at >= date_trunc('day', now()) and composition ? 'on_demand'",
                            student_id,
                        )
                        if started_today >= on_demand_daily_limit():
                            raise ExaminerError(429, "GENERATION_LIMIT", ON_DEMAND_LIMIT_TEXT) from exc
                        chosen = None
                        missing = list(exc.details.get("missing") or [])  # D96: generate only this gap
                    session_id = await self._create(conn, student_id, scope, composition, chosen or (),
                                                    status="active" if chosen is not None else "preparing",
                                                    extra=extra)
                    session = await self._session(conn, student_id, session_id)
                    await self._remember(conn, student_id, request_id, "POST /sessions", request_hash,
                                         session.model_dump(mode="json"))
                # The transaction is committed: the background worker sees the preparing row.
                if chosen is None:
                    self._spawn(self._prepare(student_id, session_id, scope, request.level, deficit=missing))
                return session
            except asyncpg.UniqueViolationError as exc:
                async with conn.transaction():
                    replay = await self._replay(conn, student_id, request_id, request_hash)
                    if replay is not None:
                        return ExamSession.model_validate(replay)
                    open_id = await conn.fetchval(
                        "select session_id::text from examiner.sessions where student_id = $1::uuid "
                        "and status in ('preparing', 'active', 'blocked')",
                        student_id,
                    )
                if open_id:
                    raise ExaminerError(409, "ACTIVE_SESSION_EXISTS", "Сенде аяқталмаған емтихан бар.",
                                        {"session_id": open_id}) from exc
                raise

    # ============================================================== пән бойынша аралас тест (D97)

    async def mixed_subjects(self, lang: str = "kk") -> list[MixedSubject]:
        """Subjects with active bank MCQs, textbook or not. `levels` says whether the
        4-level exam is open too (it needs textbooks, which are on the RAG database)."""
        rows = await self._pool.fetch(
            """
            select s.id::text as subject_id, s.name_kk as title,
                   (count(*) filter (where q.format::text = 'mcq' and q.level = 1))::int as mcq,
                   (count(*) filter (where q.format::text = any($1::text[])))::int as other
            from examiner.questions q
            join examiner.question_state st on st.question_id = q.question_id
            join corpus.subjects s on s.id = q.subject_id
            where st.status = 'active' and st.x_tier::text = any($2::text[])
            group by s.id, s.name_kk, s.sort_order
            order by s.sort_order nulls last, s.name_kk
            """,
            list(mixed.NON_MCQ_FORMATS), list(mixed.TIERS),
        )
        with_books = {row["subject_id"] for row in await self._rag.fetch(
            "select distinct subject_id::text as subject_id from corpus.textbooks")} if rows else set()
        titles = await subject_titles(self._pool, [row["subject_id"] for row in rows], lang) if lang != "kk" else {}
        return [MixedSubject(**{**dict(row), "title": titles.get(row["subject_id"], row["title"])},
                             levels=row["subject_id"] in with_books)
                for row in rows if row["mcq"] > 0]

    async def _mixed_non_mcq(self, conn: Any, student_id: str, subject_id: str, formats: Sequence[str],
                             topic_ids: Sequence[str] | None) -> list[mixed.BankItem]:
        """Active non-MCQ bank items of the subject (any level, X1/X2); `topic_ids` narrows them to those §.
        Rows the learner saw recently are left out (λ of the item's level, as in `_candidates`)."""
        rows = await conn.fetch(
            """
            select q.question_id::text as question_id, q.format::text as format, s.x_tier::text as tier, q.topic_id,
                   q.fact_key, q.concept_key, case when l.question_id is not null then l.leased_at end as leased_at
            from examiner.questions q
            join examiner.question_state s on s.question_id = q.question_id
            left join examiner.exam_item_leases l on l.question_id = q.question_id and l.leased_until > now()
            left join examiner.student_item_exposure e on e.question_id = q.question_id and e.student_id = $1::uuid
            where q.subject_id = $2::uuid and q.format::text = any($3::text[]) and s.status = 'active'
              and s.x_tier::text = any($4::text[])
              and ($5::text[] is null or q.topic_id = any($5::text[]))
              and (e.question_id is null
                   or e.last_seen_at < now() - make_interval(days => ceil(e.n * 1.204 / (
                       case q.level when 1 then $6::float8 when 2 then $7::float8 else $8::float8 end
                   ))::int))
            """,
            student_id, subject_id, list(formats), list(mixed.TIERS),
            list(topic_ids) if topic_ids is not None else None, LAMBDA[1], LAMBDA[2], LAMBDA[3],
        )
        return [mixed.BankItem(**dict(row)) for row in rows]

    async def start_mixed(self, student_id: str, request: StartMixedRequest) -> ExamSession:
        session = await self._start_mixed_session(student_id, request)
        return await self._serve_translated(student_id, session, request.lang)  # D103

    async def _start_mixed_session(self, student_id: str, request: StartMixedRequest) -> ExamSession:
        """«Пән бойынша тест» (D97): 60 % MCQ / 40 % other formats from the active bank, nothing generated or
        embedded ($0). A short non-MCQ pool is backfilled with bank MCQs. The session runs through the usual answer,
        grading, $0 explanation and result flow; it writes no level result (profiles and ratings stay level-only)."""
        payload = request.model_dump(mode="json")
        request_id = str(request.client_request_id)
        endpoint = "POST /mixed-sessions"
        request_hash = _hash(endpoint, _start_fields(payload))
        subject_id = str(request.subject_id)
        items, snapshot, book = await self._plan_mixed(student_id, subject_id, request.count, request.topic_query,
                                                       lang=request.lang)
        async with self._pool.acquire() as conn:
            try:
                async with conn.transaction():
                    replay = await self._replay(conn, student_id, request_id, request_hash)
                    if replay is not None:
                        return ExamSession.model_validate(replay)
                    await self._abandon_idle(conn, student_id)
                    await self._raise_if_open(conn, student_id)
                    session_id = await conn.fetchval(
                        """
                        insert into examiner.sessions (student_id, subject_id, scope_type, scope_id, level, status,
                                                       composition, started_at, book)
                        values ($1::uuid, $2::uuid, 'subject', $3::text, 1, 'active', $4::jsonb, now(), $5)
                        returning session_id::text
                        """,
                        student_id, subject_id, subject_id, json.dumps(snapshot, ensure_ascii=False), book,
                    )
                    await self._add_items(conn, student_id, session_id,
                                          [(tier, None, question_id) for tier, question_id, _ in items], 1)
                    session = await self._session(conn, student_id, session_id)
                    await self._remember(conn, student_id, request_id, endpoint, request_hash,
                                         session.model_dump(mode="json"))
                return session
            except asyncpg.UniqueViolationError as exc:
                async with conn.transaction():
                    replay = await self._replay(conn, student_id, request_id, request_hash)
                    if replay is not None:
                        return ExamSession.model_validate(replay)
                    await self._raise_if_open(conn, student_id, cause=exc)
                raise

    async def _plan_mixed(self, student_id: str, subject_id: str, count: int, topic_query: str | None, *,
                          lang: str = "kk") -> tuple[list[tuple[str, str, str]], dict[str, Any], str]:
        """Read-only half of `start_mixed`: ([(tier, question_id, format)] in serving order, composition snapshot,
        sessions.book). Bank only: no embedding, no generation."""
        topic = topic_search.clean_query(topic_query or "") or None
        _, other_target = mixed.split(count)
        async with self._pool.acquire() as conn:
            subject = await conn.fetchrow("select name_kk, name_ru, slug from corpus.subjects where id = $1::uuid",
                                          subject_id)
            if subject is None:
                raise not_found("Пән табылмады.")
            applicable = await self._applicability(conn, subject_id)
            formats = [name for name in mixed.NON_MCQ_FORMATS if applicable.get(name, True)]
            topic_ids: list[str] | None = None
            if topic is not None:
                paragraphs = [
                    topic_search.Paragraph(topic_id=row["topic_id"], book=row["book"], book_title=row["book_title"],
                                           grade=row["grade"], paragraph_no=row["paragraph_no"],
                                           paragraph_title=row["paragraph_title"] or "")
                    for row in await self._rag.fetch(
                        "select topic_id, book, grade::int as grade, book_title, paragraph_no, paragraph_title "
                        "from corpus.paragraphs where subject_id = $1::uuid",
                        subject_id,
                    )
                ]
                topic_ids = mixed.topic_ids(topic, paragraphs)
            pool = (await self._mixed_non_mcq(conn, student_id, subject_id, formats, topic_ids)
                    if formats and topic_ids != [] else [])
            book = await self._rag.fetchval(
                "select book from corpus.textbooks where subject_id = $1::uuid order by grade, book limit 1", subject_id)
        others = mixed.pick_non_mcq(pool, other_target, self._rng)
        mcqs = await self.assemble_mcqs(student_id, subject_id, topic, count - len(others), bank_only=True,
                                        tiers=mixed.TIERS, taken=[item.diversity_key for item in others], lang=lang)
        items = mixed.arrange(
            [(item.tier, item.question_id, item.format) for item in others]
            + [(tier, question_id, "mcq") for question_id, tier in zip(mcqs.question_ids, mcqs.tiers, strict=True)],
            self._rng,
        )
        if not items:
            raise ExaminerError(409, "BANK_NOT_READY", "Бұл тақырып бойынша банкте сұрақ табылмады. "
                                "Тақырыпты басқаша жазып көр немесе бос қалдыр.")
        mix = Mix(requested=count, mcq=len(mcqs.question_ids), other=len(others), topic=topic)
        name = (subject.get("name_ru") if lang == "ru" else None) or subject["name_kk"]
        if lang == "en":  # D103: name_en is read through the tolerant lookup (the column may not be migrated yet)
            name = (await subject_titles(self._pool, [subject_id], lang)).get(subject_id, name)
        scope = Scope(type="subject", id=subject_id, title=f"{name} · {topic}" if topic else name)
        counts: dict[str, int] = defaultdict(int)
        for _, _, name in items:
            counts[name] += 1
        snapshot = {
            "version": COMPOSITION_VERSION, "mode": "mixed", "level": 1, "x3": 0, "excluded": [],
            "slots": [{"tier": tier, "format": name} for tier, _, name in items], "formats": dict(counts),
            "scope": scope.model_dump(), "topics": list(topic_ids or []), "book_title": "",
            "mix": mix.model_dump(), "topic_text": topic, **_lang_extra(lang),
        }
        # sessions.book is required; a subject without textbooks (geography) keeps its slug there.
        return items, snapshot, book or subject["slug"]

    @staticmethod
    async def _raise_if_open(conn: Any, student_id: str, *, cause: BaseException | None = None) -> None:
        open_id = await conn.fetchval(
            "select session_id::text from examiner.sessions where student_id = $1::uuid "
            "and status in ('preparing', 'active', 'blocked')",
            student_id,
        )
        if open_id:
            raise ExaminerError(409, "ACTIVE_SESSION_EXISTS", "Сенде аяқталмаған емтихан бар.",
                                {"session_id": open_id}) from cause

    async def _candidates(
        self,
        conn: Any,
        student_id: str,
        scope: ResolvedScope,
        level: int,
        formats: Sequence[str],
        tiers: Sequence[str],
        exclude: Sequence[str] = (),
        *,
        include_a_code_levels: bool = False,
        code_formats: Sequence[str] = (),
    ) -> list[Candidate]:
        if include_a_code_levels:
            rows = await conn.fetch(
                """
                select q.question_id::text as question_id, q.topic_id, q.format::text as format, s.x_tier::text as tier,
                       case when l.question_id is not null then l.leased_at end as leased_at
                from examiner.questions q
                join examiner.question_state s on s.question_id = q.question_id
                left join examiner.exam_item_leases l on l.question_id = q.question_id and l.leased_until > now()
                left join examiner.student_item_exposure e on e.question_id = q.question_id and e.student_id = $1::uuid
                where q.subject_id = $2::uuid and q.topic_id = any($3::text[])
                  and (
                    (q.level = $4::smallint and q.format::text = any($5::text[]))
                    or (q.level in (1, 2) and q.format::text = any($8::text[]))
                  )
                  and s.x_tier::text = any($6::text[])
                  and s.status = 'active'
                  and not (q.question_id = any($7::text[]::uuid[]))
                  and (e.question_id is null
                       or e.last_seen_at < now() - make_interval(days => ceil(e.n * 1.204 / (
                           case q.level when 1 then $9::float8 when 2 then $10::float8 else $11::float8 end
                       ))::int))
                """,
                student_id, scope.subject_id, list(scope.topics), level, list(formats), list(tiers),
                list(exclude), list(code_formats), LAMBDA[1], LAMBDA[2], LAMBDA[level],
            )
        else:
            rows = await conn.fetch(
                """
                select q.question_id::text as question_id, q.topic_id, q.format::text as format, s.x_tier::text as tier,
                       case when l.question_id is not null then l.leased_at end as leased_at
                from examiner.questions q
                join examiner.question_state s on s.question_id = q.question_id
                left join examiner.exam_item_leases l on l.question_id = q.question_id and l.leased_until > now()
                left join examiner.student_item_exposure e on e.question_id = q.question_id and e.student_id = $1::uuid
                where q.subject_id = $2::uuid and q.level = $3::smallint and q.topic_id = any($4::text[])
                  and q.format::text = any($5::text[]) and s.x_tier::text = any($6::text[])
                  and s.status = 'active'
                  and not (q.question_id = any($8::text[]::uuid[]))
                  and (e.question_id is null
                       or e.last_seen_at < now() - make_interval(days => ceil(e.n * 1.204 / $7::float8)::int))
                """,
                student_id, scope.subject_id, level, list(scope.topics), list(formats), list(tiers), LAMBDA[level],
                list(exclude),
            )
        return [Candidate(row["question_id"], row["topic_id"], row["format"], row["tier"], row["leased_at"])
                for row in rows]

    @staticmethod
    async def _lock(conn: Any, question_ids: Sequence[str]) -> set[str]:
        rows = await conn.fetch(
            """
            select s.question_id::text as question_id
            from examiner.question_state s
            left join examiner.exam_item_leases l on l.question_id = s.question_id and l.leased_until > now()
            where s.question_id = any($1::text[]::uuid[]) and s.status = 'active' and l.question_id is null
            for update of s skip locked
            """,
            list(question_ids),
        )
        return {row["question_id"] for row in rows}

    async def _pick(
        self, conn: Any, student_id: str, scope: ResolvedScope, level: int, slots: list[Slot], applicable: Mapping[str, bool]
    ) -> list[tuple[Slot, Candidate]]:
        tiers = sorted({slot.tier for slot in slots})
        lvl_formats = level_formats(level, applicable)
        a_code = code_formats_for_subject(applicable) if level == 3 else []
        candidates = await self._candidates(
            conn, student_id, scope, level, lvl_formats, tiers,
            include_a_code_levels=(level == 3), code_formats=a_code,
        )
        picker_formats = list(dict.fromkeys(lvl_formats + a_code))
        if scope.query is not None and "mcq" in picker_formats:  # "" — the whole subject (D102)
            known = {c.question_id for c in candidates}
            candidates += [c for c in await self._hybrid_candidates(conn, student_id, scope, slots, tiers)
                           if c.question_id not in known]
        picker = Picker(candidates, picker_formats, self._rng)
        chosen: list[Candidate | None] = [picker.take(slot) for slot in slots]
        accepted: set[str] = set()
        for _ in range(LOCK_ROUNDS):
            accepted |= {c.question_id for c in chosen if c is not None and c.reused}
            pending = [c.question_id for c in chosen
                       if c is not None and not c.reused and c.question_id not in accepted]
            if pending:
                accepted |= await self._lock(conn, pending)
            if all(c is not None and c.question_id in accepted for c in chosen):
                break
            chosen = [c if c is not None and c.question_id in accepted else picker.take(slot)
                      for slot, c in zip(slots, chosen, strict=True)]
            if any(c is None for c in chosen):
                break
        accepted |= {c.question_id for c in chosen if c is not None and c.reused}
        if any(c is None or c.question_id not in accepted for c in chosen):
            missing = [f"{slot.tier}/{slot.format}" for slot, c in zip(slots, chosen, strict=True)
                       if c is None or c.question_id not in accepted]
            raise ExaminerError(
                409, "BANK_NOT_READY",
                "Бұл масштаб бойынша сұрақ банкі әлі толмаған. Кейінірек қайталап көр немесе басқа тақырып таңда.",
                {"missing": missing},
            )
        return order_items(slots, [c for c in chosen if c is not None])

    async def _create(self, conn: Any, student_id: str, scope: ResolvedScope, composition: Composition,
                      chosen: Sequence[tuple[Slot, Candidate]], *, status: str = "active",
                      extra: Mapping[str, Any] | None = None) -> str:
        """`preparing` (D93) has no items and no `started_at` yet; `_activate` adds both."""
        snapshot = composition.to_json() | {
            "scope": scope.dto().model_dump(), "topics": list(scope.topics), "book_title": scope.book_title,
        } | dict(extra or {})
        if status == "preparing":
            snapshot["on_demand"] = True  # counted by the daily cost guard
        session_id = await conn.fetchval(
            """
            insert into examiner.sessions (student_id, subject_id, scope_type, scope_id, level, status, composition,
                                           started_at, book)
            values ($1::uuid, $2::uuid, $3::text, $4, $5::smallint, $8::text, $6::jsonb,
                    case when $8::text = 'active' then now() end, $7)
            returning session_id::text
            """,
            student_id, scope.subject_id, scope.type, scope.db_id, composition.level,
            json.dumps(snapshot, ensure_ascii=False), scope.book, status,
        )
        if chosen:
            await self._add_items(
                conn, student_id, session_id, [(slot.tier, slot.block, c.question_id) for slot, c in chosen], 1
            )
        return session_id

    # ============================================================== сұраныс бойынша генерация (D93)

    async def _prepare(self, student_id: str, session_id: str, scope: ResolvedScope, level: int, *,
                       deficit: Sequence[str] | None = None) -> None:
        """Background worker of a preparing session: fill the bank, then pick the items. Every outcome
        leaves the session active or closed with a notice; nothing waits on the HTTP request.
        `deficit` (D96): the slots the bank could not fill at start; only those are generated."""
        key = (scope.book, scope.type, scope.db_id, level)
        lock = self._prep_locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                if not await self._still_preparing(session_id):
                    return
                async with self._pool.acquire() as conn:
                    applicable = await self._applicability(conn, scope.subject_id)
                topics = self._generation_topics(scope)
                await asyncio.wait_for(self._generator(scope, level, topics, applicable, deficit), PREPARE_TIMEOUT_S)
            try:
                await self._activate(student_id, session_id, scope, level)
            except ExaminerError as exc:
                if exc.code != "BANK_NOT_READY":
                    raise
                # Rejections left a gap: one top-up for exactly that gap, then the last try.
                gap = list(exc.details.get("missing") or []) or deficit
                async with lock:
                    await asyncio.wait_for(self._generator(scope, level, topics, applicable, gap), PREPARE_TIMEOUT_S)
                await self._activate(student_id, session_id, scope, level)
        except asyncio.CancelledError:
            raise  # the service is closing; the stale check closes the session later
        except ExaminerError as exc:
            await self._fail_preparing(session_id, PREPARE_SHORT if exc.code == "BANK_NOT_READY" else exc.message)
        except Exception as exc:  # noqa: BLE001 — the learner gets a notice, the log gets the reason
            logger.exception("on-demand generation failed: %s", type(exc).__name__)
            await self._fail_preparing(session_id, PREPARE_FAILED)

    def _generation_topics(self, scope: ResolvedScope) -> list[str]:
        topics = list(scope.topics)
        if len(topics) <= GENERATION_TOPICS:
            return topics
        return self._rng.sample(topics, GENERATION_TOPICS)

    async def _generate_with_pipeline(
        self, scope: ResolvedScope, level: int, topics: Sequence[str], applicable: Mapping[str, bool],
        deficit: Sequence[str] | None = None,
    ) -> None:
        """Fast Lane sized for one session (`session_targets`): one round, no cache warm-up wave, wider
        concurrency. Level 3 also gets level 1 code questions for its A block. A short result is topped up once by
        `_prepare`; the planner counts what is already in the bank, so a second call only asks for the gap.
        D96: with a `deficit`, only the missing slots get targets and the whole run is capped at their total, so
        several § of a wide scope do not each generate the gap again."""
        from ..bank.pipeline import BankPipeline
        from ..bank.repository import PgBankRepository

        pipeline = BankPipeline(self._gateway(), PgBankRepository(self._pool, rag_pool=self._rag))
        # D102: a whole-subject scope spans several textbooks; a topic_id is '<book>#…'.
        books = list(dict.fromkeys(topic.split("#", 1)[0] for topic in topics)) or [scope.book]
        for plan_level, formats, targets in session_targets(level, applicable, deficit):
            if not formats or not targets:
                continue
            started = asyncio.get_running_loop().time()
            report = await pipeline.generate_now(
                books, plan_level, topics=list(topics), formats=formats, targets=targets, rounds=1,
                warmup=False, concurrency=ON_DEMAND_CONCURRENCY,
                max_requests=sum(targets.values()) if deficit is not None else None,
                lang=normalize_lang(getattr(scope, "lang", "kk")),   # D104: тапсырушының тілінде
            )
            # D94: per format, so a cost or speed audit reads the log instead of a paid rerun.
            logger.info(
                "on-demand generation finished",
                extra={"book": scope.book, "level": plan_level, "topics": len(topics),
                       "seconds": round(asyncio.get_running_loop().time() - started, 1),
                       "accepted": report.accepted, "rejected": report.rejected, "failed": report.failed,
                       "cost_usd": round(report.cost_usd, 4), "formats": report.formats_log()},
            )

    # ============================================================== гибрид MCQ іздеу (D96)

    async def _bank_mcqs(
        self,
        conn: Any,
        student_id: str,
        subject_id: str,
        query: retrieval.McqQuery,
        *,
        vector: Sequence[float] | None = None,
        exclude: Sequence[str] = (),
        only: Sequence[str] | None = None,
        lang: str | None = None,
    ) -> list[retrieval.BankMcq]:
        """Active level-1 MCQs of the subject, generated and imported, `topic_id` not required. Rows the learner saw
        recently are left out (λ of level 1, as in `_candidates`). A narrow query is prefiltered here by a superset
        of `retrieval.qualifies` (similarity, year range, stem substring); `only` (fresh ids) skips the prefilter.
        `lang` (D101, not 'kk'): the translation's era / subtopic / period are matched too (`alt_meta`); the vector
        stays the parent's, so nothing is re-embedded."""
        years = query.years
        rows = await conn.fetch(
            """
            select q.question_id::text as question_id, q.origin, q.topic_id, s.x_tier::text as tier,
                   q.era, q.subtopic, q.period_label, q.year_sort, q.fact_key, q.concept_key, x.similarity,
                   case when l.question_id is not null then l.leased_at end as leased_at,
                   nullif(concat_ws(' ', t.subtopic, t.era, t.period_label), '') as alt_meta
            from examiner.questions q
            join examiner.question_state s on s.question_id = q.question_id
            left join examiner.question_translations t on t.question_id = q.question_id and t.lang = $12::text
            cross join lateral (
              select case when $3::text is not null and q.content_embedding is not null
                          then (1 - (q.content_embedding operator(extensions.<=>) ($3::text)::extensions.vector))::float8
                     end as similarity
            ) x
            left join examiner.exam_item_leases l on l.question_id = q.question_id and l.leased_until > now()
            left join examiner.student_item_exposure e on e.question_id = q.question_id and e.student_id = $1::uuid
            where q.subject_id = $2::uuid and q.level = 1 and q.format::text = 'mcq' and s.status = 'active'
              and (e.question_id is null
                   or e.last_seen_at < now() - make_interval(days => ceil(e.n * 1.204 / $4::float8)::int))
              and not (q.question_id = any($5::text[]::uuid[]))
              and ($6::text[] is null or q.question_id = any($6::text[]::uuid[]))
              and ($7::boolean
                   or x.similarity >= $8::float8
                   or q.year_sort between $9::bigint and $10::bigint
                   or lower(concat_ws(' ', q.subtopic, q.era, q.period_label, t.subtopic, t.era, t.period_label))
                      like any($11::text[]))
            """,
            student_id, subject_id, _vector_literal(vector) if vector is not None else None, LAMBDA[1],
            list(exclude), list(only) if only is not None else None, query.broad or only is not None,
            retrieval.SIMILARITY_THRESHOLD,
            years[0] - retrieval.YEAR_TOLERANCE if years else None,
            years[1] + retrieval.YEAR_TOLERANCE if years else None,
            retrieval.like_patterns(query),
            None if lang in (None, "kk") else lang,
        )
        return [retrieval.BankMcq(**dict(row)) for row in rows]

    async def _hybrid_candidates(
        self, conn: Any, student_id: str, scope: ResolvedScope, slots: Sequence[Slot], tiers: Sequence[str]
    ) -> list[Candidate]:
        """MCQ candidates for a learner-written topic from the whole subject bank. Metadata only: no embedding call
        inside the transaction, so a bank hit stays $0 and fast. Unlinked rows are balanced by era/subtopic."""
        query = retrieval.parse_query(scope.query, scope.book_title)
        mcq_slots = sum(1 for slot in slots if slot.format in CODE_FORMATS or slot.format == "any_code")
        if not mcq_slots:
            return []
        rows = [row for row in await self._bank_mcqs(conn, student_id, scope.subject_id, query, lang=scope.lang)
                if row.tier in tiers]
        chosen = retrieval.select(rows, query, HYBRID_POOL_FACTOR * mcq_slots, self._rng)
        return [Candidate(row.question_id, row.topic_id or f"{row.era or ''}/{row.subtopic or ''}", "mcq", row.tier,
                          row.leased_at) for row in chosen]

    async def _query_vector(self, text: str) -> list[float] | None:
        try:
            return (await self._gateway().embed([text], model_key=QUESTION_EMBEDDING_KEY))[0]
        except (LLMUnavailableError, LLMRequestError, ValueError, KeyError, IndexError) as exc:
            logger.warning("mcq query embedding unavailable: %s", type(exc).__name__)
            return None

    async def assemble_mcqs(self, student_id: str, subject_id: str, query_text: str | None,
                            count: int, *, bank_only: bool = False, tiers: Sequence[str] | None = None,
                            taken: Iterable[str] = (), lang: str = "kk",
                            fill_to: int | None = None) -> retrieval.McqAssembly:
        """A custom MCQ set (e.g. 20–50 items) on a subject and an optional written topic (D96).

        The bank goes first, generated and imported together. A narrow topic is matched by metadata without any
        network call; only when that is short is the query embedded (cosine ≥ 0.76). Fast Lane generates only the
        deficit (`count − found`): a full bank hit makes no LLM call. New MCQs closer than cosine 0.88 to a chosen
        one are dropped. `bank_only` (D97, the mixed test): no embedding and no generation, a short bank stays
        short. `tiers` keeps only those x_tiers; `taken` are diversity keys already in the set.
        `lang` (D101): the subject's name in that language is not a topic word, and translated metadata matches.
        `fill_to` (D102): generation tops the set up to this size only, for a caller that needs a minimum and
        takes the rest from the bank; 0 generates nothing."""
        if not retrieval.MIN_SET <= count <= retrieval.MAX_SET:
            raise validation(f"Сұрақ саны {retrieval.MIN_SET}–{retrieval.MAX_SET} аралығында болады.",
                             {"fields": ["count"]})
        if lang == "kk":
            title = await self._pool.fetchval("select name_kk from corpus.subjects where id = $1::uuid", subject_id)
        else:
            title = await self._pool.fetchval(
                "select concat_ws(' ', name_kk, name_ru) from corpus.subjects where id = $1::uuid", subject_id)
        if title is None:
            raise not_found("Пән табылмады.")
        query = retrieval.parse_query(query_text, title)
        keep = set(tiers) if tiers is not None else None
        taken = tuple(taken)
        async with self._pool.acquire() as conn:
            rows = [row for row in await self._bank_mcqs(conn, student_id, subject_id, query, lang=lang)
                    if keep is None or row.tier in keep]
        chosen = retrieval.select(rows, query, count, self._rng, taken=taken)
        if bank_only:
            return retrieval.McqAssembly(tuple(row.question_id for row in chosen), len(chosen), 0, query.broad,
                                         tuple(row.tier for row in chosen))
        if not query.broad and len(chosen) < count:
            vector = await self._query_vector(query.text)  # no connection is held during the call
            if vector is not None:
                async with self._pool.acquire() as conn:
                    rows = [row for row in await self._bank_mcqs(conn, student_id, subject_id, query, vector=vector,
                                                                 lang=lang)
                            if keep is None or row.tier in keep]
                chosen = retrieval.select(rows, query, count, self._rng, taken=taken)
        from_bank = len(chosen)
        missing = retrieval.deficit(count if fill_to is None else min(count, fill_to), from_bank)
        generated = 0
        if missing and on_demand_enabled():
            # D104: әдепкі генератор тапсырманы сұраушының тілінде құрады (тестте берілген жалғаны — 3 аргумент).
            generator = self._mcq_generator
            fresh_ids = list(await (generator(subject_id, query, missing, lang=lang)
                                    if generator == self._generate_mcq_deficit
                                    else generator(subject_id, query, missing)))
            if fresh_ids:
                chosen_ids = [row.question_id for row in chosen]
                async with self._pool.acquire() as conn:
                    fresh = await self._bank_mcqs(conn, student_id, subject_id, query, exclude=chosen_ids,
                                                  only=fresh_ids, lang=lang)
                    closeness = await self._closeness(conn, [row.question_id for row in fresh], chosen_ids)
                fresh = retrieval.drop_near_duplicates(fresh, closeness)
                added = retrieval.select(fresh, retrieval.McqQuery(query.text, (), None), missing, self._rng,
                                         taken=[*taken, *(row.diversity_key for row in chosen)])
                chosen += added
                generated = len(added)
        return retrieval.McqAssembly(tuple(row.question_id for row in chosen), from_bank, generated, query.broad,
                                     tuple(row.tier for row in chosen))

    async def on_demand_used_today(self, student_id: str) -> int:
        """Exam sessions started today that needed generation (the daily cost guard, D93). Game rooms with generated
        questions are added by their own service against the same limit (D102)."""
        return int(await self._pool.fetchval(
            "select count(*)::int from examiner.sessions where student_id = $1::uuid "
            "and created_at >= date_trunc('day', now()) and composition ? 'on_demand'",
            student_id,
        ) or 0)

    async def assemble_tasks(self, student_id: str, subject_id: str, query_text: str | None, count: int,
                             **options: Any) -> tasks.TaskAssembly:
        """D104: ойынға аралас деңгейлі жинақ (код тексеретін форматтар, салмақпен). Банк бірінші; генерация тек
        тапшылыққа, `cap`-қа дейін және тек талап бойынша генерация қосулы болса."""
        if not on_demand_enabled():
            options["generate"] = False
        return await tasks.TaskAssembler(self, self._rng).assemble(student_id, subject_id, query_text, count,
                                                                   **options)

    async def record_practice(self, entries: Sequence[practice.PracticeEntry]) -> tuple[int, int]:
        """D104: ойындағы банк тапсырмасы — көрсетілгені exposure-ге, жауабы practice_answers-ке. Емтихан бағасына
        кірмейді. Қайтарады: (жауап саны, көрсетілген саны)."""
        return await practice.record_practice(self._pool, entries)

    async def ensure_translations(self, question_ids: Sequence[str], lang: str) -> int:
        """D103: жетпейтін аудармалар (question_id, lang) бір пакетпен жасалып, `question_translations`-ке
        сақталады; түпнұсқа өзгермейді. D104: түпнұсқа ru/en-де құрылған болса, kk-ге де аударылады; түпнұсқасы сол
        тілде тұрған тапсырма аударылмайды. Бос тізім, шек, қате не уақыт біту — 0: тапсырма түпнұсқа тілінде
        беріледі, сессия ешқашан тоқтамайды. Қайтарады: жаңа аударма саны."""
        target = normalize_lang(lang)
        ids = list(dict.fromkeys(str(i) for i in question_ids if i))
        if not ids:
            return 0
        try:
            rows = await self._pool.fetch(MISSING_TRANSLATIONS, ids, target)
            if not rows:
                return 0
            room = translation_daily_limit() - int(await self._pool.fetchval(TRANSLATIONS_TODAY) or 0)
        except asyncpg.PostgresError as exc:
            logger.warning("translation cache unavailable: %s", type(exc).__name__)
            return 0
        if room <= 0:
            logger.warning("daily translation limit reached", extra={"lang": target, "missing": len(rows)})
            return 0
        sources = [SourceQuestion(r["question_id"], _loads(r["question_content"]) or {}, r["explanation"], r["era"],
                                  r["subtopic"], r["period_label"], r.get("lang") or "kk") for r in rows[:room]]
        try:
            report = await asyncio.wait_for(translate_questions(sources, target, gateway=self._gateway()),
                                            TRANSLATE_TIMEOUT_S)
        except (asyncio.TimeoutError, LLMUnavailableError, LLMRequestError) as exc:
            logger.warning("question translation failed: %s", type(exc).__name__)
            return 0
        if not report.items:
            return 0
        items = report.items
        try:
            await self._pool.execute(
                INSERT_TRANSLATIONS, target, [t.question_id for t in items],
                [json.dumps(t.content, ensure_ascii=False) for t in items], [t.era for t in items],
                [t.subtopic for t in items], [t.period_label for t in items], [t.explanation for t in items],
                report.model, QUESTIONS_PROMPT_REF.version,
            )
        except asyncpg.PostgresError as exc:
            logger.warning("question translations were not stored: %s", type(exc).__name__)
            return 0
        logger.info("question translations stored", extra={
            "lang": target, "requested": report.requested, "stored": len(items), "rejected": report.rejected,
            "calls": report.calls, "cost_usd": round(report.cost_usd, 4)})
        return len(items)

    async def _translate_session(self, session_id: str, lang: str) -> int:
        # D104: kk сессияда да — ru/en-де құрылған тапсырманың қазақшасы керек (қазақ түпнұсқаға ештеңе жасалмайды).
        rows = await self._pool.fetch(
            "select question_id::text as question_id from examiner.session_items where session_id = $1::uuid",
            session_id,
        )
        return await self.ensure_translations([r["question_id"] for r in rows], lang)

    async def _serve_translated(self, student_id: str, session: ExamSession, lang: str) -> ExamSession:
        """Сессия ашылғаннан кейін (транзакция мен байланыстан тыс): тапсырушының тілінде жетпейтін аудармалар
        жасалып, сессия қайта оқылады. D104: kk-де де (басқа тілде құрылған тапсырма болса). Дайындалып жатқан
        сессия — өзгеріссіз."""
        if session.status != "active":
            return session
        if not await self._translate_session(session.session_id, lang):
            return session
        async with self._pool.acquire() as conn:
            return await self._session(conn, student_id, session.session_id)

    async def subjects_with_textbooks(self) -> set[str]:
        """Subjects whose textbooks are on the RAG database: only they can generate questions (D102)."""
        rows = await self._rag.fetch("select distinct subject_id::text as subject_id from corpus.paragraphs")
        return {row["subject_id"] for row in rows}

    @staticmethod
    async def _closeness(conn: Any, fresh_ids: Sequence[str], chosen_ids: Sequence[str]) -> dict[str, float]:
        """Best cosine of each fresh MCQ to the chosen ones, computed in SQL (no vectors leave the database)."""
        if not fresh_ids or not chosen_ids:
            return {}
        rows = await conn.fetch(
            """
            select n.question_id::text as question_id,
                   max(1 - (n.content_embedding operator(extensions.<=>) k.content_embedding))::float8 as similarity
            from examiner.questions n
            join examiner.questions k on k.question_id = any($2::text[]::uuid[]) and k.content_embedding is not null
            where n.question_id = any($1::text[]::uuid[]) and n.content_embedding is not null
            group by 1
            """,
            list(fresh_ids), list(chosen_ids),
        )
        return {row["question_id"]: row["similarity"] for row in rows}

    async def _generate_mcq_deficit(self, subject_id: str, query: retrieval.McqQuery, missing: int,
                                    lang: str = "kk") -> list[str]:
        """Fast Lane for exactly the missing MCQs on the topic's § (a random § for a broad set). A subject without
        textbooks on the RAG database has nothing to generate from: the set stays bank-only."""
        from ..bank.pipeline import BankPipeline
        from ..bank.repository import PgBankRepository

        if query.broad:
            topics = [row["topic_id"] for row in await self._rag.fetch(
                "select topic_id from corpus.paragraphs where subject_id = $1::uuid", subject_id)]
            if not topics:
                return []
            topic_id = self._rng.choice(topics)
        else:
            try:
                topic_id = await self.resolve_topic(subject_id, query.text)
            except ExaminerError:
                return []
        repo = PgBankRepository(self._pool, rag_pool=self._rag)
        need = _with_margin(missing, CODE_POOL_MARGIN)
        have = (await repo.stock(subject_id, 1)).get((topic_id, "mcq", "X1"), 0)
        since = await self._pool.fetchval("select now()")
        report = await BankPipeline(self._gateway(), repo).generate_now(
            [topic_id.split("#", 1)[0]], 1, topics=[topic_id], formats=["mcq"],
            targets={("mcq", "X1"): have + need}, max_requests=need, rounds=1, warmup=False,
            concurrency=ON_DEMAND_CONCURRENCY, lang=normalize_lang(lang),
        )
        logger.info("mcq deficit generation finished",
                    extra={"missing": missing, "requested": need, "accepted": report.accepted,
                           "cost_usd": round(report.cost_usd, 4)})
        rows = await self._pool.fetch(
            "select question_id::text as question_id from examiner.questions "
            "where topic_id = $1 and level = 1 and format::text = 'mcq' and created_at >= $2",
            topic_id, since,
        )
        return [row["question_id"] for row in rows]

    async def _still_preparing(self, session_id: str) -> bool:
        status = await self._pool.fetchval(
            "select status from examiner.sessions where session_id = $1::uuid", session_id
        )
        return status == "preparing"

    async def _activate(self, student_id: str, session_id: str, scope: ResolvedScope, level: int) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            row = await self._session_row(conn, student_id, session_id, lock=True)
            if row["status"] != "preparing":
                return  # the learner left meanwhile; the generated questions stay in the bank
            applicable = await self._applicability(conn, scope.subject_id)
            composition = build_composition(level, applicable)
            chosen = await self._pick(conn, student_id, scope, level, list(composition.slots), applicable)
            await self._add_items(
                conn, student_id, session_id, [(slot.tier, slot.block, c.question_id) for slot, c in chosen], 1
            )
            await conn.execute(
                "update examiner.sessions set status = 'active', started_at = now(), last_activity_at = now() "
                "where session_id = $1::uuid",
                session_id,
            )
        if scope.lang != "kk":
            # D103: генерацияланған сессия да оқушының тілінде (транзакциядан тыс, сәтсіз болса — қазақша).
            await self._translate_session(session_id, scope.lang)

    async def _fail_preparing(self, session_id: str, message: str) -> None:
        try:
            await self._pool.execute(
                """
                update examiner.sessions
                set status = 'abandoned', ended_at = now(),
                    composition = composition || jsonb_build_object('notice', $2::text)
                where session_id = $1::uuid and status = 'preparing'
                """,
                session_id, message,
            )
        except asyncpg.PostgresError as exc:
            logger.warning("preparing session was not closed: %s", type(exc).__name__)

    async def _add_items(
        self, conn: Any, student_id: str, session_id: str, items: Sequence[tuple[str, str | None, str]], first_position: int
    ) -> None:
        question_ids = [question_id for _, _, question_id in items]
        tiers = [tier for tier, _, _ in items]
        blocks = [block for _, block, _ in items]
        await conn.execute(
            f"""
            insert into examiner.session_items (session_id, question_id, position, tier, block, served_at, deadline_at)
            select $1::uuid, q, ($2::int + o - 1)::smallint, t, b,
                   case when o = 1 then now() end,
                   case when o = 1 and b = 'A' then now() + interval '{A_BLOCK_SECONDS} seconds' end
            from unnest($3::text[]::uuid[], $4::text[], $5::text[]) with ordinality as x(q, t, b, o)
            """,
            session_id, first_position, question_ids, tiers, blocks,
        )
        ordered = sorted(question_ids)
        await conn.execute(
            """
            insert into examiner.exam_item_leases (question_id, session_id, leased_at, leased_until)
            select q, $2::uuid, now(), 'infinity' from unnest($1::text[]::uuid[]) with ordinality as x(q, o)
            order by o
            on conflict (question_id) do update
              set session_id = excluded.session_id, leased_at = excluded.leased_at,
                  leased_until = excluded.leased_until
            """,
            ordered, session_id,
        )
        await conn.execute(
            """
            insert into examiner.student_item_exposure (student_id, question_id, n, last_seen_at)
            select $1::uuid, q, 1, now() from unnest($2::text[]::uuid[]) as q
            on conflict (student_id, question_id) do update
              set n = examiner.student_item_exposure.n + 1, last_seen_at = now()
            """,
            student_id, ordered,
        )
        if first_position == 1:
            await conn.execute(MODAL_BOOK, session_id)   # D107: сессияның оқулығы — тапсырмаларының көпшілігінікі

    # ============================================================== күйді оқу

    async def active(self, student_id: str) -> ExamSession | None:
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                await self._abandon_idle(conn, student_id)
                session_id = await conn.fetchval(
                    "select session_id::text from examiner.sessions where student_id = $1::uuid "
                    "and status in ('preparing', 'active', 'blocked')",
                    student_id,
                )
            if not session_id:
                return None
            await self._retry_pending_grades(conn, student_id, session_id)
            return await self._session(conn, student_id, session_id)

    async def get(self, student_id: str, session_id: str) -> ExamSession:
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                await self._abandon_idle(conn, student_id)
                session = await self._session_row(conn, student_id, session_id)
            if session["status"] == "active":
                await self._retry_pending_grades(conn, student_id, session_id)
            return await self._session(conn, student_id, session_id)

    async def _retry_pending_grades(self, conn: Any, student_id: str, session_id: str) -> None:
        """Егер провайдер уақытша істен шыққанда жауап pending болып қалса, сессияны оқығанда қайта бағалайды."""
        pending_rows = await conn.fetch(
            """
            select al.answer_id::text as answer_id, al.item_id::text as item_id, al.question_id::text as question_id,
                   al.answer, al.answer_text, al.c::int as c, q.format::text as format, q.question_content,
                   q.ecd_evidence, q.rubric_0_4, q.reference_context
            from examiner.answer_log al
            join examiner.questions q on q.question_id = al.question_id
            where al.session_id = $1::uuid and al.grade_status = 'pending' and al.answer_text is not null
            """,
            session_id,
        )
        if not pending_rows:
            return
        lang = await conn.fetchval(
            "select coalesce(composition ->> 'lang', 'kk') from examiner.sessions where session_id = $1::uuid",
            session_id,
        ) or "kk"
        for prow in pending_rows:
            fmt = prow["format"]
            is_hybrid = fmt in HYBRID_FORMATS
            max_score = 2 if is_hybrid else 4
            c_val = prow["c"] or 0
            try:
                grade_out = await grade_text_answer(
                    conn,
                    self._gateway(),
                    question_id=prow["question_id"],
                    format_name=fmt,
                    max_score=max_score,
                    answer_text=prow["answer_text"],
                    question_content=_loads(prow["question_content"]) or {},
                    key=(_loads(prow["ecd_evidence"]) or {}).get("code_check_target") or {},
                    rubric_0_4=_loads(prow["rubric_0_4"]),
                    reference_context=_loads(prow["reference_context"]),
                    item_id=prow["item_id"],
                    hybrid_base_c=c_val,
                    lang=lang,
                )
            except GradingDeferredError:
                continue

            total_s = (2 * c_val + grade_out.score) if is_hybrid else grade_out.score
            a_val = grade_out.score if is_hybrid else None
            async with conn.transaction():
                updated = await conn.execute(
                    """
                    update examiner.answer_log
                    set a = $2::smallint, s = $3::smallint, grade_source = $4, grade_status = $5,
                        review_reason = $6, evidence_quotes = $7::jsonb, grade_reason = $8,
                        grader_model = $9, prompt_version = $10, rubric_version = $11, graded_at = now()
                    where answer_id = $1::uuid and grade_status = 'pending'
                    """,
                    prow["answer_id"], a_val, total_s, grade_out.grade_source, grade_out.grade_status,
                    grade_out.review_reason, json.dumps(grade_out.evidence_quotes, ensure_ascii=False),
                    grade_out.grade_reason, grade_out.grader_model, grade_out.prompt_version,
                    grade_out.rubric_version,
                )
                if updated == "UPDATE 1":
                    if grade_out.embedding is not None and grade_out.grade_source == "llm" and fmt in CACHEABLE_TEXT_FORMATS:
                        await conn.execute(
                            """
                            insert into examiner.answer_vectors
                              (answer_id, question_id, value, cluster_state, embedding, embedding_model)
                            values ($1::uuid, $2::uuid, $3::smallint, 'candidate', ($4::text)::extensions.vector, $5)
                            on conflict (answer_id) do nothing
                            """,
                            prow["answer_id"], prow["question_id"], grade_out.score,
                            _vector_literal(grade_out.embedding), grade_out.embedding_model,
                        )
                    await conn.execute(
                        "update examiner.session_items set state = 'graded' where item_id = $1::uuid",
                        prow["item_id"],
                    )
                    session = await self._session_row(conn, student_id, session_id, lock=True)
                    if session["status"] == "active":
                        await self._advance(conn, student_id, session)

    async def _session_row(self, conn: Any, student_id: str, session_id: str, *, lock: bool = False) -> asyncpg.Record:
        row = await conn.fetchrow(
            f"""
            select session_id::text as session_id, status, level::int as level, composition,
                   strike_count::int as strike_count, started_at, created_at, book, subject_id::text as subject_id
            from examiner.sessions where session_id = $1::uuid and student_id = $2::uuid
            {'for update' if lock else ''}
            """,
            session_id, student_id,
        )
        if row is None:
            raise not_found("Сессия табылмады.")
        return row

    @staticmethod
    async def _items(conn: Any, session_id: str) -> list[asyncpg.Record]:
        return await conn.fetch(
            """
            select i.item_id::text as item_id, i.position::int as position, i.tier::text as tier, i.block,
                   i.served_at, i.deadline_at, i.state, q.format::text as format,
                   coalesce(t.question_content, q.question_content) as question_content,
                   q.ecd_evidence, g.s::int as s, (g.grade_status = 'final') as is_final,
                   coalesce(g.grade_status, 'pending') as grade_status, g.grade_source,
                   al.appealed_at
            from examiner.session_items i
            join examiner.questions q on q.question_id = i.question_id
            -- D101: a translated session (composition.lang) serves the translation; same option ids, so the key
            -- and the per-item shuffle hold. No translation, or a Kazakh session: the parent's content.
            join examiner.sessions ss on ss.session_id = i.session_id
            left join examiner.question_translations t
              on t.question_id = q.question_id and t.lang = coalesce(ss.composition ->> 'lang', 'kk')
            left join examiner.effective_grades g on g.item_id = i.item_id
            left join examiner.answer_log al on al.item_id = i.item_id
            where i.session_id = $1::uuid
            order by i.position
            """,
            session_id,
        )

    async def _dialog_turns(self, conn: Any, item_id: str) -> list[DialogTurnDTO]:
        rows = await conn.fetch(
            "select turn_no::int as turn_no, student_text, examiner_text from examiner.dialog_turns "
            "where item_id = $1::uuid order by turn_no",
            item_id,
        )
        return [DialogTurnDTO(turn_no=r["turn_no"], student_text=r["student_text"], examiner_text=r["examiner_text"])
                for r in rows]

    async def _session(self, conn: Any, student_id: str, session_id: str) -> ExamSession:
        row = await self._session_row(conn, student_id, session_id)
        # Егер ағымдағы A-блок тапсырмасына deadline_at қойылмаған болса — дәл осы сәтте басталады.
        await conn.execute(
            f"""
            update examiner.session_items
            set served_at = coalesce(served_at, now()),
                deadline_at = coalesce(served_at, now()) + interval '{A_BLOCK_SECONDS} seconds'
            where item_id = (
              select item_id from examiner.session_items
              where session_id = $1::uuid and state = 'open' order by position limit 1
            ) and block = 'A' and deadline_at is null
            """,
            session_id,
        )
        items = await self._items(conn, session_id)
        composition = _loads(row["composition"])
        open_items = [item for item in items if item["state"] == "open"]
        visible = row["status"] in ("active", "preparing")

        current_dto: SessionItem | None = None
        if visible and open_items:
            cur = open_items[0]
            turns = await self._dialog_turns(conn, cur["item_id"]) if cur["format"] in DIALOG_FORMATS else None
            key = (_loads(cur["ecd_evidence"]) or {}).get("code_check_target") or {}
            content = shuffle_content(cur["format"], _loads(cur["question_content"]), key, cur["item_id"])
            current_dto = SessionItem(
                item_id=cur["item_id"], position=cur["position"], tier=cur["tier"], block=cur["block"],
                format=cur["format"], content=content, served_at=cur["served_at"],
                deadline_at=cur["deadline_at"], state=cur["state"], turns=turns,
            )

        upcoming_dtos: list[SessionItem] = []
        if visible:
            for item in open_items[1:1 + PREFETCH]:
                if item["block"] == "A":
                    continue
                key = (_loads(item["ecd_evidence"]) or {}).get("code_check_target") or {}
                content = shuffle_content(item["format"], _loads(item["question_content"]), key, item["item_id"])
                upcoming_dtos.append(SessionItem(
                    item_id=item["item_id"], position=item["position"], tier=item["tier"], block=item["block"],
                    format=item["format"], content=content, served_at=item["served_at"],
                    deadline_at=item["deadline_at"], state=item["state"],
                ))

        return ExamSession(
            session_id=row["session_id"], status=row["status"], level=row["level"],
            scope=Scope.model_validate(composition["scope"]),
            progress=Progress(answered=len(items) - len(open_items), total=len(items)),
            current=current_dto,
            upcoming=upcoming_dtos,
            strike_count=row["strike_count"], started_at=row["started_at"] or row["created_at"],
            notice=localize(composition["notice"], composition.get("lang", "kk"))
            if row["status"] == "abandoned" and composition.get("notice") else None,
            mode=composition.get("mode", "level"),
            mix=Mix.model_validate(composition["mix"]) if composition.get("mix") else None,
        )

    # ============================================================== жауап пен модерация

    @staticmethod
    def _require_active(session: asyncpg.Record) -> None:
        if session["status"] == "blocked":
            raise ExaminerError(423, "SESSION_BLOCKED", "Сессия уақытша тоқтатылды. Мұғаліміңе хабарлас.")
        if session["status"] in ("completed", "abandoned"):
            raise ExaminerError(410, "SESSION_CLOSED", "Сессия аяқталған.")
        if session["status"] != "active":
            raise ExaminerError(409, "SESSION_NOT_ACTIVE", "Сессия әлі басталған жоқ.")

    @staticmethod
    async def _queue_explanation(conn: Any, item_id: str, bank_text: str | None) -> bool:
        """A wrong answer gets an explanation. When the question's bank row already has one (imported MCQs, D96),
        it is stored as ready at once: $0, no LLM call. Returns True when the LLM explanation must be generated."""
        text = (bank_text or "").strip()
        if text:
            await conn.execute(
                "insert into examiner.explanations (item_id, status, text, model, ready_at) "
                "values ($1::uuid, 'ready', $2, $3, now()) on conflict (item_id) do nothing",
                item_id, text, BANK_EXPLANATION_MODEL,
            )
            return False
        await conn.execute(
            "insert into examiner.explanations (item_id, status) values ($1::uuid, 'pending') "
            "on conflict (item_id) do nothing",
            item_id,
        )
        return True

    async def _fetch_open_current_item(self, conn: Any, session_id: str, item_id: str) -> asyncpg.Record:
        item = await conn.fetchrow(
            """
            select i.item_id::text as item_id, i.state, i.tier::text as tier, i.block,
                   i.position::int as position, i.served_at, i.deadline_at,
                   q.question_id::text as question_id, q.format::text as format, q.question_content,
                   q.ecd_evidence, q.rubric_0_4, q.socratic_checkpoints, q.reference_context,
                   coalesce(nullif(btrim(t.explanation), ''), q.explanation) as explanation
            from examiner.session_items i
            join examiner.questions q on q.question_id = i.question_id
            -- D101: a wrong answer in a translated session gets the translation's stored explanation ($0).
            join examiner.sessions ss on ss.session_id = i.session_id
            left join examiner.question_translations t
              on t.question_id = q.question_id and t.lang = coalesce(ss.composition ->> 'lang', 'kk')
            where i.item_id = $1::uuid and i.session_id = $2::uuid
            """,
            item_id, session_id,
        )
        if item is None:
            raise not_found("Тапсырма табылмады.")
        if item["state"] != "open":
            raise ExaminerError(409, "ALREADY_ANSWERED", "Бұл тапсырмаға жауап берілген.")
        current_pos = await conn.fetchval(
            "select min(position)::int from examiner.session_items where session_id = $1::uuid and state = 'open'",
            session_id,
        )
        if item["position"] != current_pos:
            raise validation("Тапсырмалар ретімен беріледі: алдымен ағымдағы тапсырмаға жауап бер.")
        return item

    async def _raise_alert(
        self,
        conn: Any,
        *,
        student_id: str,
        category: str,
        evidence_text: str,
        severity: str,
        context: dict[str, Any],
    ) -> str | None:
        """Мұғалімнің бір дабыл кірісіне жазады (ortaq §1, §5; D85): Examiner тек INSERT жасайды.

        Дабыл жазылмаса да страйк сақталады: savepoint ішінде, қатесі тек логқа түседі."""
        alert_id = str(uuid.uuid4())
        try:
            async with conn.transaction():
                ready = await conn.fetchval("select to_regclass('public.security_alerts') is not null")
                if not ready:
                    return None
                await conn.execute(
                    """
                    insert into public.security_alerts
                      (alert_id, source_system, student_id, severity, category, evidence_text, context_ref)
                    values ($1::uuid, 'examiner', $2::uuid, $3, $4, $5, $6::jsonb)
                    """,
                    alert_id, student_id, severity, category, evidence_text[:4000],
                    json.dumps(context, ensure_ascii=False),
                )
        except asyncpg.PostgresError as exc:
            logger.warning("security alert was not written: %s", type(exc).__name__)
            return None
        return alert_id

    async def _apply_strike(
        self,
        conn: Any,
        *,
        student_id: str,
        session_id: str,
        item: asyncpg.Record,
        category: str,
        evidence_text: str,
        raw_answer: dict[str, Any],
    ) -> Moderation:
        active_count = await conn.fetchval(
            "select count(*)::int from examiner.moderation_events where session_id = $1::uuid and revoked_at is null",
            session_id,
        )
        strike_no = min(2, int(active_count or 0) + 1)
        alert_id = await self._raise_alert(
            conn, student_id=student_id, category=category, evidence_text=evidence_text,
            severity="soft" if strike_no == 1 else "hard",
            context={"session_id": session_id, "item_id": str(item["item_id"]), "strike_no": strike_no},
        )
        await conn.execute(
            """
            insert into examiner.moderation_events
              (session_id, item_id, student_id, strike_no, category, evidence_text, alert_id)
            values ($1::uuid, $2::uuid, $3::uuid, $4::smallint, $5, $6, $7::uuid)
            """,
            session_id, item["item_id"], student_id, strike_no, category, evidence_text[:4000], alert_id,
        )
        if strike_no == 1:
            await conn.execute(
                "update examiner.sessions set strike_count = 1, last_activity_at = now() where session_id = $1::uuid",
                session_id,
            )
            return Moderation(
                strike_count=1,
                message="Ескерту (1/2): жауап академиялық ережеге сай емес. Осы тапсырмаға қайта жауап беріп көр.",
                retry_allowed=True,
            )
        # 2-ші страйк: s = 0, сессия уақытша бұғатталады (ended_at NULL болып қалады!).
        await conn.execute(
            """
            insert into examiner.answer_log
              (item_id, session_id, student_id, question_id, x_tier, answer, answer_text, late,
               s, grade_source, grade_status, graded_at)
            values ($1::uuid, $2::uuid, $3::uuid, $4::uuid, $5::text, $6::jsonb, $7, false,
                    0, 'moderation', 'final', now())
            """,
            item["item_id"], session_id, student_id, item["question_id"], item["tier"],
            json.dumps(raw_answer, ensure_ascii=False), evidence_text[:4000],
        )
        await conn.execute(
            "update examiner.session_items set state = 'graded' where item_id = $1::uuid",
            item["item_id"],
        )
        await conn.execute(
            "update examiner.sessions set strike_count = 2, status = 'blocked', last_activity_at = now() "
            "where session_id = $1::uuid",
            session_id,
        )
        await self._release_leases(conn, session_id)
        return Moderation(
            strike_count=2,
            message="Сессия ереже бұзушылыққа байланысты уақытша тоқтатылды (2/2). Мұғалімің қарайды.",
            retry_allowed=False,
        )

    async def answer(self, student_id: str, session_id: str, item_id: str, request: AnswerRequest) -> AnswerResult:
        request_id = str(request.client_request_id)
        endpoint = f"POST /sessions/{session_id}/items/{item_id}/answer"
        request_hash = _hash(endpoint, request.answer)

        async with self._pool.acquire() as conn:
            # 1) Қысқа оқу: қайталау, күй және формат тексеру
            async with conn.transaction():
                replay = await self._replay(conn, student_id, request_id, request_hash)
                if replay is not None:
                    return AnswerResult.model_validate(replay)
                session = await self._session_row(conn, student_id, session_id)
                self._require_active(session)
                item = await self._fetch_open_current_item(conn, session_id, item_id)
                composition = _loads(session["composition"])
                topic_ctx = (composition.get("scope") or {}).get("title", "")
                lang = composition.get("lang", "kk")  # D101/D103: оқушыға көрінетін мәтін осы тілде

            fmt = item["format"]
            if fmt in DIALOG_FORMATS:
                raise validation("Диалог тапсырмасы `/turns` ағыны арқылы орындалады.")
            content = _loads(item["question_content"]) or {}
            key = (_loads(item["ecd_evidence"]) or {}).get("code_check_target") or {}
            rubric = _loads(item["rubric_0_4"])
            ref_ctx = _loads(item["reference_context"])

            # A-блок таймерін сервер тексереді (bagalau §4.2)
            now_utc = await conn.fetchval("select now()")
            is_late = bool(item["block"] == "A" and item["deadline_at"] is not None and now_utc > item["deadline_at"])

            # Тек код форматтары немесе мерзімі өткен A-блок
            spawn_explanation = False
            spawn_t8_payload: dict[str, Any] | None = None

            if is_late or fmt in CODE_FORMATS:
                if is_late:
                    c = 0
                else:
                    try:
                        c = check_answer(fmt, content, key, request.answer)
                    except AnswerInvalid as exc:
                        raise validation(str(exc)) from exc
                async with conn.transaction():
                    replay = await self._replay(conn, student_id, request_id, request_hash)
                    if replay is not None:
                        return AnswerResult.model_validate(replay)
                    session = await self._session_row(conn, student_id, session_id, lock=True)
                    self._require_active(session)
                    item = await self._fetch_open_current_item(conn, session_id, item_id)
                    await conn.execute(
                        """
                        insert into examiner.answer_log (item_id, session_id, student_id, question_id, x_tier, answer,
                                                         late, c, s, grade_source, grade_status, graded_at)
                        values ($1::uuid, $2::uuid, $3::uuid, $4::uuid, $5::text, $6::jsonb, $7, $8::smallint,
                                $9::smallint, 'code', 'final', now())
                        """,
                        item_id, session_id, student_id, item["question_id"], item["tier"],
                        json.dumps(request.answer, ensure_ascii=False), is_late, c, 4 * c,
                    )
                    await conn.execute("update examiner.session_items set state = 'graded' where item_id = $1::uuid", item_id)
                    explained = c == 0 and not is_late
                    if explained:
                        spawn_explanation = await self._queue_explanation(conn, item_id, item.get("explanation"))
                    await self._advance(conn, student_id, session)
                    result = AnswerResult(
                        item_id=item_id,
                        check="correct" if c else "incorrect",
                        late=is_late,
                        # D107: түсіндірме дайындалады, бірақ деңгейлік емтиханда тек нәтиже бетінде көрінеді.
                        explanation="pending" if explained and _is_mixed(session) else "none",
                        moderation=None,
                        session=await self._session(conn, student_id, session_id),
                    )
                    await self._remember(conn, student_id, request_id, endpoint, request_hash,
                                         result.model_dump(mode="json"))
                if spawn_explanation:
                    self._spawn(generate_explanation(
                        self._pool, self._gateway(), item_id=item_id, question_content=content,
                        key=key, reference_context=ref_ctx, student_answer=request.answer, lang=lang,
                    ))
                return result

            # Гибрид және ашық ЖИ форматтары
            is_hybrid = fmt in HYBRID_FORMATS
            hybrid_c: int | None = None
            eval_text: str | None = None
            if is_hybrid:
                try:
                    hybrid_c, eval_text = check_hybrid_answer(fmt, content, key, request.answer)
                except AnswerInvalid as exc:
                    raise validation(str(exc)) from exc
            else:
                try:
                    eval_text = extract_text_answer(fmt, request.answer)
                except AnswerInvalid as exc:
                    raise validation(str(exc)) from exc
                if fmt == "feynman" and feynman_too_short(content, eval_text):
                    raise validation(FEYNMAN_TOO_SHORT)   # D107: ЖИ шақырылмайды, оқушы толықтырады

            # Гибридте код сәйкессіздігі (c = 0) немесе түзету қажет емес (true_false_fix + is_true=True)
            if is_hybrid and (hybrid_c == 0 or eval_text is None):
                s_val = 4 * (hybrid_c or 0)
                async with conn.transaction():
                    replay = await self._replay(conn, student_id, request_id, request_hash)
                    if replay is not None:
                        return AnswerResult.model_validate(replay)
                    session = await self._session_row(conn, student_id, session_id, lock=True)
                    self._require_active(session)
                    item = await self._fetch_open_current_item(conn, session_id, item_id)
                    await conn.execute(
                        """
                        insert into examiner.answer_log (item_id, session_id, student_id, question_id, x_tier, answer,
                                                         late, c, s, grade_source, grade_status, graded_at)
                        values ($1::uuid, $2::uuid, $3::uuid, $4::uuid, $5::text, $6::jsonb, false, $7::smallint,
                                $8::smallint, 'code', 'final', now())
                        """,
                        item_id, session_id, student_id, item["question_id"], item["tier"],
                        json.dumps(request.answer, ensure_ascii=False), hybrid_c, s_val,
                    )
                    await conn.execute("update examiner.session_items set state = 'graded' where item_id = $1::uuid", item_id)
                    explained = hybrid_c == 0
                    if explained:
                        spawn_explanation = await self._queue_explanation(conn, item_id, item.get("explanation"))
                    await self._advance(conn, student_id, session)
                    result = AnswerResult(
                        item_id=item_id,
                        check="correct" if s_val >= 3 else "incorrect",
                        late=False,
                        explanation="pending" if explained and _is_mixed(session) else "none",
                        moderation=None,
                        session=await self._session(conn, student_id, session_id),
                    )
                    await self._remember(conn, student_id, request_id, endpoint, request_hash,
                                         result.model_dump(mode="json"))
                if spawn_explanation:
                    self._spawn(generate_explanation(
                        self._pool, self._gateway(), item_id=item_id, question_content=content,
                        key=key, reference_context=ref_ctx, student_answer=request.answer, lang=lang,
                    ))
                return result

            assert eval_text is not None
            prompt_text = " ".join(
                str(content.get(k) or "") for k in ("stem", "statement", "scenario", "task_prompt", "concept")
            ).strip()
            code_reject = check_code_filter(eval_text, prompt_text)
            if code_reject is not None:
                raise ExaminerError(422, "ANSWER_FILTERED", code_reject)

            gw = self._gateway()
            mod = await moderate_text(gw, eval_text, topic_context=topic_ctx)
            if mod.flagged:
                async with conn.transaction():
                    replay = await self._replay(conn, student_id, request_id, request_hash)
                    if replay is not None:
                        return AnswerResult.model_validate(replay)
                    session = await self._session_row(conn, student_id, session_id, lock=True)
                    self._require_active(session)
                    item = await self._fetch_open_current_item(conn, session_id, item_id)
                    moderation_dto = await self._apply_strike(
                        conn, student_id=student_id, session_id=session_id, item=item,
                        category=mod.category, evidence_text=eval_text, raw_answer=request.answer,
                    )
                    moderation_dto = moderation_dto.model_copy(
                        update={"message": localize(moderation_dto.message, lang)})  # D103
                    result = AnswerResult(
                        item_id=item_id,
                        check="pending" if moderation_dto.retry_allowed else "incorrect",
                        late=False,
                        explanation="none",
                        moderation=moderation_dto,
                        session=await self._session(conn, student_id, session_id),
                    )
                    await self._remember(conn, student_id, request_id, endpoint, request_hash,
                                         result.model_dump(mode="json"))
                    return result

            # 3-сатылы ЖИ / кэш бағалауы (транзакция сыртында)
            max_score = 2 if is_hybrid else 4
            deferred = False
            grade_out = None
            try:
                grade_out = await grade_text_answer(
                    conn,
                    gw,
                    question_id=item["question_id"],
                    format_name=fmt,
                    max_score=max_score,
                    answer_text=eval_text,
                    question_content=content,
                    key=key,
                    rubric_0_4=rubric,
                    reference_context=ref_ctx,
                    item_id=item_id,
                    hybrid_base_c=hybrid_c or 0,
                    lang=lang,
                )
            except GradingDeferredError:
                deferred = True

            async with conn.transaction():
                replay = await self._replay(conn, student_id, request_id, request_hash)
                if replay is not None:
                    return AnswerResult.model_validate(replay)
                session = await self._session_row(conn, student_id, session_id, lock=True)
                self._require_active(session)
                item = await self._fetch_open_current_item(conn, session_id, item_id)
                ans_hash = answer_hash(eval_text) if fmt in CACHEABLE_TEXT_FORMATS else None
                if deferred or grade_out is None:
                    await conn.execute(
                        """
                        insert into examiner.answer_log
                          (item_id, session_id, student_id, question_id, x_tier, answer, answer_text, answer_hash,
                           late, c, grade_status)
                        values ($1::uuid, $2::uuid, $3::uuid, $4::uuid, $5::text, $6::jsonb, $7, $8,
                                false, $9::smallint, 'pending')
                        """,
                        item_id, session_id, student_id, item["question_id"], item["tier"],
                        json.dumps(request.answer, ensure_ascii=False), eval_text, ans_hash, hybrid_c,
                    )
                    await conn.execute(
                        "update examiner.session_items set state = 'grading' where item_id = $1::uuid", item_id
                    )
                    check_label: str = "pending"
                else:
                    total_s = (2 * (hybrid_c or 0) + grade_out.score) if is_hybrid else grade_out.score
                    a_val = grade_out.score if is_hybrid else None
                    answer_id = await conn.fetchval(
                        """
                        insert into examiner.answer_log
                          (item_id, session_id, student_id, question_id, x_tier, answer, answer_text, answer_hash,
                           late, c, a, s, grade_source, grade_status, review_reason, evidence_quotes, grade_reason,
                           grader_model, prompt_version, rubric_version, graded_at)
                        values ($1::uuid, $2::uuid, $3::uuid, $4::uuid, $5::text, $6::jsonb, $7, $8,
                                false, $9::smallint, $10::smallint, $11::smallint, $12, $13, $14, $15::jsonb, $16,
                                $17, $18, $19, now())
                        returning answer_id::text
                        """,
                        item_id, session_id, student_id, item["question_id"], item["tier"],
                        json.dumps(request.answer, ensure_ascii=False), eval_text, ans_hash,
                        hybrid_c, a_val, total_s, grade_out.grade_source, grade_out.grade_status,
                        grade_out.review_reason, json.dumps(grade_out.evidence_quotes, ensure_ascii=False),
                        grade_out.grade_reason, grade_out.grader_model, grade_out.prompt_version,
                        grade_out.rubric_version,
                    )
                    if (
                        grade_out.embedding is not None
                        and grade_out.grade_source == "llm"
                        and fmt in CACHEABLE_TEXT_FORMATS
                    ):
                        await conn.execute(
                            """
                            insert into examiner.answer_vectors
                              (answer_id, question_id, value, cluster_state, embedding, embedding_model)
                            values ($1::uuid, $2::uuid, $3::smallint, 'candidate', ($4::text)::extensions.vector, $5)
                            on conflict (answer_id) do nothing
                            """,
                            answer_id, item["question_id"], grade_out.score,
                            _vector_literal(grade_out.embedding), grade_out.embedding_model,
                        )
                        spawn_t8_payload = {
                            "answer_id": answer_id,
                            "primary_value": grade_out.score,
                            "max_score": max_score,
                            "answer_text": eval_text,
                            "question_content": content,
                            "key": key,
                            "rubric_0_4": rubric,
                            "reference_context": ref_ctx,
                            "format_name": fmt,
                        }
                    await conn.execute(
                        "update examiner.session_items set state = 'graded' where item_id = $1::uuid", item_id
                    )
                    check_label = "correct" if total_s >= 3 else "incorrect"

                await self._advance(conn, student_id, session)
                result = AnswerResult(
                    item_id=item_id,
                    check=check_label,  # type: ignore[arg-type]
                    late=False,
                    explanation="none",
                    moderation=None,
                    session=await self._session(conn, student_id, session_id),
                )
                await self._remember(conn, student_id, request_id, endpoint, request_hash, result.model_dump(mode="json"))

            if spawn_t8_payload is not None:
                self._spawn(verify_candidate_vector(self._pool, gw, **spawn_t8_payload))
            return result

    # ============================================================== түсіндірме, диалог, шағым

    async def explanation(self, student_id: str, session_id: str, item_id: str) -> tuple[int, ExplanationResponse]:
        async with self._pool.acquire() as conn:
            session = await self._session_row(conn, student_id, session_id)
            if not explanation_visible(session):
                raise ExaminerError(403, "EXPLANATION_AFTER_EXAM", EXPLANATION_AFTER_EXAM)
            row = await conn.fetchrow(
                """
                select e.status, e.text
                from examiner.explanations e
                join examiner.session_items i on i.item_id = e.item_id
                where e.item_id = $1::uuid and i.session_id = $2::uuid
                """,
                item_id, session_id,
            )
        if row is None:
            raise not_found("Түсіндірме табылмады.")
        status_code = 202 if row["status"] == "pending" else 200
        return status_code, ExplanationResponse(status=row["status"], text=row["text"])

    async def stream_turn(
        self, student_id: str, session_id: str, item_id: str, request: DialogTurnRequest
    ) -> AsyncIterator[str]:
        """Сократтық диалог пен «ЖИ-ді оқыт» қадамы (SSE). Клиент үзсе де, сервер жауапты жазады."""
        req_id = str(request.client_request_id)
        text = request.text.strip()
        async with self._pool.acquire() as conn:
            session = await self._session_row(conn, student_id, session_id)
            self._require_active(session)
            item = await self._fetch_open_current_item(conn, session_id, item_id)
            if item["format"] not in DIALOG_FORMATS:
                raise validation("Бұл формат диалогты қолдамайды.")

            existing = await conn.fetchrow(
                "select turn_no::int as turn_no, examiner_text, completed_at from examiner.dialog_turns "
                "where item_id = $1::uuid and client_request_id = $2::uuid",
                item_id, req_id,
            )
            if existing is not None:
                ex_text = existing["examiner_text"] or ""
                total_turns = await conn.fetchval(
                    "select count(*)::int from examiner.dialog_turns where item_id = $1::uuid", item_id
                )
                done_flag = existing["turn_no"] >= MAX_DIALOG_TURNS
                cur_session = await self._session(conn, student_id, session_id)

                async def _replay_stream() -> AsyncIterator[str]:
                    if ex_text:
                        yield _sse("token", {"text": ex_text})
                    yield _sse("done", {
                        "turn_no": existing["turn_no"],
                        "total_turns": total_turns,
                        "dialog_complete": done_flag,
                        "session": cur_session.model_dump(mode="json"),
                    })

                return _replay_stream()

            content = _loads(item["question_content"]) or {}
            key = (_loads(item["ecd_evidence"]) or {}).get("code_check_target") or {}
            ref_ctx = _loads(item["reference_context"])
            rubric = _loads(item["rubric_0_4"])
            checkpoints = _loads(item["socratic_checkpoints"])
            prompt_text = " ".join(str(content.get(k) or "") for k in ("stem", "situation", "opening_question")).strip()

            code_reject = check_code_filter(text, prompt_text)
            if code_reject is not None:
                raise ExaminerError(422, "ANSWER_FILTERED", code_reject)

            composition = _loads(session["composition"])
            topic_ctx = (composition.get("scope") or {}).get("title", "")
            lang = composition.get("lang", "kk")  # D103: диалог оқушының тілінде
            gw = self._gateway()
            mod = await moderate_text(gw, text, topic_context=topic_ctx)
            if mod.flagged:
                async with conn.transaction():
                    session_locked = await self._session_row(conn, student_id, session_id, lock=True)
                    self._require_active(session_locked)
                    item_locked = await self._fetch_open_current_item(conn, session_id, item_id)
                    moderation_dto = await self._apply_strike(
                        conn, student_id=student_id, session_id=session_id, item=item_locked,
                        category=mod.category, evidence_text=text, raw_answer={"text": text},
                    )
                    moderation_dto = moderation_dto.model_copy(
                        update={"message": localize(moderation_dto.message, lang)})  # D103
                    updated_session = await self._session(conn, student_id, session_id)

                async def _moderation_stream() -> AsyncIterator[str]:
                    yield _sse("done", {
                        "dialog_complete": not moderation_dto.retry_allowed,
                        "moderation": moderation_dto.model_dump(mode="json"),
                        "session": updated_session.model_dump(mode="json"),
                    })

                return _moderation_stream()

            history = await conn.fetch(
                "select turn_no::int as turn_no, student_text, examiner_text from examiner.dialog_turns "
                "where item_id = $1::uuid order by turn_no",
                item_id,
            )
            if len(history) >= MAX_DIALOG_TURNS:
                raise validation("Диалог қадамдарының шегіне жеттің.")
            turn_no = len(history) + 1
            await conn.execute(
                """
                insert into examiner.dialog_turns (item_id, turn_no, student_text, client_request_id)
                values ($1::uuid, $2::smallint, $3, $4::uuid)
                """,
                item_id, turn_no, text, req_id,
            )

        messages = build_dialog_messages(
            format_name=item["format"],
            content=content,
            key=key,
            reference_context=ref_ctx,
            history_turns=[dict(r) for r in history],
            student_text=text,
            turn_no=turn_no,
            checkpoints=checkpoints,
            lang=lang,
        )
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

        async def _produce() -> None:
            # Ағын мен базадағы мәтін әрпі мен бос орнына дейін бірдей (D81): соңғы кесек strip()-пен кесілмейді.
            stream_filter = DialogStreamFilter()
            try:
                async with self._pool.acquire() as pconn:
                    async for piece in gw.stream(Task.EXAMINER_DIALOG, DIALOG_PROMPT_REF, messages):
                        if not piece:
                            continue
                        chunk = stream_filter.feed(piece)
                        if chunk:
                            await queue.put(("token", {"text": chunk}))
                    tail, clean_reply, saw_end = stream_filter.finish()
                    if tail:
                        await queue.put(("token", {"text": tail}))
                    dialog_complete = (turn_no >= MAX_DIALOG_TURNS) or saw_end
                    route_model = gw.config.route(Task.EXAMINER_DIALOG).model
                    model_name = gw.config.models[route_model].model or route_model

                    await pconn.execute(
                        """
                        update examiner.dialog_turns
                        set examiner_text = $3, model = $4, prompt_version = $5, completed_at = now()
                        where item_id = $1::uuid and turn_no = $2::smallint
                        """,
                        item_id, turn_no, clean_reply or "...", model_name, DIALOG_PROMPT_REF.version,
                    )

                    if dialog_complete:
                        turns_all = await pconn.fetch(
                            "select turn_no::int as turn_no, student_text, examiner_text from examiner.dialog_turns "
                            "where item_id = $1::uuid order by turn_no",
                            item_id,
                        )
                        transcript_lines = []
                        student_only = []
                        for t in turns_all:
                            student_only.append(t["student_text"])
                            transcript_lines.append(f"Оқушы ({t['turn_no']}): {t['student_text']}")
                            if t["examiner_text"]:
                                transcript_lines.append(f"ЖИ: {t['examiner_text']}")
                        answer_text = "\n\n".join(student_only)
                        transcript_payload = {"turns": [dict(t) for t in turns_all], "text": answer_text}
                        deferred = False
                        grade_out = None
                        try:
                            grade_out = await grade_text_answer(
                                pconn,
                                gw,
                                question_id=item["question_id"],
                                format_name=item["format"],
                                max_score=4,
                                answer_text=answer_text,
                                question_content={**content, "dialog_transcript": "\n".join(transcript_lines)},
                                key=key,
                                rubric_0_4=rubric,
                                reference_context=ref_ctx,
                                item_id=item_id,
                                lang=lang,
                            )
                        except GradingDeferredError:
                            deferred = True

                        async with pconn.transaction():
                            sess_locked = await self._session_row(pconn, student_id, session_id, lock=True)
                            if deferred or grade_out is None:
                                await pconn.execute(
                                    """
                                    insert into examiner.answer_log
                                      (item_id, session_id, student_id, question_id, x_tier, answer, answer_text,
                                       late, grade_status)
                                    values ($1::uuid, $2::uuid, $3::uuid, $4::uuid, $5::text, $6::jsonb, $7,
                                            false, 'pending')
                                    on conflict (item_id) do nothing
                                    """,
                                    item_id, session_id, student_id, item["question_id"], item["tier"],
                                    json.dumps(transcript_payload, ensure_ascii=False), answer_text,
                                )
                                await pconn.execute(
                                    "update examiner.session_items set state = 'grading' where item_id = $1::uuid",
                                    item_id,
                                )
                            else:
                                await pconn.execute(
                                    """
                                    insert into examiner.answer_log
                                      (item_id, session_id, student_id, question_id, x_tier, answer, answer_text,
                                       late, s, grade_source, grade_status, review_reason, evidence_quotes,
                                       grade_reason, grader_model, prompt_version, rubric_version, graded_at)
                                    values ($1::uuid, $2::uuid, $3::uuid, $4::uuid, $5::text, $6::jsonb, $7,
                                            false, $8::smallint, $9, $10, $11, $12::jsonb, $13, $14, $15, $16, now())
                                    on conflict (item_id) do nothing
                                    """,
                                    item_id, session_id, student_id, item["question_id"], item["tier"],
                                    json.dumps(transcript_payload, ensure_ascii=False), answer_text,
                                    grade_out.score, grade_out.grade_source, grade_out.grade_status,
                                    grade_out.review_reason, json.dumps(grade_out.evidence_quotes, ensure_ascii=False),
                                    grade_out.grade_reason, grade_out.grader_model, grade_out.prompt_version,
                                    grade_out.rubric_version,
                                )
                                await pconn.execute(
                                    "update examiner.session_items set state = 'graded' where item_id = $1::uuid",
                                    item_id,
                                )
                            await self._advance(pconn, student_id, sess_locked)

                    cur_session = await self._session(pconn, student_id, session_id)
                    await queue.put(("done", {
                        "turn_no": turn_no,
                        "dialog_complete": dialog_complete,
                        "session": cur_session.model_dump(mode="json"),
                    }))
            except (LLMUnavailableError, LLMRequestError, LLMStreamInterrupted) as exc:
                logger.warning("dialog stream failed on turn %s: %s", turn_no, type(exc).__name__)
                try:
                    async with self._pool.acquire() as pconn:
                        await pconn.execute(
                            "delete from examiner.dialog_turns where item_id = $1::uuid and turn_no = $2::smallint "
                            "and completed_at is null",
                            item_id, turn_no,
                        )
                except Exception:  # noqa: BLE001
                    pass
                await queue.put(("error", {"code": "SERVICE_UNAVAILABLE", "message": "Диалог уақытша қолжетімсіз. Қайталап көр."}))
            except Exception as exc:  # noqa: BLE001
                logger.exception("dialog unexpected failure: %s", type(exc).__name__)
                await queue.put(("error", {"code": "INTERNAL_ERROR", "message": "Диалог кезінде қате шықты."}))
            finally:
                await queue.put(None)

        self._spawn(_produce())

        async def _sse_gen() -> AsyncIterator[str]:
            while True:
                ev = await queue.get()
                if ev is None:
                    break
                name, data = ev
                yield _sse(name, data)

        return _sse_gen()

    async def appeal(
        self, student_id: str, session_id: str, item_id: str, request: AppealRequest
    ) -> AppealResponse:
        request_id = str(request.client_request_id)
        endpoint = f"POST /sessions/{session_id}/items/{item_id}/appeal"
        request_hash = _hash(endpoint, {"reason": request.reason})
        async with self._pool.acquire() as conn, conn.transaction():
            replay = await self._replay(conn, student_id, request_id, request_hash)
            if replay is not None:
                return AppealResponse.model_validate(replay)
            session = await self._session_row(conn, student_id, session_id)
            row = await conn.fetchrow(
                """
                select al.answer_id::text as grade_id, al.grade_source, al.a
                from examiner.answer_log al
                where al.item_id = $1::uuid and al.session_id = $2::uuid and al.student_id = $3::uuid
                """,
                item_id, session_id, student_id,
            )
            if row is None:
                raise not_found("Жауап табылмады.")
            if row["grade_source"] == "code" and row["a"] is None:
                raise validation("Код арқылы тексерілген тапсырмаға ЖИ шағымы берілмейді.")
            await conn.execute(
                """
                update examiner.answer_log
                set appeal_text = $2, appealed_at = coalesce(appealed_at, now()),
                    review_reason = 'appeal', grade_status = 'provisional',
                    confirmed_by = null, confirmed_at = null
                where answer_id = $1::uuid
                """,
                row["grade_id"], request.reason.strip(),
            )
            if session["status"] == "completed":
                await recompute_session_result(conn, session_id)
            response = AppealResponse(item_id=item_id, grade_id=row["grade_id"], status="appealed")
            await self._remember(conn, student_id, request_id, endpoint, request_hash, response.model_dump(mode="json"))
            return response

    # ============================================================== сессияны жылжыту

    async def _advance(self, conn: Any, student_id: str, session: asyncpg.Record) -> None:
        session_id = session["session_id"]
        served = await conn.fetchval(
            f"""
            update examiner.session_items
            set served_at = coalesce(served_at, now()),
                deadline_at = case
                    when block = 'A' and deadline_at is null then coalesce(served_at, now()) + interval '{A_BLOCK_SECONDS} seconds'
                    else deadline_at
                end
            where item_id = (select item_id from examiner.session_items
                             where session_id = $1::uuid and state = 'open' order by position limit 1)
            returning item_id
            """,
            session_id,
        )
        if served is not None:
            await conn.execute("update examiner.sessions set last_activity_at = now() where session_id = $1::uuid",
                               session_id)
            return

        items = await self._items(conn, session_id)
        if any(item["state"] in ("answered", "grading") or item["s"] is None for item in items):
            # Провайдер бағалауы күтілуде: сессия аяқталмай тұрады, клиент /sessions/{id} сұрайды.
            await conn.execute("update examiner.sessions set last_activity_at = now() where session_id = $1::uuid",
                               session_id)
            return

        graded = [
            GradedItem(item["tier"], item["format"], item["block"], item["s"], is_final=bool(item["is_final"]))
            for item in items
        ]
        has_x3 = any(item.tier == "X3" for item in graded)
        # D97: a mixed test has no level boss item.
        if not has_x3 and x3_eligible(graded) and not _is_mixed(session):
            composition = _loads(session["composition"])
            applicable = await self._applicability(conn, session["subject_id"])
            formats = level_formats(session["level"], applicable)
            scope = ResolvedScope(
                type=composition["scope"]["type"], api_id=composition["scope"]["id"], db_id="",
                title=composition["scope"]["title"], book=session["book"], book_title="", grade=0,
                subject_id=session["subject_id"], topics=tuple(composition["topics"]),
            )
            picker = Picker(
                await self._candidates(conn, student_id, scope, session["level"], formats, ["X3"]),
                formats, self._rng,
            )
            for _ in range(LOCK_ROUNDS):
                candidate = picker.take_any("X3")
                if candidate is None:
                    break
                if candidate.reused or await self._lock(conn, [candidate.question_id]):
                    await self._add_items(conn, student_id, session_id, [("X3", None, candidate.question_id)],
                                          len(items) + 1)
                    await conn.execute(
                        "update examiner.sessions set last_activity_at = now() where session_id = $1::uuid",
                        session_id)
                    return
        await self._complete(conn, session, graded, x3_available=has_x3, student_id=student_id)

    async def _complete(self, conn: Any, session: asyncpg.Record, graded: Sequence[GradedItem], *,
                        x3_available: bool, student_id: str) -> None:
        # D97: a mixed test is practice on the subject; it writes no level result, so profiles and ratings stay
        # level-only. Its score is computed from the items when the result is read.
        score = None if _is_mixed(session) else level_score(
            session["level"], graded, x3_available=x3_available,
            prior_mastered=await prior_mastery(conn, student_id, session.get("subject_id"), session["level"],
                                               session["session_id"]),
        )
        session_id = session["session_id"]
        await conn.execute(
            "update examiner.sessions set status = 'completed', ended_at = now(), last_activity_at = now() "
            "where session_id = $1::uuid",
            session_id,
        )
        await self._release_leases(conn, session_id)
        # D107: әр бағаланған тапсырма — дәлелдер журналына (тьютор әлсіз тақырыпты осыдан ұсынады).
        await record_exam_session(conn, session_id)
        if score is None:
            return
        await conn.execute(
            """
            insert into examiner.session_results
              (session_id, p, part_d, part_a, mastered, is_final, x3_status, x3_rating_valid)
            values ($1::uuid, $2::numeric, $3::numeric, $4::numeric, $5, $6, $7, $8)
            """,
            session_id, score.p, score.part_d, score.part_a, score.mastered,
            score.is_final, score.x3_status, score.x3_rating_valid,
        )

    @staticmethod
    async def _score_abandoned(conn: Any, session_id: str) -> None:
        """D107: тасталған деңгейлік сессия, оқушы кемінде бір X1/X2 тапсырмасына жауап берсе, нәтижемен жабылады
        (жауапсыз тапсырма — 0). Бірде-бір жауап жоқ сессия (дайындық үзілді, бірден шықты) есептелмейді."""
        session = await conn.fetchrow(
            "select level::int as level, composition, student_id::text as student_id, subject_id::text as subject_id "
            "from examiner.sessions where session_id = $1::uuid", session_id
        )
        if session is None or _is_mixed(session):
            return
        rows = await conn.fetch(ABANDONED_ITEMS, session_id)
        if not any(row["answered"] for row in rows if row["tier"] != "X3"):
            return
        items = [
            GradedItem(row["tier"], row["format"], row["block"], row["s"],
                       is_final=not row["answered"] or row["grade_status"] == "final")
            for row in rows
        ]
        prior = await prior_mastery(conn, session.get("student_id"), session.get("subject_id"), session["level"],
                                    session_id)
        score = abandoned_level_score(session["level"], items, prior_mastered=prior)
        await conn.execute(
            """
            insert into examiner.session_results
              (session_id, p, part_d, part_a, mastered, is_final, x3_status, x3_rating_valid)
            values ($1::uuid, $2::numeric, $3::numeric, $4::numeric, $5, $6, $7, $8)
            on conflict (session_id) do nothing
            """,
            session_id, score.p, score.part_d, score.part_a, score.mastered,
            score.is_final, score.x3_status, score.x3_rating_valid,
        )
        await record_exam_session(conn, session_id)   # D107: жауап берілген тапсырмалар ғана (бағасы бар)

    async def abandon(self, student_id: str, session_id: str, request: AbandonRequest) -> ExamSession:
        request_id = str(request.client_request_id)
        endpoint = f"POST /sessions/{session_id}/abandon"
        request_hash = _hash(endpoint, {})
        async with self._pool.acquire() as conn, conn.transaction():
            replay = await self._replay(conn, student_id, request_id, request_hash)
            if replay is not None:
                return ExamSession.model_validate(replay)
            session = await self._session_row(conn, student_id, session_id, lock=True)
            if session["status"] in ("completed", "abandoned"):
                raise ExaminerError(410, "SESSION_CLOSED", "Сессия аяқталған.")
            await conn.execute(
                "update examiner.sessions set status = 'abandoned', ended_at = now(), blocked_until = null "
                "where session_id = $1::uuid",
                session_id,
            )
            await self._release_leases(conn, session_id)
            await self._score_abandoned(conn, session_id)
            result = await self._session(conn, student_id, session_id)
            await self._remember(conn, student_id, request_id, endpoint, request_hash, result.model_dump(mode="json"))
            return result

    # ============================================================== нәтиже мен профиль

    async def result(self, student_id: str, session_id: str, lang: str = "kk") -> SessionResult:
        async with self._pool.acquire() as conn:
            session = await self._session_row(conn, student_id, session_id)
            if session["status"] != "completed":
                raise ExaminerError(409, "SESSION_NOT_COMPLETED", "Сессия әлі аяқталған жоқ.")
            stored = await conn.fetchrow(
                "select p::float8 as p, part_d::float8 as part_d, part_a::float8 as part_a, "
                "mastered, is_final, x3_status, x3_rating_valid from examiner.session_results "
                "where session_id = $1::uuid",
                session_id,
            )
            items = await self._items(conn, session_id)
            profiles = await self._profiles(conn, student_id, subject_id=session["subject_id"])
            # D107: деңгейлік емтиханда қате жауаптың түсіндірмесі осы жерде (сессия кезінде емес) көрінеді.
            explanations = {row["item_id"]: row["text"] for row in await conn.fetch(EXPLANATIONS_READY, session_id)}
        graded = [
            GradedItem(item["tier"], item["format"], item["block"], item["s"], is_final=bool(item["is_final"]))
            for item in items
        ]
        has_x3 = any(item.tier == "X3" for item in graded)
        score = level_score(session["level"], graded, x3_available=has_x3)
        composition = _loads(session["composition"])
        is_mixed = composition.get("mode") == "mixed"
        if stored is None and is_mixed:
            # D97: no stored level result; the score of the items is the result (no mastery, no X3).
            stored = {"p": score.p, "part_d": None, "part_a": None, "mastered": score.mastered,
                      "is_final": score.is_final, "x3_status": "not_eligible", "x3_rating_valid": True}
        profile = profiles[0] if profiles else await self._empty_profile(session["book"], session["subject_id"])
        profile = (await self._localize_profiles([profile], lang))[0]
        item_summaries = [
            ResultItemSummary(
                item_id=item["item_id"],
                position=item["position"],
                format=item["format"],
                score=int(item["s"] or 0),
                grade_status=item["grade_status"],
                appealable=bool(
                    item["format"] in AI_FORMATS or (item["format"] in HYBRID_FORMATS and item["grade_source"] != "code")
                ),
                appealed=item["appealed_at"] is not None,
                explanation=explanations.get(item["item_id"]),
            )
            for item in items
        ]
        return SessionResult(
            session_id=session_id,
            level=session["level"],
            scope=Scope.model_validate(composition["scope"]),
            p=stored["p"],
            threshold=THRESHOLDS[session["level"]],
            mastered=stored["mastered"],
            is_final=stored["is_final"],
            p_low=None if is_mixed else score.p_low,
            p_high=None if is_mixed else score.p_high,
            part_d=stored["part_d"],
            part_a=stored["part_a"],
            x3_rating_valid=bool(stored["x3_rating_valid"]),
            breakdown=[BreakdownRow(format=row.format, block=row.block, tasks=row.tasks, score=row.score, max=row.max)
                       for row in score.breakdown],
            total=Total(score=score.score, max=score.max),
            x3=X3Result(status=stored["x3_status"], reason=None if is_mixed else score.x3_reason),
            items=item_summaries,
            subject_profile=profile,
            mode="mixed" if is_mixed else "level",
            mix=Mix.model_validate(composition["mix"]) if composition.get("mix") else None,
        )

    async def profile(self, student_id: str, lang: str = "kk") -> StudentProfile:
        async with self._pool.acquire() as conn:
            profiles = await self._profiles(conn, student_id)
        return StudentProfile(subjects=await self._localize_profiles(profiles, lang))

    async def _localize_profiles(self, profiles: list[SubjectProfile], lang: str) -> list[SubjectProfile]:
        """D103: subject names in the request language, read from Supabase (also fixes a title that came from the
        RAG copy of the subjects table)."""
        titles = await subject_titles(self._pool, [p.subject.id for p in profiles], lang)
        return [
            p.model_copy(update={"subject": p.subject.model_copy(update={"title": titles[p.subject.id]})})
            if p.subject.id in titles else p
            for p in profiles
        ]

    async def parent_child_profile(self, parent_id: str, student_id: str, lang: str = "kk") -> StudentProfile:
        """api §3.10, D27: тек расталған байланыс бойынша, тек профиль (жауап, диалог, рейтинг жоқ)."""
        async with self._pool.acquire() as conn:
            linked = await conn.fetchval("select to_regclass('public.parent_student_links') is not null")
            if linked:
                linked = await conn.fetchval(
                    "select exists (select 1 from public.parent_student_links "
                    "where parent_id = $1::uuid and student_id = $2::uuid)",
                    parent_id, student_id,
                )
            if not linked:
                raise not_found("Бала табылмады.")
            profiles = await self._profiles(conn, student_id)
        return StudentProfile(subjects=await self._localize_profiles(profiles, lang))

    async def _profiles(self, conn: Any, student_id: str, *, subject_id: str | None = None) -> list[SubjectProfile]:
        """One profile per subject (D93): the latest completed session of each level, whatever topic or textbook
        it was on. `book` in the DTO is the textbook of the most recent of those sessions; `grade` is the
        subject's lowest grade (kept for older clients, no screen shows it)."""
        rows = await conn.fetch(
            f"""
            with latest as (
              select distinct on (s.subject_id, s.level)
                     s.subject_id, s.book, s.level::int as level, r.p::float8 as p, r.mastered, r.is_final,
                     s.ended_at as taken_at
              from examiner.sessions s
              join examiner.session_results r on r.session_id = s.session_id
              where s.student_id = $1::uuid and s.status in {SCORED_STATUSES}
                and ($2::text is null or s.subject_id = $2::uuid)
              order by s.subject_id, s.level, s.ended_at desc
            )
            select l.subject_id::text as subject_id, l.level, l.p, l.mastered, l.is_final, l.taken_at,
                   first_value(l.book) over (partition by l.subject_id order by l.taken_at desc) as book,
                   s.name_kk, s.sort_order
            from latest l
            join corpus.subjects s on s.id = l.subject_id
            order by s.sort_order nulls last, s.name_kk, l.level
            """,
            student_id, subject_id,
        )
        # Оқулықтар RAG базасында: атауы кітап бойынша, `grade` — пәннің ең кіші сыныбы.
        books = await self._rag.fetch(
            "select book, title, subject_id::text as subject_id, grade::int as grade from corpus.textbooks "
            "where subject_id = any($1::uuid[])",
            sorted({row["subject_id"] for row in rows}),
        ) if rows else []
        titles = {row["book"]: row["title"] for row in books}
        grades: dict[str, int] = {}
        for row in books:
            grades[row["subject_id"]] = min(row["grade"], grades.get(row["subject_id"], row["grade"]))
        grouped: dict[str, SubjectProfile] = {}
        for row in rows:
            profile = grouped.get(row["subject_id"])
            if profile is None:
                profile = grouped[row["subject_id"]] = SubjectProfile(
                    subject=SubjectInfo(id=row["subject_id"], title=row["name_kk"],
                                        grade=grades.get(row["subject_id"], 0),
                                        book=row["book"], book_title=titles.get(row["book"], "")),
                    levels=[LevelResult(level=level, p=None, mastered=False, is_final=False, taken_at=None)
                            for level in (1, 2, 3, 4)],
                    f=None,
                    f_is_final=False,
                )
            profile.levels[row["level"] - 1] = LevelResult(
                level=row["level"], p=row["p"], mastered=row["mastered"], is_final=row["is_final"],
                taken_at=row["taken_at"])
        for profile in grouped.values():
            if all(level.p is not None for level in profile.levels):
                profile.f = round(sum(level.p or 0 for level in profile.levels) / 4, 2)
                profile.f_is_final = all(level.is_final for level in profile.levels)
        return list(grouped.values())

    async def _empty_profile(self, book: str, subject_id: str | None = None) -> SubjectProfile:
        row = await self._rag.fetchrow(
            """
            select t.subject_id::text as subject_id, t.title, t.grade, s.name_kk
            from corpus.textbooks t join corpus.subjects s on s.id = t.subject_id where t.book = $1
            """,
            book,
        )
        if row is None and subject_id is not None:
            # D97: a subject without textbooks (geography) has a mixed test only.
            name = await self._pool.fetchval("select name_kk from corpus.subjects where id = $1::uuid", subject_id)
            row = {"subject_id": subject_id, "title": "", "grade": 0, "name_kk": name or ""}
        return SubjectProfile(
            subject=SubjectInfo(id=row["subject_id"], title=row["name_kk"], grade=row["grade"], book=book,
                                book_title=row["title"]),
            levels=[LevelResult(level=level, p=None, mastered=False, is_final=False, taken_at=None)
                    for level in (1, 2, 3, 4)],
            f=None,
            f_is_final=False,
        )

    # ============================================================== мұғалім кезегі (api §3.9)

    async def teacher_review_queue(
        self, teacher_id: str, *, class_id: str | None = None, limit: int = 50, offset: int = 0
    ) -> ReviewQueueResponse:
        async with self._pool.acquire() as conn:
            return await fetch_review_queue(conn, teacher_id, class_id=class_id, limit=limit, offset=offset)

    async def teacher_class_profiles(self, teacher_id: str, class_id: str) -> ClassProfilesResponse:
        async with self._pool.acquire() as conn:
            return await class_profiles(conn, teacher_id, class_id, rag=self._rag)

    async def teacher_class_rating(self, teacher_id: str, class_id: str, book: str | None) -> ClassRatingResponse:
        async with self._pool.acquire() as conn:
            return await class_rating(conn, teacher_id, class_id, book, rag=self._rag)

    # D107 (аудит 3.4): дәлелдер журналы мен емтихан жауаптарынан мұғалім аналитикасы.
    async def teacher_topic_heatmap(self, teacher_id: str, class_id: str) -> TopicHeatmapResponse:
        async with self._pool.acquire() as conn:
            return await class_topic_heatmap(conn, teacher_id, class_id, rag=self._rag)

    async def teacher_misconceptions(self, teacher_id: str, class_id: str) -> MisconceptionResponse:
        async with self._pool.acquire() as conn:
            return await class_misconceptions(conn, teacher_id, class_id, rag=self._rag)

    async def teacher_distractors(self, teacher_id: str, class_id: str) -> DistractorResponse:
        async with self._pool.acquire() as conn:
            return await class_top_distractors(conn, teacher_id, class_id, rag=self._rag)

    async def teacher_grade_detail(self, teacher_id: str, grade_id: str) -> TeacherGradeDetail:
        async with self._pool.acquire() as conn:
            return await fetch_grade_detail(conn, teacher_id, grade_id)

    async def teacher_confirm_grade(
        self, teacher_id: str, grade_id: str, request: ConfirmGradeRequest
    ) -> TeacherGradeActionResponse:
        async with self._pool.acquire() as conn, conn.transaction():
            return await confirm_grade(conn, teacher_id, grade_id, request)

    async def teacher_override_grade(
        self, teacher_id: str, grade_id: str, request: OverrideGradeRequest
    ) -> TeacherGradeActionResponse:
        async with self._pool.acquire() as conn, conn.transaction():
            return await override_grade(conn, teacher_id, grade_id, request)

    async def teacher_false_positive(
        self, teacher_id: str, alert_or_event_id: str, request: FalsePositiveRequest
    ) -> FalsePositiveResponse:
        async with self._pool.acquire() as conn, conn.transaction():
            return await mark_false_positive(conn, teacher_id, alert_or_event_id, request)
