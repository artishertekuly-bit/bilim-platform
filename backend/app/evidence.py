"""Дәлелдер журналы (D107, аудиттің 3-толқыны): `public.student_evidence_events`.

Тьютор, емтихан және ойын бір журналға жазады. `node_id` — оқулық § кілті (`topic_id`, мысалы 'kazakh6.md#§10'):
ол тьютор түйінінде де (`tutor_nodes.topic_id`), емтихан сұрағында да (`examiner.questions.topic_id`) бар.

- жазу: емтихан — сессия жабылғанда әр бағаланған X1/X2 тапсырма (салмағы 1.00); тьютор — оқушының өз пікірі
  тексерілген қадам (0.70); ойын — емтихан банкінің тапсырмасына жауап (0.25, тек журналға: ресми P/F оқымайды, D3);
- оқу: тьютор соңғы 14 күнде емтихан мен ойында қате кеткен тақырыптарды өзі ұсынады; мұғалім аналитикасы.

Журнал міндетті емес: кесте әлі көшірілмесе не рөлдің рұқсаты жоқ болса, жазу/оқу үнсіз өткізіледі (негізгі
әрекет — бағалау, жауап — құламайды). Әр жазу savepoint ішінде: сыртқы транзакция бұзылмайды.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import asyncpg

from .mastery_scale import EVIDENCE_WEIGHTS, EXAM_CORRECT_MIN_SCORE

logger = logging.getLogger("bilim.evidence")

REMEDIATION_DAYS = 14
LEDGER_ERRORS = (asyncpg.UndefinedTableError, asyncpg.InsufficientPrivilegeError, asyncpg.UndefinedColumnError,
                 asyncpg.UndefinedFunctionError)


@dataclass(frozen=True)
class Evidence:
    student_id: str
    node_id: str
    source: str                       # tutor | exam | game
    is_correct: bool
    error_type: str | None = None
    item_id: str | None = None
    session_id: str | None = None

    @property
    def weight(self) -> float:
        return EVIDENCE_WEIGHTS[self.source]

    @property
    def textbook_id(self) -> str | None:
        return self.node_id.split("#", 1)[0] if "#" in self.node_id else None


INSERT_SQL = """
insert into public.student_evidence_events
  (student_id, node_id, textbook_id, source, is_correct, weight, error_type, item_id, session_id)
select e.student_id::uuid, e.node_id, e.textbook_id, e.source, e.is_correct, e.weight, e.error_type, e.item_id,
       e.session_id
from unnest($1::text[], $2::text[], $3::text[], $4::text[], $5::bool[], $6::numeric[], $7::text[], $8::text[],
            $9::text[])
  as e(student_id, node_id, textbook_id, source, is_correct, weight, error_type, item_id, session_id)
on conflict do nothing
"""

# Емтихан сессиясы жабылғанда (аяқталған не тасталған): әр бағаланған X1/X2 тапсырма — бір оқиға.
EXAM_SESSION_SQL = f"""
insert into public.student_evidence_events
  (student_id, node_id, textbook_id, source, is_correct, weight, error_type, item_id, session_id)
select s.student_id, q.topic_id, split_part(q.topic_id, '#', 1), 'exam',
       g.s >= {EXAM_CORRECT_MIN_SCORE}, {EVIDENCE_WEIGHTS['exam']},
       case when g.s >= {EXAM_CORRECT_MIN_SCORE} then null else 'EXAM_WRONG' end, i.item_id::text, s.session_id::text
