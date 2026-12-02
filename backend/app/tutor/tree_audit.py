"""Оқушы ағашының түйін күйлерін (Supabase: `tutor.student_knowledge_tree`, `tutor.tutor_nodes`) қазіргі
ережелермен тексеру және тазалау (D105). $0: LLM мен эмбеддинг жоқ.

Ағашқа жаңа жол тек мына ережелермен ашылады (engine.py, service.py). Бұл құрал бұрын жазылған жолдарды да
сол ережеге келтіреді:
  * not_learnable — түйін оқуға жарамайды (is_learnable = false не жалпы атау: «Тарих», «Хан», «Сурет»).
  * bridge_only   — түйін бұл оқушыда ешқашан фокус болмаған: оны тек тегтеушінің «көпірі» ашқан.
  * thin_exposure — фокус болған, бірақ оқушының өз дәлелі де (ACTIVE_CLAIM), қатесі де жоқ, ал тьютордың
                    жауаптары түйін ақпаратының ≥ 70%-ын (engine.COVERAGE_MIN) ешқашан қамтымаған.
Қалғаны — keep. Сонымен қатар графта әлі оқуға жарамды деп тұрған жалпы атаулы түйіндер көрсетіледі.

Әдепкіде тек есеп (ештеңе жазылмайды). `--apply` белгіленген жолдарды өшіріп, жалпы түйіндерді
`is_learnable = false` етеді — бір транзакцияда.

    python -m app.tutor.tree_audit            # есеп (dry-run)
    python -m app.tutor.tree_audit --apply    # тазалау
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from . import engine as E
from .aliases import GENERIC_WORDS, is_generic_name

KEEP = "keep"
NOT_LEARNABLE = "not_learnable"
BRIDGE_ONLY = "bridge_only"
THIN_EXPOSURE = "thin_exposure"
REMOVE = (NOT_LEARNABLE, BRIDGE_ONLY, THIN_EXPOSURE)

ROWS_SQL = """/* tree_audit:rows */
select t.student_id::text as student_id, t.node_id, n.canonical_name, n.is_learnable, coalesce(n.description, '') as description
from tutor.student_knowledge_tree t
join tutor.tutor_nodes n on n.node_id = t.node_id
"""

TURNS_SQL = """/* tree_audit:turns */
select c.student_id::text as student_id, (m.meta->>'focal')::bigint as node_id, m.text as reply,
       coalesce(m.meta->'tags'->>'evidence_mode', '') as evidence_mode,
       coalesce(m.meta->'tags'->>'arg_depth', 'NONE') as arg_depth,
       coalesce(m.meta->'tags'->>'error_type', 'NONE') as error_type
from tutor.messages m
join tutor.conversations c on c.conversation_id = m.conversation_id
where m.role = 'tutor' and m.status = 'complete' and m.meta->>'focal' ~ '^[0-9]+$'
"""

GENERIC_NODES_SQL = """/* tree_audit:generic_nodes */
select node_id, canonical_name from tutor.tutor_nodes where is_learnable and lower(canonical_name) = any($1::text[])
"""

DELETE_SQL = """/* tree_audit:delete */
delete from tutor.student_knowledge_tree t
using unnest($1::uuid[], $2::bigint[]) as x(student_id, node_id)
where t.student_id = x.student_id and t.node_id = x.node_id
"""

UNLEARN_SQL = "/* tree_audit:unlearn */ update tutor.tutor_nodes set is_learnable = false where node_id = any($1::bigint[])"


@dataclass(frozen=True)
class TreeRow:
    student_id: str
    node_id: int
    name: str
    learnable: bool
    description: str


@dataclass(frozen=True)
class FocalTurn:
    student_id: str
    node_id: int
    reply: str
    evidence_mode: str = "PASSIVE_ASK"
    arg_depth: str = "NONE"
    error_type: str = "NONE"


def classify(row: TreeRow, turns: Sequence[FocalTurn]) -> str:
    """Бір жол үшін шешім. `turns` — осы оқушының осы түйін фокус болған жауаптары."""
    if not row.learnable or is_generic_name(row.name):
        return NOT_LEARNABLE
    if not turns:
        return BRIDGE_ONLY
    for turn in turns:
        tags = E.Tags(evidence_mode=turn.evidence_mode, arg_depth=turn.arg_depth, error_type=turn.error_type)
        if not E.opens_by_exposure(tags):
            return KEEP          # оқушының өз дәлелі не қатесі — ағашта қалады
        if E.coverage(turn.reply, row.description) >= E.COVERAGE_MIN:
            return KEEP          # тьютор түйін ақпаратын жеткілікті түсіндірген
    return THIN_EXPOSURE


def audit(rows: Iterable[TreeRow], turns: Iterable[FocalTurn]) -> dict[str, list[TreeRow]]:
    by_key: dict[tuple[str, int], list[FocalTurn]] = defaultdict(list)
    for turn in turns:
        by_key[(turn.student_id, turn.node_id)].append(turn)
    result: dict[str, list[TreeRow]] = defaultdict(list)
    for row in rows:
        result[classify(row, by_key.get((row.student_id, row.node_id), []))].append(row)
    return result


def report(result: dict[str, list[TreeRow]], generic_nodes: Sequence[tuple[int, str]]) -> dict[str, Any]:
    total = sum(len(v) for v in result.values())
    return {
        "tree_rows": total,
        **{k: len(result.get(k, [])) for k in (KEEP, *REMOVE)},
        "students_affected": len({r.student_id for k in REMOVE for r in result.get(k, [])}),
        "remove_sample": {k: [f"{r.name} (#{r.node_id})" for r in result.get(k, [])][:10] for k in REMOVE},
        "generic_learnable_nodes": len(generic_nodes),
        "generic_sample": [f"{name} (#{nid})" for nid, name in generic_nodes][:15],
    }


async def run(apply: bool) -> int:
    import asyncpg

    try:
        from dotenv import load_dotenv

        load_dotenv(os.path.join(os.path.dirname(__file__), "..", "..", ".env"))
    except ImportError:
        pass
    dsn = os.getenv("TUTOR_DATABASE_URL", "").strip()
    if not dsn:
        print("TUTOR_DATABASE_URL is not set", file=sys.stderr)
        return 2
    conn = await asyncpg.connect(dsn, statement_cache_size=0)
    try:
        rows = [TreeRow(r["student_id"], int(r["node_id"]), r["canonical_name"], bool(r["is_learnable"]),
                        r["description"]) for r in await conn.fetch(ROWS_SQL)]
        turns = [FocalTurn(r["student_id"], int(r["node_id"]), r["reply"] or "", r["evidence_mode"], r["arg_depth"],
                           r["error_type"]) for r in await conn.fetch(TURNS_SQL)]
        generic = [(int(r["node_id"]), r["canonical_name"])
                   for r in await conn.fetch(GENERIC_NODES_SQL, sorted(GENERIC_WORDS))]
        result = audit(rows, turns)
        summary = report(result, generic)
        summary["dry_run"] = not apply
        if apply:
            doomed = [r for k in REMOVE for r in result.get(k, [])]
            async with conn.transaction():
                deleted = await conn.execute(DELETE_SQL, [r.student_id for r in doomed], [r.node_id for r in doomed])
                unlearned = await conn.execute(UNLEARN_SQL, [nid for nid, _ in generic])
            summary["applied"] = {"deleted": deleted, "unlearned": unlearned}
    finally:
        await conn.close()
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="белгіленген жолдарды өшіру (әдепкіде тек есеп)")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    return asyncio.run(run(args.apply))


if __name__ == "__main__":
    raise SystemExit(main())
