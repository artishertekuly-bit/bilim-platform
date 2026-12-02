"""$0 оқулық суреттерінің импорты және чанкқа байлау: `corpus.visual_assets` (тек Contabo, RAG_DATABASE_URL).

    python scripts/ingest_visual_assets.py --apply-ddl
    python scripts/ingest_visual_assets.py --manifest books/kazakh_images/all_hybrid_manifest.json \
        --assets-root books/kazakh_images --subject kz_history --dry-run

Байлау OpenAI-сыз (app/visual_assets.py: anchor_exact → entity_overlap). `--embed-fallback` әдепкіде өшірулі:
берілсе, байланбаған жолдардың USD бағасы алдын ала шығады және `--max-usd` шегінен аспаса ғана эмбеддинг жасалады.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import rag_db  # noqa: E402
from app import visual_assets as VA  # noqa: E402

DDL_PATH = ROOT / "backend" / "sql" / "contabo" / "20261202120000_corpus_visual_assets.sql"
BATCH_SIZE = 50
EMBED_USD_PER_1M = 0.13    # corpus_embedding = text-embedding-3-large
CHARS_PER_TOKEN = 2.5

CHUNKS_SQL = """/* visual_assets:chunks */
select m.chunk_id, m.book, m.paragraph_no, m.chapter, t.content
from corpus.chunk_meta m
join corpus.textbooks b on b.book = m.book
join corpus.subjects s on s.id = b.subject_id
join corpus.chunk_text t on t.chunk_id = m.chunk_id
where s.slug = $1 and not m.is_back_matter
order by m.book, m.section_no, m.chunk_order_index
"""

BOOKS_SQL = """/* visual_assets:books */
select b.book from corpus.textbooks b join corpus.subjects s on s.id = b.subject_id where s.slug = $1
"""

UPSERT_SQL = """/* visual_assets:upsert */
insert into corpus.visual_assets (id, subject, book, page, chapter, paragraph, asset_type, pedagogical_value, title,
                                  md_anchor, entities, chunk_id, match_method, webp_rel_path, width, height, updated_at)
values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11::text[], $12, $13, $14, $15, $16, now())
on conflict (id) do update set
  book = excluded.book, page = excluded.page, chapter = excluded.chapter, paragraph = excluded.paragraph,
  asset_type = excluded.asset_type, pedagogical_value = excluded.pedagogical_value, title = excluded.title,
  md_anchor = excluded.md_anchor, entities = excluded.entities, chunk_id = excluded.chunk_id,
  match_method = excluded.match_method, webp_rel_path = excluded.webp_rel_path, width = excluded.width,
  height = excluded.height, updated_at = now()
