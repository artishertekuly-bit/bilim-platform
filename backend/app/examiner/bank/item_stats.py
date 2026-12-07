"""Т10: сұрақ статистикасы — қиындық `p` пен ажырату `r` (D107, аудиттің 2.4-бөлімі). LLM жоқ, $0.

Спецификацияда «орындалды» деп тұрған, бірақ коды жоқ еді: банкте ақаулы сұрақ (бәрі дұрыс табатын, не күштілер
мен әлсіздерді ажыратпайтын) ешқашан анықталмайтын.

- `p` — сұрақтың орташа `s / 4` балы (аяқталған не тасталған сессиялардағы күшіндегі баға);
- `r` — нүктелі-бисериалды корреляция: сұрақ балы мен сол сессиядағы қалған X1/X2 тапсырмалар балының корреляциясы;
- кемінде `MIN_N` жауабы бар сұрақ `r < R_MIN`, `p < P_LOW` не `p > P_HIGH` болса белгіленеді (`flagged`).

Іске қосу (backend/ ішінде, EXAMINER_DATABASE_URL):
    python -m app.examiner.bank.item_stats             # dry-run: тек есеп, базаға ештеңе жазылмайды
    python -m app.examiner.bank.item_stats --write     # examiner.item_stats-қа жазады
    python -m app.examiner.bank.item_stats --write --review   # белгіленгенін question_state.status = 'review'

2026-12-08: бэкенд мұны өзі аптасына бір рет іске қосады (жексенбі 02:00–06:00, UTC+5; `--write --review`),
төмендегі `scheduler_loop` (main.lifespan). Өшіру: T10_SCHEDULER=0.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
import sys
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

MIN_N = 30
R_MIN = 0.15
P_LOW = 0.15
P_HIGH = 0.95
# `r` тек қалған ≥ 4 тапсырмасы бар сессиялардан: 3 тапсырмалы 4-деңгейде қалған 2 тапсырманың орташасы тым шулы
# өлшем, жақсы сұрақтың `r`-і төмен шығып, жалған белгі қояды. `p` бұрынғыдай барлық жауаптан.
R_MIN_REST = 4

RESPONSES_SQL = """
select i.session_id::text as session_id, i.question_id::text as question_id, g.s::int as s
from examiner.session_items i
join examiner.sessions ss on ss.session_id = i.session_id
join examiner.effective_grades g on g.item_id = i.item_id
where ss.status in ('completed', 'abandoned') and i.tier <> 'X3' and g.s is not null
"""

UPSERT_SQL = """
insert into examiner.item_stats (question_id, n, p, r, flagged, reason, computed_at)
select x.question_id::uuid, x.n, x.p, x.r, x.flagged, x.reason, now()
from unnest($1::text[], $2::int[], $3::float8[], $4::float8[], $5::bool[], $6::text[])
  as x(question_id, n, p, r, flagged, reason)
on conflict (question_id) do update
  set n = excluded.n, p = excluded.p, r = excluded.r, flagged = excluded.flagged, reason = excluded.reason,
      computed_at = excluded.computed_at
"""

REVIEW_SQL = """
update examiner.question_state set status = 'review', updated_at = now()
where question_id = any($1::text[]::uuid[]) and status = 'active'
"""


@dataclass(frozen=True)
class ItemStat:
    question_id: str
    n: int
    p: float
    r: float | None
    flagged: bool
    reason: str | None
    n_r: int = 0          # `r` есептелген жауап саны (қалған ≥ R_MIN_REST тапсырмасы бар сессиялардан)


def point_biserial(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Пирсон корреляциясы (бір айнымалы 0..1 болғанда — нүктелі-бисериал). Дисперсия жоқ болса — None."""
    n = len(xs)
    if n < 2 or n != len(ys):
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / math.sqrt(sxx * syy)


def flag_reason(n: int, p: float, r: float | None, *, n_r: int | None = None, min_n: int = MIN_N) -> str | None:
    """`n` — `p`-ның жауап саны, `n_r` — `r`-дікі (берілмесе — `n`). `r is None` («есептелмеді») ажыратпау емес:
    белгі тек есептелген `r < R_MIN` үшін, онда да кемінде `min_n` жұптан."""
    reasons = []
    if n >= min_n:
        if p < P_LOW:
            reasons.append(f"p < {P_LOW}: тым қиын не кілті қате")
        if p > P_HIGH:
            reasons.append(f"p > {P_HIGH}: тым жеңіл, жауабы ашылып тұр")
    if r is not None and (n if n_r is None else n_r) >= min_n and r < R_MIN:
        reasons.append(f"r < {R_MIN}: күшті мен әлсізді ажыратпайды")
    return "; ".join(reasons) or None


def item_statistics(rows: Iterable[tuple[str, str, int]], *, min_n: int = MIN_N,
                    min_rest: int = R_MIN_REST) -> list[ItemStat]:
    """`rows` — (session_id, question_id, s 0..4). Әр сұраққа: n, p (барлық жауаптан), r (қалған тапсырмалар балына
    қарсы, тек қалған ≥ `min_rest` тапсырмасы бар сессиялардан)."""
    by_session: dict[str, dict[str, float]] = defaultdict(dict)
    for session_id, question_id, s in rows:
        by_session[session_id][question_id] = max(0, min(4, int(s))) / 4
    scores: dict[str, list[float]] = defaultdict(list)
    pairs: dict[str, tuple[list[float], list[float]]] = defaultdict(lambda: ([], []))
    for items in by_session.values():
        rest = len(items) - 1
        total = sum(items.values())
        for question_id, score in items.items():
            scores[question_id].append(score)
            if rest >= min_rest:
                pairs[question_id][0].append(score)
                pairs[question_id][1].append((total - score) / rest)
    out = []
    for question_id, xs in sorted(scores.items()):
        n = len(xs)
        p = sum(xs) / n
        rx, ry = pairs.get(question_id, ([], []))
        r = point_biserial(rx, ry)
        reason = flag_reason(n, p, r, n_r=len(rx), min_n=min_n)
        out.append(ItemStat(question_id, n, round(p, 4), None if r is None else round(r, 4), reason is not None,
                            reason, n_r=len(rx)))
    return out


