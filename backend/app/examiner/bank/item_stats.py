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
"""

from __future__ import annotations

import argparse
import asyncio
import math
import sys
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

MIN_N = 30
R_MIN = 0.15
P_LOW = 0.15
P_HIGH = 0.95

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


def flag_reason(n: int, p: float, r: float | None, *, min_n: int = MIN_N) -> str | None:
    if n < min_n:
        return None
    reasons = []
    if p < P_LOW:
        reasons.append(f"p < {P_LOW}: тым қиын не кілті қате")
    if p > P_HIGH:
        reasons.append(f"p > {P_HIGH}: тым жеңіл, жауабы ашылып тұр")
    if r is None or r < R_MIN:
        reasons.append(f"r < {R_MIN}: күшті мен әлсізді ажыратпайды")
    return "; ".join(reasons) or None


def item_statistics(rows: Iterable[tuple[str, str, int]], *, min_n: int = MIN_N) -> list[ItemStat]:
    """`rows` — (session_id, question_id, s 0..4). Әр сұраққа: n, p, r (қалған тапсырмалар балына қарсы)."""
    by_session: dict[str, dict[str, float]] = defaultdict(dict)
    for session_id, question_id, s in rows:
        by_session[session_id][question_id] = max(0, min(4, int(s))) / 4
    pairs: dict[str, tuple[list[float], list[float]]] = defaultdict(lambda: ([], []))
    for items in by_session.values():
        if len(items) < 2:
            continue   # қалған тапсырмасыз сессия корреляцияға жарамайды
        total = sum(items.values())
        for question_id, score in items.items():
            pairs[question_id][0].append(score)
            pairs[question_id][1].append((total - score) / (len(items) - 1))
    out = []
    for question_id, (xs, ys) in sorted(pairs.items()):
        n = len(xs)
        p = sum(xs) / n
        r = point_biserial(xs, ys)
        reason = flag_reason(n, p, r, min_n=min_n)
        out.append(ItemStat(question_id, n, round(p, 4), None if r is None else round(r, 4), reason is not None,
                            reason))
    return out


async def run(pool: Any, *, write: bool = False, review: bool = False, min_n: int = MIN_N) -> list[ItemStat]:
    async with pool.acquire() as conn:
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
        print(f"  {stat.question_id[:8]} n={stat.n} p={stat.p} r={stat.r} — {stat.reason}")
    print("written" if args.write else "dry-run: nothing written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