where corpus.visual_assets.subject = excluded.subject
"""

EMBED_MATCH_SQL = """/* visual_assets:embed_match */
select m.chunk_id, cm.book from corpus.match_chunks($1::extensions.halfvec, 1, $2::uuid) m
join corpus.chunk_meta cm on cm.chunk_id = m.chunk_id
"""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--manifest", type=Path)
    p.add_argument("--assets-root", type=Path)
    p.add_argument("--subject", choices=sorted(VA.SUBJECT_SLUGS))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--embed-fallback", action="store_true", help="байланбағандарды эмбеддингпен (ақылы, әдепкіде өшік)")
    p.add_argument("--max-usd", type=float, default=0.0, help="--embed-fallback үшін қатаң шек")
    p.add_argument("--apply-ddl", action="store_true", help="тек corpus.visual_assets DDL-ін қолдану")
    args = p.parse_args(argv)
    if not args.apply_ddl and not (args.manifest and args.assets_root and args.subject):
        p.error("--manifest, --assets-root және --subject керек (не тек --apply-ddl)")
    return args


def build_assets(records: list[dict], subject: str, assets_root: Path) -> tuple[list[VA.Asset], Counter]:
    stats: Counter = Counter(total=len(records))
    assets: list[VA.Asset] = []
    for record in records:
        asset, reason = VA.build_asset(record, subject, assets_root)
        stats[reason if asset is None else "disk_verified"] += 1
        if asset is not None:
            assets.append(asset)
    return assets, stats


PARAGRAPH_CORRUPT_SHARE = 0.5   # бір кітаптағы суреттердің > 50%-ында бірдей § — манифест қатесі (kazakh5: §53)
PARAGRAPH_CORRUPT_MIN_IMAGES = 4


def corrupt_paragraph_books(assets: list[VA.Asset]) -> set[str]:
    """Манифесттегі § белгісі сенімсіз кітаптар (stem): бір белгі суреттердің жартысынан көбінде қайталанады."""
    labels: dict[str, list[str | None]] = defaultdict(list)
    for asset in assets:
        labels[asset.book].append(asset.paragraph)
    broken: set[str] = set()
    for book, values in labels.items():
        top = Counter(v for v in values if v).most_common(1)
        if len(values) >= PARAGRAPH_CORRUPT_MIN_IMAGES and top and top[0][1] > PARAGRAPH_CORRUPT_SHARE * len(values):
            broken.add(book)
    return broken


def link_assets(
    assets: list[VA.Asset], chunk_rows: list, stats: Counter, books: list[str] | None = None
) -> set[str]:
    """Тек сол пәннің кітаптары (BOOKS_SQL) мен чанктары (CHUNKS_SQL) келеді, екеуі де slug бойынша.
    Кітап атауы corpus.textbooks-тан: чанкы әлі жоқ кітап та дұрыс атымен жазылады (кейін қайта байланады).
    § белгісі бүлінген кітапта § сүзгісі қолданылмайды (бүкіл кітап бойынша байланады). Байланған суреттің
    paragraph пен chapter мәні сол чанктың corpus.chunk_meta жолынан алынады. Қайтарады: бүлінген кітаптар."""
    by_book: dict[str, list[VA.Chunk]] = defaultdict(list)
    by_id: dict[str, VA.Chunk] = {}
    for order, row in enumerate(chunk_rows):
        chunk = VA.make_chunk(row["chunk_id"], row["book"], row["paragraph_no"], order, row["content"],
                              row.get("chapter"))
        by_book[row["book"]].append(chunk)
        by_id[chunk.chunk_id] = chunk
    broken = corrupt_paragraph_books(assets)
    known = list(dict.fromkeys([*(books or []), *by_book]))
    for asset in assets:
        if asset.book in broken:
            asset.paragraph = None
            stats["paragraph_ignored"] += 1
        db_book = VA.resolve_book(asset.book, known)
        if db_book is None:
            stats["book_not_in_corpus"] += 1
        else:
            asset.book = db_book
            if db_book not in by_book:
                stats["book_without_chunks"] += 1
        asset.chunk_id, asset.match_method = VA.link(asset, by_book.get(db_book or "", []))
        matched = by_id.get(asset.chunk_id or "")
        if matched is not None:
            asset.paragraph = matched.paragraph or asset.paragraph
            asset.chapter = matched.chapter or asset.chapter
        stats[{"anchor_exact": "linked_anchor", "entity_overlap": "linked_overlap"}.get(asset.match_method or "",
                                                                                       "unlinked")] += 1
    return broken


def embed_estimate(assets: list[VA.Asset]) -> tuple[int, float]:
    chars = sum(len(embed_text(a)) for a in assets)
    tokens = math.ceil(chars / CHARS_PER_TOKEN)
    return tokens, tokens / 1_000_000 * EMBED_USD_PER_1M


def embed_text(asset: VA.Asset) -> str:
    return " | ".join(filter(None, [asset.title, ", ".join(asset.entities), asset.md_anchor or ""]))


async def embed_fallback(pool, assets: list[VA.Asset], subject: str, max_usd: float, stats: Counter) -> None:
    unlinked = [a for a in assets if a.chunk_id is None]
    tokens, usd = embed_estimate(unlinked)
    print(json.dumps({"embed_fallback": {"rows": len(unlinked), "est_tokens": tokens, "est_usd": round(usd, 4),
                                         "max_usd": max_usd}}))
    if not unlinked or usd > max_usd:
        print("embed fallback skipped: estimate exceeds --max-usd" if unlinked else "embed fallback: nothing to do")
        return
    from app.llm_gateway import get_gateway
    from app.tutor.db import vector_literal

    subject_id = await rag_db.subject_id_for(pool, VA.SUBJECT_SLUGS[subject])
    vectors = await get_gateway().embed([embed_text(a) for a in unlinked], model_key="corpus")
    for asset, vector in zip(unlinked, vectors):
        row = await pool.fetchrow(EMBED_MATCH_SQL, vector_literal(list(vector)), subject_id)
        if row is not None and row["book"] == asset.book:
            asset.chunk_id, asset.match_method = row["chunk_id"], "embedding"
            stats["unlinked"] -= 1
            stats["linked_embedding"] += 1


async def upsert(pool, assets: list[VA.Asset]) -> int:
    written = 0
    async with pool.acquire() as conn:
        for start in range(0, len(assets), BATCH_SIZE):
            batch = assets[start:start + BATCH_SIZE]
            async with conn.transaction():
                await conn.executemany(UPSERT_SQL, [a.row() for a in batch])
            written += len(batch)
    return written


async def run(args: argparse.Namespace) -> int:
    try:
        from dotenv import load_dotenv

        load_dotenv(ROOT / "backend" / ".env")
    except ImportError:
        pass
    dsn = rag_db.configured_dsn()
    if not dsn or "supabase" in rag_db.describe(dsn).lower():
        print("RAG_DATABASE_URL (Contabo) is not set or points to Supabase: refusing", file=sys.stderr)
        return 2
    assets: list[VA.Asset] = []
    stats: Counter = Counter()
    if not args.apply_ddl:
        assets, stats = build_assets(VA.load_manifest(args.manifest), args.subject, args.assets_root.resolve())
    pool = await rag_db.create_pool(dsn, max_size=2)
    try:
        if args.apply_ddl:
            await pool.execute(DDL_PATH.read_text(encoding="utf-8"))
            print(f"DDL applied on {rag_db.describe(dsn)}: corpus.visual_assets")
            return 0
        slug = VA.SUBJECT_SLUGS[args.subject]
        books = [r["book"] for r in await pool.fetch(BOOKS_SQL, slug)]
        rows = await pool.fetch(CHUNKS_SQL, slug)
        stats["corpus_chunks"] = len(rows)
        stats["paragraph_ignored_books"] = sorted(link_assets(assets, rows, stats, books))
        if args.embed_fallback:
            await embed_fallback(pool, assets, args.subject, args.max_usd, stats)
        if not args.dry_run:
            if await pool.fetchval("select to_regclass('corpus.visual_assets')") is None:
                print("corpus.visual_assets is missing: run --apply-ddl first", file=sys.stderr)
                return 2
            stats["upserted"] = await upsert(pool, assets)
    finally:
        await pool.close()
    keys = ["total", "disk_verified", "missing_webp", "subject_mismatch", "invalid", "book_not_in_corpus",
            "book_without_chunks", "paragraph_ignored", "paragraph_ignored_books", "corpus_chunks", "linked_anchor", "linked_overlap", "linked_embedding", "unlinked", "upserted"]
    report = {k: stats.get(k, 0) for k in keys}
    report.update(subject=args.subject, dry_run=args.dry_run)
    print(json.dumps(report, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
