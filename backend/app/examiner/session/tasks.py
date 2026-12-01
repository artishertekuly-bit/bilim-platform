"""D104: ойынға аралас деңгейлі тапсырмалар жинағы — емтихан банкінен, жетпесе генерация.

Деңгейді ешкім таңдамайды: жинақ салмақпен араласады (әдепкі: 1/2/4-деңгей — 50/35/15 %, X1/X2/X3 — 40/45/15 %).
Тек код тексеретін форматтар кіреді (1-деңгей: тест, сәйкестендіру; 2-деңгей: реттілік, қате қадам, дұрыс/бұрыс
шешімі, формула мен слайдер — пәнге келсе; 4-деңгей: басымдық реті): тірі ойынның таймері ЖИ бағалауын күтпейді,
сондықтан 3-деңгей мен ашық жауаптар кірмейді.

Реті: банк бірінші ($0; тест — гибридті іздеумен, қалғаны — тақырыптың §-імен); жетпегенін емтихан генераторы
(Fast Lane) құрады, бірақ бір жинаққа `cap`-тан көп емес; бос қалған орын банктің басқа санаты не форматымен,
соңында кез келген тапсырмамен толады. Генерацияланған тапсырма емтихан банкінде қалады (D93: банкті қолданушы
толтырады).
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from ..bank.formats import FORMAT_LEVEL
from .composition import LAMBDA
from .errors import ExaminerError

logger = logging.getLogger("bilim.examiner.tasks")

TIERS: tuple[str, ...] = ("X1", "X2", "X3")
# Ойынға жарайтын (код тексеретін) форматтар, деңгейі бойынша.
GAME_FORMATS: tuple[str, ...] = ("mcq", "matching", "sequence", "error_step", "true_false_fix", "formula_builder",
                                 "slider", "priority")
DEFAULT_LEVEL_WEIGHTS: dict[int, float] = {1: 0.50, 2: 0.35, 4: 0.15}
DEFAULT_TIER_WEIGHTS: dict[str, float] = {"X1": 0.40, "X2": 0.45, "X3": 0.15}
DEFAULT_CAP = 12              # бір жинаққа генерацияның ең көбі (бюджет: $1.5/күн, D104)
GENERATION_MARGIN = 1.3       # Т6/Т7-ден өтпейтіндердің орнына (емтихандағы CODE_POOL_MARGIN)
RANKED_TOPICS = 3             # жазылған тақырыпқа ең жақын § саны (банк сүзгісі)
MCQ_POOL_FACTOR = 3           # тест іздеуінен санат бойынша таңдау үшін артық үміткер

BANK_TASKS = """/* examiner:game_tasks */
select q.question_id::text as question_id, q.level::int as level, q.format::text as format,
       s.x_tier::text as tier, q.topic_id
from examiner.questions q
join examiner.question_state s on s.question_id = q.question_id
left join examiner.student_item_exposure e on e.question_id = q.question_id and e.student_id = $1::uuid
where q.subject_id = $2::uuid and s.status = 'active' and q.format::text = any($3::text[])
  and s.x_tier::text = any($4::text[])
  and ($5::text[] is null or q.topic_id = any($5::text[]))
  and (e.question_id is null
       or e.last_seen_at < now() - make_interval(days => ceil(e.n * 1.204 / (
            case q.level when 1 then $6::float8 when 2 then $7::float8 else $8::float8 end))::int))
"""

FRESH_TASKS = """/* examiner:game_fresh_tasks */
select q.question_id::text as question_id, q.level::int as level, q.format::text as format,
       s.x_tier::text as tier, q.topic_id
from examiner.questions q
join examiner.question_state s on s.question_id = q.question_id
where q.topic_id = $1 and q.level = $2::smallint and q.format::text = any($3::text[]) and s.status = 'active'
  and q.created_at >= $4
