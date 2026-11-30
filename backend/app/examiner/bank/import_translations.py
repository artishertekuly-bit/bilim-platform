"""Translations of imported bank questions (D101, Phase 2.5): attaches e.g. RU items to their Kazakh rows.

    python -m app.examiner.bank.import_translations --lang ru \
        --input history=../data/question_bank/kz_history_full_ru.json \
        --input world_history=../data/question_bank/world_history_full_ru.json [--write]

No embedding and no LLM call ($0): the translation reuses the parent's question_id, vector and answer key. An item
joins its Kazakh parent by (subject, fact_key); the Phase 1 importer keeps no source `id`, and fact_key is unique per
subject. `period` / `answer` are read as `period_label` / `correct_answer`. Guards, each counted and skipped:
  * invalid: not a 4-option MCQ with stem, answer, era, subtopic, period, year and explanation (`parse_item`);
  * unmatched: no Kazakh parent (filtered out in Phase 1, or never imported); no orphan translation is written;
  * answer mismatch: the correct letter differs from the parent's (the shared option ids would mark another answer);
  * duplicate: a fact_key already seen in the same file.
Writes go in batches (`--batch-size`, default 50): one INSERT … ON CONFLICT (question_id, lang) DO UPDATE per batch
that only touches rows whose text changed, so a re-run reports everything as unchanged.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .import_json import OPTION_IDS, _load_file, _parse_input, parse_item

ALIASES = {"period": "period_label", "answer": "correct_answer"}
DEFAULT_BATCH = 50


def normalize(raw: Any) -> Any:
    """One key set for every translation file: `period` → `period_label`, `answer` → `correct_answer`."""
    if not isinstance(raw, Mapping):
        return raw
    out = dict(raw)
    for alias, canonical in ALIASES.items():
        if out.get(canonical) is None and alias in out:
            out[canonical] = out.pop(alias)
    return out


@dataclass(frozen=True)
class Parent:
    question_id: str
    letter: str            # the Kazakh row's correct option id (a–d)


@dataclass(frozen=True)
class Translation:
    question_id: str
    fact_key: str
    question_content: dict[str, Any]
    era: str
    subtopic: str
    period_label: str
    explanation: str
    verified_source: str | None


@dataclass
class Stats:
    slug: str
    path: str
    total: int = 0
    matched: int = 0
    invalid: int = 0
    unmatched: int = 0
    mismatched: int = 0
    duplicate: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0

    def lines(self, *, write: bool) -> list[str]:
        lines = [f"{self.slug} ({Path(self.path).name}): {self.total} items, matched to KK id {self.matched}, "
                 f"unmatched/filtered in Phase 1 {self.unmatched}, answer-letter mismatch {self.mismatched}, "
                 f"invalid {self.invalid}, duplicate fact_key {self.duplicate}"]
        if write:
            lines.append(f"  written: inserted {self.inserted}, updated {self.updated}, unchanged {self.unchanged}")
        return lines


def match(raw_items: Sequence[Any], parents: Mapping[str, Parent], stats: Stats) -> list[Translation]:
    out: list[Translation] = []
    seen: set[str] = set()
    for raw in raw_items:
        stats.total += 1
        item = parse_item(normalize(raw))
        if item is None:
            stats.invalid += 1
            continue
        if item.fact_key in seen:
            stats.duplicate += 1
            continue
        seen.add(item.fact_key)
        parent = parents.get(item.fact_key)
        if parent is None:
            stats.unmatched += 1
            continue
        if OPTION_IDS[item.correct_index] != parent.letter:
            stats.mismatched += 1
            continue
        source = raw.get("verified_source") if isinstance(raw, Mapping) else None
        out.append(Translation(
            question_id=parent.question_id, fact_key=item.fact_key,
            question_content={"stem": item.stem,
                              "options": [{"id": i, "text": t} for i, t in zip(OPTION_IDS, item.options)]},
            era=item.era, subtopic=item.subtopic, period_label=item.period_label, explanation=item.explanation,
            verified_source=source.strip() if isinstance(source, str) and source.strip() else None,
        ))
    stats.matched = len(out)
    return out


class TranslationRepo(Protocol):
    async def parents(self, slug: str) -> dict[str, Parent]: ...
    async def upsert(self, lang: str, rows: Sequence[Translation]) -> tuple[int, int]: ...


class PgTranslationRepo:
    """One query per subject to read the parents, one per batch to write."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def parents(self, slug: str) -> dict[str, Parent]:
        rows = await self._pool.fetch(
            """
            select fact_key, question_id::text as question_id,
                   ecd_evidence -> 'code_check_target' ->> 'correct_option_id' as letter
            from examiner.questions
            where origin = 'imported' and subject = $1 and fact_key is not null
            """,
            slug,
        )
        return {r["fact_key"]: Parent(r["question_id"], r["letter"]) for r in rows}

    async def upsert(self, lang: str, rows: Sequence[Translation]) -> tuple[int, int]:
        """(inserted, updated); rows whose text is unchanged are not touched."""
        def col(name: str) -> list[Any]:
            return [getattr(r, name) for r in rows]

        from .repository import _retry_once

        # Idempotent (ON CONFLICT … WHERE changed): a batch cut by a dropped pooler connection is safe to resend.
        result = await _retry_once(lambda: self._pool.fetch(
            """
            insert into examiner.question_translations as t
              (question_id, lang, question_content, era, subtopic, period_label, explanation, verified_source)
            select r.question_id::uuid, $1, r.question_content::jsonb, r.era, r.subtopic, r.period_label,
                   r.explanation, r.verified_source
            from unnest($2::text[], $3::text[], $4::text[], $5::text[], $6::text[], $7::text[], $8::text[])
              as r(question_id, question_content, era, subtopic, period_label, explanation, verified_source)
            on conflict (question_id, lang) do update set
              question_content = excluded.question_content, era = excluded.era, subtopic = excluded.subtopic,
              period_label = excluded.period_label, explanation = excluded.explanation,
              verified_source = excluded.verified_source, source = 'import', updated_at = now()
            where (t.question_content, t.era, t.subtopic, t.period_label, t.explanation, t.verified_source)
                  is distinct from (excluded.question_content, excluded.era, excluded.subtopic,
                                    excluded.period_label, excluded.explanation, excluded.verified_source)
            returning (xmax = 0) as inserted
            """,
            lang, col("question_id"), [json.dumps(r.question_content, ensure_ascii=False) for r in rows],
            col("era"), col("subtopic"), col("period_label"), col("explanation"), col("verified_source"),
        ))
        inserted = sum(1 for r in result if r["inserted"])
        return inserted, len(result) - inserted


