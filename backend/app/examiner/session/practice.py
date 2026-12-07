"""D104: банк тапсырмасына ойында берілген жауап (жаттығу) — емтихан жағының статистикасы.

Ойын емтихан кестелеріне өзі жазбайды: сол процестегі емтихан сервисі арқылы жазады (examiner_svc).
  * көрсетілген тапсырма → `student_item_exposure` (n + 1): емтихан оны оқушыға жақын арада қайта бермейді;
  * жауап → `practice_answers` (код тексерген c ∈ {0, 1} және жауап пішіні): тапсырманың статистикасы.
Емтихан бағасына да, «меңгерілді» деңгейіне де кірмейді (`answer_log` тек емтихан сессиясына).
Жазу міндетті емес: қате журналға түседі, ойын тоқтамайды.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ...evidence import GAME_TOPICS_SQL, Evidence, record_evidence
from ...lang import normalize_lang

CONTEXT_KIND_CHARS = 40

INSERT_PRACTICE = """/* examiner:insert_practice */
insert into examiner.practice_answers (question_id, student_id, context_id, context_kind, lang, answer, c)
select t.q, t.s, t.ctx, t.kind, t.lang, t.answer::jsonb, t.c
from unnest($1::uuid[], $2::uuid[], $3::uuid[], $4::text[], $5::text[], $6::text[], $7::smallint[])
  as t(q, s, ctx, kind, lang, answer, c)
where exists (select 1 from examiner.questions x where x.question_id = t.q)
"""

UPSERT_EXPOSURE = """/* examiner:practice_exposure */
insert into examiner.student_item_exposure (student_id, question_id, n, last_seen_at)
select t.s, t.q, count(*)::int, now()
from unnest($1::uuid[], $2::uuid[]) as t(s, q)
where exists (select 1 from examiner.questions x where x.question_id = t.q)
group by t.s, t.q
on conflict (student_id, question_id) do update
  set n = examiner.student_item_exposure.n + excluded.n, last_seen_at = now()
"""


@dataclass(frozen=True)
class PracticeEntry:
    student_id: str
    question_id: str
    c: int | None = None                 # 1 / 0; None — тек көрсетілді (не уақыт бітті)
    answer: dict[str, Any] | None = None
    lang: str = "kk"
    context_id: str | None = None        # ойын бөлмесі
    context_kind: str | None = None      # ойын түрі

    @property
    def answered(self) -> bool:
        return self.c is not None


async def record_practice(pool: Any, entries: Sequence[PracticeEntry]) -> tuple[int, int]:
    """Бір транзакцияда: көрсетілгендер — exposure, жауаптар — practice_answers. (жауап саны, көрсетілген саны)."""
    answered = [e for e in entries if e.answered]
    shown = [e for e in entries if not e.answered]
    if not entries:
        return 0, 0
    async with pool.acquire() as conn, conn.transaction():
        if answered:
            await conn.execute(
                INSERT_PRACTICE,
                [e.question_id for e in answered], [e.student_id for e in answered],
                [e.context_id for e in answered],
                [(e.context_kind or "")[:CONTEXT_KIND_CHARS] or None for e in answered],
                [normalize_lang(e.lang) for e in answered],
                [json.dumps(e.answer, ensure_ascii=False) if e.answer is not None else None for e in answered],
                [int(bool(e.c)) for e in answered],
            )
        if shown:
            await conn.execute(UPSERT_EXPOSURE, [e.student_id for e in shown], [e.question_id for e in shown])
        if answered:
            # D107: ойын жауабы дәлелдер журналына салмағы 0.25-пен (тек журнал: ресми P/F оны оқымайды, D3).
            topics = {r["question_id"]: r["topic_id"]
                      for r in await conn.fetch(GAME_TOPICS_SQL, [e.question_id for e in answered])}
            await record_evidence(conn, [
                Evidence(e.student_id, topics[e.question_id], "game", bool(e.c),
                         error_type=None if e.c else "GAME_WRONG", session_id=e.context_id)
                for e in answered if e.question_id in topics
            ])
    return len(answered), len(shown)