async def _run_on(conn: Any, *, write: bool, review: bool, min_n: int) -> list[ItemStat]:
    rows = [(r["session_id"], r["question_id"], r["s"]) for r in await conn.fetch(RESPONSES_SQL)]
    stats = item_statistics(rows, min_n=min_n)
    if write and stats:
        await conn.execute(UPSERT_SQL, [s.question_id for s in stats], [s.n for s in stats],
                           [s.p for s in stats], [s.r for s in stats], [s.flagged for s in stats],
                           [s.reason for s in stats])
    if write and review:
        flagged = [s.question_id for s in stats if s.flagged]
        if flagged:
            await conn.execute(REVIEW_SQL, flagged)
    return stats


async def run(pool: Any, *, write: bool = False, review: bool = False, min_n: int = MIN_N) -> list[ItemStat]:
    async with pool.acquire() as conn:
        return await _run_on(conn, write=write, review=review, min_n=min_n)


# ------------------------------------------------------------------ weekly schedule (2026-12-08, $0)
# The backend runs Т10 itself once a week: Sunday 02:00–06:00 Kazakhstan time (UTC+5, off-peak), write + review.
# Idempotent across restarts and replicas: the run happens inside one transaction that first takes a Postgres
# transaction-level advisory lock (works through the transaction-mode pooler) and then checks the last run
# (`max(item_stats.computed_at)`). A run less than 6 days old means "already done this week".
# A missed window (server down all Sunday night) is caught up as soon as the last run is ≥ 8 days old.
# Off switch: T10_SCHEDULER=0 (the CLI above keeps working).
SCHEDULER_ENV = "T10_SCHEDULER"
KZ_TZ = timezone(timedelta(hours=5))   # Kazakhstan has one zone, UTC+5, since 2024-03-01
RUN_WEEKDAY = 6                         # Sunday (Monday = 0)
RUN_HOURS = range(2, 6)                 # 02:00–05:59 local
MIN_INTERVAL = timedelta(days=6)
CATCH_UP_AFTER = timedelta(days=8)
CHECK_INTERVAL_S = 1800.0
LOCK_KEY = 0x54_31_30_00                # "T10\0": arbitrary, unique to this job
LAST_RUN_SQL = "select max(computed_at) from examiner.item_stats"

logger = logging.getLogger("bilim.examiner.item_stats")


def scheduler_enabled() -> bool:
    return os.getenv(SCHEDULER_ENV, "1").strip() != "0"


def is_due(now: datetime, last_run: datetime | None) -> bool:
    """`now` and `last_run` are aware datetimes. Due in the Sunday window once per ≥ 6 days, or as a catch-up."""
    if last_run is not None and now - last_run >= CATCH_UP_AFTER:
        return True
    local = now.astimezone(KZ_TZ)
    in_window = local.weekday() == RUN_WEEKDAY and local.hour in RUN_HOURS
    return in_window and (last_run is None or now - last_run >= MIN_INTERVAL)


async def run_scheduled(pool: Any, *, now: datetime | None = None, min_n: int = MIN_N) -> list[ItemStat] | None:
    """One scheduled attempt. None — not due, or another replica holds the lock."""
    now = now or datetime.now(UTC)
    async with pool.acquire() as conn:
        async with conn.transaction():
            if not await conn.fetchval("select pg_try_advisory_xact_lock($1::bigint)", LOCK_KEY):
                return None
            if not is_due(now, await conn.fetchval(LAST_RUN_SQL)):
                return None
            stats = await _run_on(conn, write=True, review=True, min_n=min_n)
    flagged = sum(s.flagged for s in stats)
    logger.info("T10 weekly run: items=%d flagged=%d (review)", len(stats), flagged)
    return stats


async def scheduler_loop(get_pool: Callable[[], Awaitable[Any]], *, interval: float = CHECK_INTERVAL_S) -> None:
    """Background task (main.lifespan): checks every `interval` seconds whether the weekly run is due."""
    while True:
        try:
            await run_scheduled(await get_pool())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the database may be down for a while; the loop keeps going
            logger.warning("T10 scheduler error: %s", type(exc).__name__)
        await asyncio.sleep(interval)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Т10: examiner item statistics (p, point-biserial r)")
    parser.add_argument("--write", action="store_true", help="persist to examiner.item_stats")
    parser.add_argument("--review", action="store_true", help="with --write: flagged items → question_state review")
    parser.add_argument("--min-n", type=int, default=MIN_N)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    async def go() -> list[ItemStat]:
        from .repository import create_pool

        pool = await create_pool()
        try:
            return await run(pool, write=args.write, review=args.review, min_n=args.min_n)
        finally:
            await pool.close()

    stats = asyncio.run(go())
    eligible = [s for s in stats if s.n >= args.min_n]
    print(f"items: {len(stats)}; with n ≥ {args.min_n}: {len(eligible)}; flagged: {sum(s.flagged for s in stats)}")
    for stat in [s for s in stats if s.flagged][:30]:
        print(f"  {stat.question_id[:8]} n={stat.n} p={stat.p} r={stat.r} (n_r={stat.n_r}) — {stat.reason}")
    print("written" if args.write else "dry-run: nothing written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
