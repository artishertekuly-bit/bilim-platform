"""Link imported questions that have no § to the nearest textbook § (a subject indexed after its bank was imported).

    python -m app.examiner.bank.link_topics --subject world_history --plan links.jsonl                  # cost only, $0
    python -m app.examiner.bank.link_topics --subject world_history --plan links.jsonl --embed --max-usd 0.15
    python -m app.examiner.bank.link_topics --subject world_history --plan links.jsonl --apply          # DB write, $0

Same rule as the importer: text-embedding-3-large of `ImportItem.embed_text()`, nearest § centroid, cosine ≥ 0.5.
A question whose stem or explanation names its own § («7-сынып оқулығына сәйкес (§10)») takes that § instead: on
world history the nearest § agreed with the named one in 75 % of 462 such questions.

Embedding and writing are separate on purpose: a topic_id can be set only once (trigger `questions_immutable`), so
the plan file is reviewed before `--apply`. The file also holds what every batch cost: an interrupted `--embed`
continues where it stopped, and `--max-usd` covers all runs on the same file.

`--max-usd` is a hard cap. Before each batch its worst case (TOKENS_PER_CHAR × every retry) must still fit; after
it the cost from the provider's usage report is counted.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .import_json import CORPUS_KEY, DEFAULT_BATCH, TOPIC_THRESHOLD, VectorIndex, _batches

TOKENS_PER_CHAR = 2     # upper bound: a Cyrillic letter is two bytes and a token is at least one byte
CHARS_PER_TOKEN = 1.35  # measured on 4840 Kazakh questions (the gateway's 2.5 halves the estimate)
TOP = 3
APPLY_BATCH = 500

_CITED_RE = re.compile(r"(\d{1,2})-сынып\w*[^§]{0,40}§\s*(\d{1,2})(?!\d)")

UNLINKED_SQL = """
select q.question_id::text as question_id,
       concat_ws(' | ', coalesce(q.era, ''), coalesce(q.subtopic, ''), coalesce(q.period_label, ''),
                 q.question_content ->> 'stem',
                 (select o ->> 'text' from jsonb_array_elements(q.question_content -> 'options') o
                  where o ->> 'id' = q.ecd_evidence -> 'code_check_target' ->> 'correct_option_id')) as text,
       q.question_content ->> 'stem' as stem, coalesce(q.explanation, '') as explanation
