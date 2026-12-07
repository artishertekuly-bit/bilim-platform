"""Т8: кэштен берілген ЖИ бағаларын фонда қайта бағалау (D107, аудиттің 2.4-бөлімі).

Спецификация (bagalau Т8): «кэштен берілген бағалардың 2–5%-ы фонда қайта бағаланады; бір сұрақ бойынша сәйкессіздік
шектен асса, оның кластерлері `suspended` болады; бұрын қойылған бағалар өзгермейді (Т4)». Коды жоқ еді: hash не
вектор кэші бір рет қате баға алса, ол сол жауапты жазған барлық оқушыға қайталана беретін.

Бұл модуль ақылы шақыру жасайды (екінші бағалаушы модель), сондықтан:
- әдепкіде dry-run — тек іріктеуді көрсетеді, LLM шақырмайды, базаға жазбайды;
- `T8_MAX_DAILY_REGRADES` (әдепкі 50) — тәуліктік қатаң шек (`examiner.regrade_log` бойынша есептеледі);
- автоматты жоспарлаушыға қосылмаған: cron/Dokploy тапсырмасы ретінде `--run` арқылы іске қосылады.

    python -m app.examiner.session.regrade            # dry-run
    python -m app.examiner.session.regrade --run      # ақылы: ≤ T8_MAX_DAILY_REGRADES шақыру
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ...llm_gateway import LLMGateway, LLMRequestError, LLMUnavailableError, Task
from ..bank.formats import HYBRID_FORMATS
from .ai_grader import SECOND_GRADING_PROMPT_REF, GradeDecision, _grading_messages

logger = logging.getLogger("bilim.examiner.regrade")

DAILY_CAP_ENV = "T8_MAX_DAILY_REGRADES"
DEFAULT_DAILY_CAP = 50
DEFAULT_RATE = 0.03           # 2–5% аралығының ортасы
LOOKBACK_DAYS = 7
DRIFT_SUSPEND = 2             # бір сұрақта 30 күнде осынша сәйкессіздік — кластерлер suspended
DRIFT_WINDOW_DAYS = 30

CANDIDATES_SQL = f"""
select al.answer_id::text as answer_id, al.question_id::text as question_id, al.answer_text, al.grade_source,
       al.a::int as a, al.s::int as s, q.format::text as format, q.question_content, q.ecd_evidence, q.rubric_0_4,
       q.reference_context
from examiner.answer_log al
join examiner.questions q on q.question_id = al.question_id
where al.grade_source in ('hash', 'vector') and al.answer_text is not null and al.s is not null
  and al.graded_at > now() - interval '{LOOKBACK_DAYS} days'
  and not exists (select 1 from examiner.regrade_log r where r.answer_id = al.answer_id)