"""


@dataclass(frozen=True)
class TaskRef:
    question_id: str
    level: int
    format: str
    tier: str
    topic_id: str | None = None


@dataclass(frozen=True)
class TaskAssembly:
    items: tuple[TaskRef, ...]
    from_bank: int
    generated: int
    broad: bool
    deficit: int = 0             # генерацияға жоспарланғаны (bank_only — алдын ала қарау)

    @property
    def question_ids(self) -> tuple[str, ...]:
        return tuple(item.question_id for item in self.items)


# ------------------------------------------------------------------ таза функциялар


def apportion(total: int, weights: Mapping[Any, float]) -> dict[Any, int]:
    """Ең үлкен қалдық әдісі: бүтін үлестердің қосындысы дәл `total`. Тең қалдықта — салмағы үлкені, сосын реті."""
    keys = [k for k, w in weights.items() if w > 0]
    if total <= 0 or not keys:
        return {k: 0 for k in keys}
    whole = sum(weights[k] for k in keys)
    exact = {k: total * weights[k] / whole for k in keys}
    shares = {k: math.floor(exact[k]) for k in keys}
    order = sorted(keys, key=lambda k: (-(exact[k] - shares[k]), -weights[k], keys.index(k)))
    for k in order[: total - sum(shares.values())]:
        shares[k] += 1
    return shares


def game_formats(formats: Iterable[str], applicable: Mapping[str, bool]) -> list[str]:
    """Ойын сұраған форматтардың ішінен код тексеретіні және пәнге келетіні (формула, слайдер — тек физикада т.б.)."""
    return [f for f in dict.fromkeys(formats) if f in GAME_FORMATS and applicable.get(f, True)]


def plan_mix(count: int, formats: Sequence[str], rng: random.Random, *,
             level_weights: Mapping[int, float] = DEFAULT_LEVEL_WEIGHTS,
             tier_weights: Mapping[str, float] = DEFAULT_TIER_WEIGHTS) -> dict[tuple[int, str, str], int]:
    """(деңгей, формат, санат) → сан. Деңгей мен санат бірге үлестіріледі (X3 кіші ұяшықта жоғалмауы үшін), бір
    ұяшықтың ішінде форматтар кезекпен (реті кездейсоқ) алады. Форматы жоқ деңгейдің салмағы қалғандарына кетеді."""
    by_level: dict[int, list[str]] = defaultdict(list)
    for fmt in formats:
        if fmt in FORMAT_LEVEL:
            by_level[FORMAT_LEVEL[fmt]].append(fmt)
    weights = {(lvl, tier): level_weights.get(lvl, 0.0) * tier_weights.get(tier, 0.0)
               for lvl in sorted(by_level) for tier in TIERS}
    if not any(w > 0 for w in weights.values()):
        weights = {(lvl, tier): 1.0 for lvl in sorted(by_level) for tier in TIERS}
    plan: dict[tuple[int, str, str], int] = defaultdict(int)
    for (lvl, tier), n in apportion(count, weights).items():
        names = list(by_level[lvl])
        rng.shuffle(names)
        for index in range(n):
            plan[(lvl, names[index % len(names)], tier)] += 1
    return dict(plan)


def take(plan: Mapping[tuple[int, str, str], int], pools: dict[tuple[str, str], list[TaskRef]],
         chosen: list[TaskRef]) -> dict[tuple[int, str, str], int]:
    """Жоспар бойынша қордан алу (`pools` азаяды, `chosen` толады). Қайтарады: әр ұяшықтың тапшылығы."""
    short: dict[tuple[int, str, str], int] = {}
    for (lvl, fmt, tier), n in plan.items():
        pool = pools.get((fmt, tier)) or []
        got, pools[(fmt, tier)] = pool[:n], pool[n:]
        chosen.extend(got)
        if len(got) < n:
            short[(lvl, fmt, tier)] = n - len(got)
    return short


def fill_gaps(short: Mapping[tuple[int, str, str], int], pools: dict[tuple[str, str], list[TaskRef]],
              chosen: list[TaskRef]) -> int:
    """Тапшылықтың орнына: сол формат басқа санатта → сол деңгейдің басқа форматы → кез келген тапсырма.
    Қайтарады: толмай қалған орын саны."""
    left = 0
    for (lvl, fmt, tier), n in short.items():
        order = ([(fmt, t) for t in TIERS if t != tier]
                 + [key for key in pools if key[0] != fmt and FORMAT_LEVEL.get(key[0]) == lvl]
                 + [key for key in pools if FORMAT_LEVEL.get(key[0]) != lvl])
        for key in order:
            if n <= 0:
                break
            pool = pools.get(key) or []
            got, pools[key] = pool[:n], pool[n:]
            chosen.extend(got)
            n -= len(got)
        left += n
    return left


def cap_deficit(short: Mapping[tuple[int, str, str], int], cap: int) -> dict[tuple[int, str, str], int]:
    """Генерацияға: тапшылық `cap`-қа дейін, ұяшықтарға тапшылығына қарай (ең үлкен қалдықпен)."""
    total = sum(short.values())
    if total <= cap:
        return {k: v for k, v in short.items() if v > 0}
    return {k: v for k, v in apportion(cap, {k: float(v) for k, v in short.items()}).items() if v > 0}


# ------------------------------------------------------------------ I/O


@dataclass
class TaskAssembler:
    """ExaminerService-тің ішкі бөліктерімен (пул, RAG, генератор, тест іздеуі) жұмыс істейді."""

    service: Any
    rng: random.Random
    generated_ids: list[str] = field(default_factory=list)

    async def assemble(self, student_id: str, subject_id: str, query_text: str | None, count: int, *,
                       formats: Sequence[str] = GAME_FORMATS, lang: str = "kk", generate: bool = True,
                       cap: int = DEFAULT_CAP, bank_only: bool = False,
                       level_weights: Mapping[int, float] = DEFAULT_LEVEL_WEIGHTS,
                       tier_weights: Mapping[str, float] = DEFAULT_TIER_WEIGHTS) -> TaskAssembly:
        svc = self.service
        async with svc._pool.acquire() as conn:
            applicable = await svc._applicability(conn, subject_id)
        allowed = game_formats(formats, applicable)
        if not allowed:
            raise ExaminerError(422, "NO_GAME_FORMATS", "Бұл ойынға келетін тапсырма форматы жоқ.")
        plan = plan_mix(count, allowed, self.rng, level_weights=level_weights, tier_weights=tier_weights)
        query = await self._query(subject_id, query_text, lang)
        topics = None if query.broad else await self._topics(subject_id, query.text)
        pools = await self._pools(student_id, subject_id, query_text, plan, allowed, topics, lang)
        chosen: list[TaskRef] = []
        short = take(plan, pools, chosen)
        planned = cap_deficit(short, cap) if generate else {}
        if bank_only:    # алдын ала қарау: LLM жоқ, тек қанша генерацияланатыны
            fill_gaps(short, pools, chosen)
            return TaskAssembly(tuple(chosen), len(chosen), 0, query.broad, deficit=sum(planned.values()))
        generated = 0
        if planned:
            fresh = await self._generate(subject_id, query, topics, planned, lang)
            fresh_pools: dict[tuple[str, str], list[TaskRef]] = defaultdict(list)
            for ref in fresh:
                fresh_pools[(ref.format, ref.tier)].append(ref)
            before = len(chosen)
            short = take(short, fresh_pools, chosen)
            generated = len(chosen) - before
            for key, refs in fresh_pools.items():     # артық құрылғаны да жарайды (басқа ұяшықтың орнына)
                pools.setdefault(key, [])
                pools[key] = refs + pools[key]
        fill_gaps(short, pools, chosen)
        self.rng.shuffle(chosen)
        return TaskAssembly(tuple(chosen), len(chosen) - generated, generated, query.broad)

    async def _query(self, subject_id: str, query_text: str | None, lang: str) -> Any:
        from . import retrieval

        svc = self.service
        if lang == "kk":
            title = await svc._pool.fetchval("select name_kk from corpus.subjects where id = $1::uuid", subject_id)
        else:
            title = await svc._pool.fetchval(
                "select concat_ws(' ', name_kk, name_ru) from corpus.subjects where id = $1::uuid", subject_id)
        if title is None:
            raise ExaminerError(404, "NOT_FOUND", "Пән табылмады.")
        return retrieval.parse_query(query_text, title)

    async def _topics(self, subject_id: str, text: str) -> list[str]:
        """Жазылған тақырыпқа ең жақын § (тест емес форматтар §-ке байланған). Табылмаса — бос: тек тест."""
        try:
            ranked = await self.service._rank_topics(subject_id, text, limit=RANKED_TOPICS)
        except ExaminerError:
            return []
        return [r.paragraph.topic_id for r in ranked]

    async def _pools(self, student_id: str, subject_id: str, query_text: str | None,
                     plan: Mapping[tuple[int, str, str], int], allowed: Sequence[str], topics: list[str] | None,
                     lang: str) -> dict[tuple[str, str], list[TaskRef]]:
        svc = self.service
        pools: dict[tuple[str, str], list[TaskRef]] = defaultdict(list)
        if "mcq" in allowed:
            # Санат бойынша бөлек іздеу (метадерек, $0): банкте X1 басым, бір іздеу X2/X3-ті көрсетпей қалады.
            # X1 қоры жинақтың бәріне жетерліктей алынады — басқа ұяшық толмаса, орнын сол басады.
            need = {tier: sum(n for (_, fmt, t), n in plan.items() if fmt == "mcq" and t == tier) for tier in TIERS}
            for tier in TIERS:
                want = need[tier] * MCQ_POOL_FACTOR
                if tier == "X1":
                    want = max(want, sum(plan.values()))
                if want <= 0:
                    continue
                found = await svc.assemble_mcqs(student_id, subject_id, query_text, min(50, want), bank_only=True,
                                                tiers=(tier,), lang=lang)
                pools[("mcq", tier)].extend(TaskRef(qid, 1, "mcq", tier) for qid in found.question_ids)
        others = [f for f in allowed if f != "mcq"]
        if others and topics != []:
            async with svc._pool.acquire() as conn:
                rows = await conn.fetch(BANK_TASKS, student_id, subject_id, others, list(TIERS), topics,
                                        LAMBDA[1], LAMBDA[2], LAMBDA.get(4, LAMBDA[3]))
            refs = [TaskRef(r["question_id"], r["level"], r["format"], r["tier"], r["topic_id"]) for r in rows]
            self.rng.shuffle(refs)
            for ref in refs:
                pools[(ref.format, ref.tier)].append(ref)
        return pools

    async def _generation_topic(self, subject_id: str, topics: list[str] | None) -> str | None:
        if topics:
            return topics[0]
        if topics is None:   # бүкіл пән: кездейсоқ § (емтихандағы тест тапшылығы сияқты)
            rows = await self.service._rag.fetch(
                "select topic_id from corpus.paragraphs where subject_id = $1::uuid", subject_id)
            return self.rng.choice([r["topic_id"] for r in rows]) if rows else None
        return None

    async def _generate(self, subject_id: str, query: Any, topics: list[str] | None,
                        planned: Mapping[tuple[int, str, str], int], lang: str) -> list[TaskRef]:
        """Әр деңгейге бір Fast Lane шақыруы (қатар): тек тапшылық, маржасымен. Банкке түскен жаңа тапсырмалар."""
        topic_id = await self._generation_topic(subject_id, topics)
        if topic_id is None:
            return []
        by_level: dict[int, dict[tuple[str, str], int]] = defaultdict(dict)
        for (lvl, fmt, tier), n in planned.items():
            by_level[lvl][(fmt, tier)] = by_level[lvl].get((fmt, tier), 0) + n
        results = await asyncio.gather(*(self._generate_level(subject_id, topic_id, lvl, need, lang)
                                         for lvl, need in by_level.items()), return_exceptions=True)
        fresh: list[TaskRef] = []
        for result in results:
            if isinstance(result, BaseException):
                logger.warning("game task generation failed: %s", type(result).__name__)
                continue
            fresh.extend(result)
        self.generated_ids.extend(ref.question_id for ref in fresh)
        return fresh

    async def _generate_level(self, subject_id: str, topic_id: str, level: int,
                              need: Mapping[tuple[str, str], int], lang: str) -> list[TaskRef]:
        from ..bank.pipeline import BankPipeline
        from ..bank.repository import PgBankRepository
        from .service import ON_DEMAND_CONCURRENCY

        svc = self.service
        repo = PgBankRepository(svc._pool, rag_pool=svc._rag)
        stock = await repo.stock(subject_id, level)
        asked = {key: math.ceil(n * GENERATION_MARGIN - 1e-9) for key, n in need.items()}
        targets = {(fmt, tier): stock.get((topic_id, fmt, tier), 0) + n for (fmt, tier), n in asked.items()}
        formats = list(dict.fromkeys(fmt for fmt, _ in asked))
        since = await svc._pool.fetchval("select now()")
        report = await BankPipeline(svc._gateway(), repo).generate_now(
            [topic_id.split("#", 1)[0]], level, topics=[topic_id], formats=formats, targets=targets,
            max_requests=sum(asked.values()), rounds=1, warmup=False, concurrency=ON_DEMAND_CONCURRENCY,
            lang=lang,   # D104: бөлмені ашқан адамның тілінде
        )
        logger.info("game task generation finished", extra={
            "level": level, "requested": sum(asked.values()), "accepted": report.accepted,
            "cost_usd": round(report.cost_usd, 4), "lang": lang})
        rows = await svc._pool.fetch(FRESH_TASKS, topic_id, level, formats, since)
        return [TaskRef(r["question_id"], r["level"], r["format"], r["tier"], r["topic_id"]) for r in rows]