from examiner.questions q
where q.subject_id = $1::uuid and q.origin = 'imported' and q.topic_id is null
order by q.question_id
"""

APPLY_SQL = """
with linked as (
  update examiner.questions q set topic_id = r.topic_id
  from unnest($2::uuid[], $3::text[]) as r(question_id, topic_id)
  where q.question_id = r.question_id and q.subject_id = $1::uuid and q.origin = 'imported' and q.topic_id is null
  returning 1
) select count(*)::int from linked
"""


class CapReached(RuntimeError):
    pass


def nearest(centroids: VectorIndex, vectors: Sequence[Sequence[float]], top: int = TOP) -> list[list[list[Any]]]:
    """[[topic_id, cosine], …] of the `top` nearest § per vector, best first."""
    rows = centroids._rows
    out = []
    for vector in centroids._unit(vectors):
        scores = [float(sum(a * b for a, b in zip(vector, row))) for row in rows] if isinstance(rows, list) \
            else (rows @ vector).tolist()
        best = sorted(range(len(scores)), key=lambda i: -scores[i])[:top]
        out.append([[centroids.labels[i], round(scores[i], 4)] for i in best])
    return out


def read_plan(path: Path) -> tuple[dict[str, list[list[Any]]], float]:
    """(question_id → nearest §, dollars already spent). A batch is one line, so a torn last line is ignored."""
    links: dict[str, list[list[Any]]] = {}
    spent = 0.0
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                batch = json.loads(line)
            except json.JSONDecodeError:
                continue
            links.update(batch["links"])
            spent += batch["usd"]
    return links, spent


def cited(rows: Sequence[Mapping[str, Any]], paragraphs: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """question_id → the § the question names itself (grade + number; «16–17» covers both). Only when exactly one
    § of the subject has that grade and number."""
    index: dict[tuple[int, int], set[str]] = defaultdict(set)
    for p in paragraphs:
        numbers = [int(n) for n in re.findall(r"\d+", p["paragraph_no"] or "")]
        if numbers and numbers[-1] < 100:
            for number in range(numbers[0], numbers[-1] + 1):
                index[(int(p["grade"]), number)].add(p["topic_id"])
    out = {}
    for row in rows:
        match = _CITED_RE.search(row["stem"]) or _CITED_RE.search(row["explanation"])
        topics = index.get((int(match[1]), int(match[2])), set()) if match else set()
        if len(topics) == 1:
            out[row["question_id"]] = next(iter(topics))
    return out


def choose(links: Mapping[str, Sequence[Sequence[Any]]], known: set[str], threshold: float,
           named: Mapping[str, str] | None = None) -> dict[str, str]:
    """question_id → §: the § the question names, else the nearest one at or above the threshold that still exists
    in the corpus."""
    near = {q: best[0][0] for q, best in links.items()
            if best and best[0][1] >= threshold and best[0][0] in known}
    return {**near, **(named or {})}


async def embed_plan(rows: Sequence[Mapping[str, str]], *, centroids: VectorIndex, path: Path, max_usd: float,
                     embed: Callable[[list[str]], Any], usd_per_token: float, attempts: int,
                     batch_size: int = DEFAULT_BATCH) -> float:
    """Embeds the rows missing from the plan file; returns the total spent on this file. `embed(texts)` →
    (vectors, dollars from the usage report)."""
    done, spent = read_plan(path)
    todo = [r for r in rows if r["question_id"] not in done]
    for batch in _batches(todo, batch_size):
        texts = [r["text"] for r in batch]
        reserve = sum(map(len, texts)) * TOKENS_PER_CHAR * usd_per_token * attempts
        if spent + reserve > max_usd:
            raise CapReached(f"cap ${max_usd}: spent ${spent:.4f}, the next batch may cost up to ${reserve:.4f}")
        usd = reserve   # counted in full if the call fails or reports no usage
        links: dict[str, Any] = {}
        try:
            vectors, reported = await embed(texts)
            usd = reported or reserve
            links = dict(zip((r["question_id"] for r in batch), nearest(centroids, vectors), strict=True))
        finally:
            spent += usd
            with path.open("a", encoding="utf-8") as handle:
                handle.write("\n" + json.dumps({"usd": usd, "links": links}, ensure_ascii=False) + "\n")   # after a torn line too
    return spent


def summary(links: Mapping[str, Sequence[Sequence[Any]]], chosen: Mapping[str, str]) -> list[str]:
    per_topic = Counter(chosen.values())
    per_book = Counter(topic.split("#")[0] for topic in chosen.values())
    return [f"embedded {len(links)} · linked {len(chosen)} · embedded but not linked {len(links.keys() - chosen.keys())}",
            f"§ with questions {len(per_topic)} · most on one § {max(per_topic.values(), default=0)}",
            "books: " + ", ".join(f"{book} {n}" for book, n in sorted(per_book.items()))]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.examiner.bank.link_topics")
    parser.add_argument("--subject", required=True, help="corpus.subjects slug")
    parser.add_argument("--plan", required=True, type=Path, help="JSONL plan file (created by --embed)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--embed", action="store_true", help="PAID: embed the unlinked questions into the plan file")
    mode.add_argument("--apply", action="store_true", help="write the planned topic_id values (cannot be changed later)")
    parser.add_argument("--max-usd", type=float, help="hard cap, required with --embed")
    parser.add_argument("--threshold", type=float, default=TOPIC_THRESHOLD)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH,
                        help="a smaller batch reserves less, so more of the cap can be used")
    return parser


async def _main(args: argparse.Namespace) -> int:
    from ... import rag_db
    from ...llm_gateway import LLMGateway, Priority, load_config
    from ...llm_gateway.retry import RetryPolicy
    from ...llm_gateway.telemetry import MemorySink
    from .cli import _load_environment
    from .import_json import PgImportRepo
    from .repository import create_pool

    _load_environment()
    pool = await create_pool(max_size=2)
    try:
        rag = await rag_db.get_pool() or pool
        subject_id = await rag_db.subject_id_for(rag, args.subject)
        if subject_id is None:
            raise SystemExit(f"corpus.subjects has no slug '{args.subject}'")
        rows = [dict(r) for r in await pool.fetch(UNLINKED_SQL, subject_id)]
        config = load_config()
        pricing = config.models[config.embeddings[CORPUS_KEY]].pricing
        if pricing is None:
            raise SystemExit("the corpus embedding model has no price: the cap cannot be kept")
        chars = sum(len(r["text"]) for r in rows)
        rate = pricing.input_per_mtok / 1e6
        print(f"unlinked {len(rows)} · {chars} chars · est ${chars / CHARS_PER_TOKEN * rate:.4f} to embed all")

        if args.embed:
            sink = MemorySink()
            gateway = LLMGateway(config, sink=sink)
            centroids = await PgImportRepo(pool, rag_pool=rag).topic_centroids(subject_id)
            if not len(centroids):
                raise SystemExit(f"'{args.subject}' has no indexed textbook")

            async def embed(texts: list[str]) -> tuple[list[list[float]], float]:
                sink.records.clear()
                vectors = await gateway.embed(texts, model_key=CORPUS_KEY, priority=Priority.BACKGROUND)
                return vectors, sum(r.cost_usd or 0.0 for r in sink.records)

            try:
                spent = await embed_plan(rows, centroids=centroids, path=args.plan, max_usd=args.max_usd, embed=embed,
                                         usd_per_token=rate, attempts=RetryPolicy().max_attempts,
                                         batch_size=max(1, args.batch_size))
                print(f"spent ${spent:.4f} of ${args.max_usd}")
            except CapReached as exc:
                print(f"STOPPED: {exc}")

        links, _ = read_plan(args.plan)
        paragraphs = await rag.fetch("select topic_id, grade::int as grade, paragraph_no from corpus.paragraphs "
                                     "where subject_id = $1::uuid", subject_id)
        named = cited(rows, paragraphs)
        waiting = {r["question_id"] for r in rows}      # already linked rows of an old plan are left out
        links = {q: best for q, best in links.items() if q in waiting}
        chosen = choose(links, {p["topic_id"] for p in paragraphs}, args.threshold, named)
        print("\n".join([*summary(links, chosen), f"§ named by the question itself {len(named)}"]))
        if args.apply:
            written = 0
            for batch in _batches(sorted(chosen.items()), APPLY_BATCH):
                written += await pool.fetchval(APPLY_SQL, subject_id, [q for q, _ in batch], [t for _, t in batch])
            print(f"written {written}")
    finally:
        await pool.close()
        await rag_db.close_pool()
    return 0


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.embed and (args.max_usd is None or args.max_usd <= 0):
        parser.error("--embed needs --max-usd")
    return asyncio.run(_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