from examiner.session_items i
join examiner.sessions s on s.session_id = i.session_id
join examiner.questions q on q.question_id = i.question_id
join examiner.effective_grades g on g.item_id = i.item_id
where i.session_id = $1::uuid and i.tier <> 'X3' and g.s is not null and position('#' in q.topic_id) > 0
on conflict do nothing
"""

GAME_TOPICS_SQL = """
select question_id::text as question_id, topic_id from examiner.questions
where question_id = any($1::text[]::uuid[]) and position('#' in topic_id) > 0
"""

# Ойынның дұрыс жауаптары § бойынша ең көбі 0.75-ке тазартады: ойын жалғыз өзі емтихан қатесін (1.00) ешқашан
# өшірмейді, ойын қатесі (+0.25) шектелмейді. coalesce — тек емтихан не тек ойын оқиғасы бар § үшін.
GAME_CLEAR_CAP = 0.75
_NET = "case when is_correct then -weight else weight end"
REMEDIATION_SCORE = (f"coalesce(sum({_NET}) filter (where source = 'exam'), 0)"
                     f" + greatest(coalesce(sum({_NET}) filter (where source = 'game'), 0), -{GAME_CLEAR_CAP})")

REMEDIATION_SQL = f"""
select node_id,
       ({REMEDIATION_SCORE})::float8 as score,
       count(*) filter (where not is_correct)::int as failures,
       array_agg(distinct source) filter (where not is_correct) as sources,
       max(created_at) as last_at
from public.student_evidence_events
where student_id = $1::uuid and source in ('exam', 'game')
  and created_at > now() - interval '{REMEDIATION_DAYS} days'
group by node_id
having {REMEDIATION_SCORE} > 0
order by score desc, last_at desc
limit $2
"""


async def _guarded(conn: Any, sql: str, *args: Any) -> bool:
    """Savepoint ішінде орындайды; журнал жоқ/рұқсат жоқ болса — False, сыртқы транзакция бұзылмайды."""
    try:
        async with conn.transaction():
            await conn.execute(sql, *args)
        return True
    except LEDGER_ERRORS as exc:
        logger.debug("evidence ledger unavailable: %s", type(exc).__name__)
        return False


def _labeled(sql: str, label: str | None) -> str:
    return f"/* {label} */ {sql.lstrip()}" if label else sql


async def record_evidence(conn: Any, events: Sequence[Evidence], *, label: str | None = None) -> int:
    events = [e for e in events if e.node_id]
    if not events:
        return 0
    ok = await _guarded(
        conn, _labeled(INSERT_SQL, label),
        [e.student_id for e in events], [e.node_id for e in events], [e.textbook_id for e in events],
        [e.source for e in events], [e.is_correct for e in events], [e.weight for e in events],
        [e.error_type for e in events], [e.item_id for e in events], [e.session_id for e in events],
    )
    return len(events) if ok else 0


async def record_exam_session(conn: Any, session_id: str) -> bool:
    return await _guarded(conn, EXAM_SESSION_SQL, session_id)


@dataclass(frozen=True)
class RemediationTopic:
    node_id: str
    score: float
    failures: int
    sources: tuple[str, ...]


def tutor_evidence(*, student_id: str, node_id: str | None, evidence_mode: str, arg_depth: str, error_type: str,
                   item_id: str, session_id: str) -> Evidence | None:
    """Тьютор қадамы дәлел бола ма: оқушы өз пікірін айтты (ACTIVE_CLAIM, дәлелі бар) не қате тегі қойылды.
    Пассив сұрақ — дәлел емес. Түйінде § кілті болмаса — None."""
    if not node_id:
        return None
    if error_type in ("GAP", "MISC"):
        return Evidence(student_id, node_id, "tutor", False, error_type=error_type, item_id=item_id,
                        session_id=session_id)
    if evidence_mode == "ACTIVE_CLAIM" and arg_depth in ("ECHO", "FULL"):
        return Evidence(student_id, node_id, "tutor", True, item_id=item_id, session_id=session_id)
    return None


async def remediation_topics(conn: Any, student_id: str, *, limit: int = 3,
                             label: str | None = None) -> list[RemediationTopic]:
    """Соңғы REMEDIATION_DAYS күнде емтихан мен ойында қате кеткен (дұрыстан басым) тақырыптар, салмақпен."""
    try:
        rows = await conn.fetch(_labeled(REMEDIATION_SQL, label), student_id, limit)
    except LEDGER_ERRORS as exc:
        logger.debug("evidence ledger unavailable: %s", type(exc).__name__)
        return []
    return [RemediationTopic(r["node_id"], float(r["score"]), int(r["failures"]), tuple(r["sources"] or ()))
            for r in rows]