"""
DONE_TODAY_SQL = "select count(*)::int from examiner.regrade_log where created_at >= date_trunc('day', now())"
INSERT_SQL = """
insert into examiner.regrade_log (answer_id, question_id, cached_score, second_score, drift, grade_source, model)
values ($1::uuid, $2::uuid, $3::smallint, $4::smallint, $5::smallint, $6, $7)
on conflict (answer_id) do nothing
"""
DRIFTED_SQL = f"""
select count(*)::int from examiner.regrade_log
where question_id = $1::uuid and drift <> 0 and created_at > now() - interval '{DRIFT_WINDOW_DAYS} days'
"""
SUSPEND_SQL = """
update examiner.answer_vectors set cluster_state = 'suspended', state_changed_at = now()
where question_id = $1::uuid and cluster_state = 'verified'
"""


def daily_cap() -> int:
    try:
        return max(0, int(os.getenv(DAILY_CAP_ENV, str(DEFAULT_DAILY_CAP))))
    except ValueError:
        return DEFAULT_DAILY_CAP


def pick_sample(candidates: Sequence[Any], *, rate: float, budget: int, rng: random.Random) -> list[Any]:
    """`rate` үлесі (кемінде 1, кандидат болса), бірақ тәуліктік қалған `budget`-тен аспайды."""
    if budget <= 0 or not candidates:
        return []
    want = max(1, round(len(candidates) * rate))
    return rng.sample(list(candidates), min(want, budget, len(candidates)))


def _loads(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


@dataclass
class RegradeReport:
    candidates: int = 0
    budget: int = 0
    sampled: int = 0
    regraded: int = 0
    drifted: int = 0
    suspended: list[str] = field(default_factory=list)
    dry_run: bool = True


async def run(pool: Any, gateway: LLMGateway | None, *, rate: float = DEFAULT_RATE, cap: int | None = None,
              dry_run: bool = True, rng: random.Random | None = None) -> RegradeReport:
    rng = rng or random.Random()
    cap = daily_cap() if cap is None else cap
    report = RegradeReport(dry_run=dry_run)
    async with pool.acquire() as conn:
        rows = list(await conn.fetch(CANDIDATES_SQL))
        done = int(await conn.fetchval(DONE_TODAY_SQL) or 0)
    report.candidates = len(rows)
    report.budget = max(0, cap - done)
    sample = pick_sample(rows, rate=rate, budget=report.budget, rng=rng)
    report.sampled = len(sample)
    if dry_run or gateway is None:
        return report
    for row in sample:
        hybrid = row["format"] in HYBRID_FORMATS
        max_score = 2 if hybrid else 4
        cached = (row["a"] if row["a"] is not None else max(0, row["s"] - 2)) if hybrid else row["s"]
        messages = _grading_messages(
            max_score=max_score, question_content=_loads(row["question_content"]) or {},
            key=(_loads(row["ecd_evidence"]) or {}).get("code_check_target") or {},
            rubric_0_4=_loads(row["rubric_0_4"]), reference_context=_loads(row["reference_context"]),
            answer_text=row["answer_text"], format_name=row["format"],
        )
        try:
            result = await gateway.complete(Task.SECOND_GRADING, SECOND_GRADING_PROMPT_REF, messages,
                                            schema=GradeDecision)
        except (LLMUnavailableError, LLMRequestError) as exc:
            logger.warning("t8 regrade stopped: %s", type(exc).__name__)
            break
        if not isinstance(result.parsed, GradeDecision):
            continue
        second = max(0, min(max_score, int(result.parsed.score)))
        drift = second - int(cached)
        report.regraded += 1
        async with pool.acquire() as conn:
            await conn.execute(INSERT_SQL, row["answer_id"], row["question_id"], int(cached), second, drift,
                               row["grade_source"], result.model)
            if drift:
                report.drifted += 1
                # Т8: сәйкессіздік қайталанса, кластерлер тоқтатылады; бұрынғы бағалар өзгермейді (Т4).
                if int(await conn.fetchval(DRIFTED_SQL, row["question_id"]) or 0) >= DRIFT_SUSPEND:
                    await conn.execute(SUSPEND_SQL, row["question_id"])
                    report.suspended.append(row["question_id"])
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Т8: re-grade a sample of cached AI grades")
    parser.add_argument("--run", action="store_true", help="make the paid second-grader calls (default: dry-run)")
    parser.add_argument("--rate", type=float, default=DEFAULT_RATE)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    async def go() -> RegradeReport:
        from ...llm_gateway import get_gateway
        from ..bank.repository import create_pool

        pool = await create_pool()
        try:
            return await run(pool, get_gateway() if args.run else None, rate=args.rate, dry_run=not args.run)
        finally:
            await pool.close()

    report = asyncio.run(go())
    print(f"candidates={report.candidates} daily_budget={report.budget} sampled={report.sampled} "
          f"regraded={report.regraded} drifted={report.drifted} suspended={len(report.suspended)} "
          f"{'(dry-run: no LLM calls, nothing written)' if report.dry_run else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