def _batches(items: Sequence[Any], size: int) -> Iterator[Sequence[Any]]:
    for start in range(0, len(items), size):
        yield items[start:start + size]


async def run(inputs: Sequence[tuple[str, Path]], *, repo: TranslationRepo, lang: str, write: bool,
              batch_size: int = DEFAULT_BATCH, load: Any = _load_file) -> list[Stats]:
    if lang == "kk":
        raise ValueError("Kazakh is the parent row, not a translation")
    parents: dict[str, dict[str, Parent]] = {}
    report: list[Stats] = []
    for slug, path in inputs:
        if slug not in parents:
            parents[slug] = await repo.parents(slug)
        stats = Stats(slug, str(path))
        rows = match(load(path), parents[slug], stats)
        if write:
            for batch in _batches(rows, max(1, batch_size)):
                inserted, updated = await repo.upsert(lang, batch)
                stats.inserted += inserted
                stats.updated += updated
            stats.unchanged = len(rows) - stats.inserted - stats.updated
        report.append(stats)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.examiner.bank.import_translations")
    parser.add_argument("--input", action="append", type=_parse_input, required=True, metavar="SLUG=PATH",
                        help="subject slug and translation JSON file; repeatable")
    parser.add_argument("--lang", default="ru")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", dest="write", action="store_false", help="default: match and count only")
    mode.add_argument("--write", dest="write", action="store_true")
    parser.set_defaults(write=False)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH)
    return parser


async def _main(args: argparse.Namespace) -> int:
    from .cli import _load_environment
    from .repository import create_pool

    _load_environment()
    pool = await create_pool(max_size=2)
    try:
        report = await run(args.input, repo=PgTranslationRepo(pool), lang=args.lang, write=args.write,
                           batch_size=args.batch_size)
    finally:
        await pool.close()
    print(("WRITE" if args.write else "DRY RUN") + f" lang={args.lang}")
    print("\n".join(line for stats in report for line in stats.lines(write=args.write)))
    return 0


def main() -> int:
    return asyncio.run(_main(build_parser().parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
