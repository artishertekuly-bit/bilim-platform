"""Tutor түйіндерін құру/жаңарту (офлайн, бір рет және жаңа кітап индекстелгенде; personarag §2.1).

    python -m app.tutor.build_nodes --dry-run                   # тек санақ (әдепкі пән: history)
    python -m app.tutor.build_nodes                             # tutor схемасына жазу
    python -m app.tutor.build_nodes --subject world_history     # басқа пән: тек соның түйіндері өзгереді

`tutor_svc` рөлімен (`TUTOR_DATABASE_URL`) іске қосылады. LLM шақырылмайды. Корпус (chunk_meta, entity-лер,
байланыстар) `RAG_DATABASE_URL` берілсе — RAG базасынан оқылады, tutor кестелері әрқашан Supabase-ке жазылады.
Қайта құрғанда `node_id` сақталады (пән ішіндегі `norm_key` бойынша upsert), сондықтан оқушы ағаштары бұзылмайды:
бұл құрылымда жоқ болып қалған түйін өшірілмей, `is_learnable = false` болады. Бір іске қосу бір пәнді ғана
жаңартады: басқа пәннің түйіндері, атаулары мен алғышарттары өзгермейді.

Жаңа пәннің кітаптары алдымен Supabase-тегі `corpus.textbooks`-та болуы керек (`tutor_nodes.book` FK-сы).
Жаңа пән диалогқа бірден шығады, сондықтан оны хабарламаны пәнге бағыттайтын код (routing.py) deploy болғаннан
кейін ғана құру керек.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from .. import rag_db
from .db import create_pool
from .nodes import ChunkPosition, Entity, build_drafts, summary, textbook_prerequisites

BACKEND_DIR = Path(__file__).resolve().parents[2]


async def load_inputs(conn, subject_id: str) -> tuple[list[Entity], dict[str, ChunkPosition], list[tuple[str, str, float]]]:
    """Бір пәннің корпусы (RAG базасы, `*_all` көріністері): entity атаулары пәндер арасында қайталанады."""
    positions_rows = await conn.fetch(
        """
        select m.chunk_id, m.book, t.grade::int as grade, m.paragraph_no, m.topic_id,
               row_number() over (
                 order by t.grade, m.book, split_part(m.paragraph_no, '–', 1)::int, m.paragraph_no,
                          m.order_in_paragraph
               )::int as rank
        from corpus.chunk_meta m
        join corpus.textbooks t on t.book = m.book
        where t.subject_id = $1::uuid and m.paragraph_no is not null and not m.is_back_matter
        """,
        subject_id,
    )
    positions = {
        r["chunk_id"]: ChunkPosition(r["chunk_id"], r["book"], r["grade"], r["paragraph_no"], r["topic_id"], r["rank"])
        for r in positions_rows
    }
    link_rows = await conn.fetch(
        "select entity, chunk_id from corpus.entity_chunk_links_all where subject_id = $1::uuid", subject_id)
    links: dict[str, list[str]] = {}
    for r in link_rows:
        links.setdefault(r["entity"], []).append(r["chunk_id"])
    entity_rows = await conn.fetch(
        "select entity, entity_type, description from corpus.entities_all where subject_id = $1::uuid", subject_id)
    entities = [
        Entity(r["entity"], r["entity_type"], r["description"] or "", tuple(links.get(r["entity"], ())))
        for r in entity_rows
    ]
    edge_rows = await conn.fetch(
        "select src, tgt, weight from corpus.entity_edges_all where subject_id = $1::uuid", subject_id)
    edges = [(r["src"], r["tgt"], float(r["weight"] or 0.0)) for r in edge_rows]
    return entities, positions, edges


async def write(conn, subject_id: str, drafts, prerequisites) -> dict[str, int]:
    """Бір пәннің түйіндері, атаулары және `textbook_order` алғышарттары бір транзакцияда."""
    async with conn.transaction():
        rows = [
            (subject_id, d.norm_key, d.canonical_name, d.entity_type, d.entity_ids, d.book, d.grade, d.paragraph_no,
             d.topic_id, d.order_key, d.description, d.is_learnable)
            for d in drafts
        ]
        await conn.executemany(
            """
            insert into tutor.tutor_nodes
              (subject_id, norm_key, canonical_name, entity_type, lightrag_entity_ids, book, grade, paragraph_no,
               topic_id, order_key, description, is_learnable)
            values ($1::uuid, $2, $3, $4, $5::text[], $6, $7::smallint, $8, $9, $10, $11, $12)
            on conflict (subject_id, norm_key) do update set
              canonical_name = excluded.canonical_name, entity_type = excluded.entity_type,
              lightrag_entity_ids = excluded.lightrag_entity_ids, book = excluded.book, grade = excluded.grade,
              paragraph_no = excluded.paragraph_no, topic_id = excluded.topic_id, order_key = excluded.order_key,
              description = excluded.description, is_learnable = excluded.is_learnable, built_at = now()
            """,
            rows,
        )
        keys = [d.norm_key for d in drafts]
        retired = await conn.fetchval(
            """
            with r as (
              update tutor.tutor_nodes set is_learnable = false, built_at = now()
              where subject_id = $1::uuid and is_learnable and not (norm_key = any($2::text[])) returning 1
            ) select count(*)::int from r
            """,
            subject_id, keys,
        )
        id_rows = await conn.fetch(
            "select node_id, norm_key from tutor.tutor_nodes where subject_id = $1::uuid", subject_id)
        node_id = {r["norm_key"]: r["node_id"] for r in id_rows}

        await conn.execute(
            "delete from tutor.tutor_node_aliases a using tutor.tutor_nodes n "
            "where n.node_id = a.node_id and n.subject_id = $1::uuid", subject_id)
        alias_rows = [(alias, node_id[d.norm_key]) for d in drafts for alias in sorted(d.aliases) if alias]
        await conn.executemany(
            "insert into tutor.tutor_node_aliases (alias, node_id) values ($1, $2) on conflict do nothing",
            alias_rows,
        )

        await conn.execute(
            "delete from tutor.tutor_prerequisites p using tutor.tutor_nodes n "
            "where n.node_id = p.node_id and n.subject_id = $1::uuid and p.source = 'textbook_order'", subject_id)
        prereq_rows = [(node_id[node], node_id[prereq]) for node, prereq in prerequisites]
        await conn.executemany(
            """
            insert into tutor.tutor_prerequisites (node_id, prerequisite_node_id, source)
            values ($1, $2, 'textbook_order') on conflict (node_id, prerequisite_node_id) do nothing
            """,
            prereq_rows,
        )
    return {"retired": int(retired or 0), "aliases": len(alias_rows)}


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="жазбай, тек санақты шығару")
    parser.add_argument("--subject", default=rag_db.DEFAULT_SUBJECT_SLUG, metavar="SLUG",
                        help="corpus.subjects.slug (әдепкі: %(default)s); тек осы пәннің түйіндері өзгереді")
    args = parser.parse_args(argv)

    load_dotenv(BACKEND_DIR / ".env")
    pool = await create_pool(os.getenv("TUTOR_DATABASE_URL"), max_size=2)
    try:
        rag = await rag_db.get_pool()
        async with pool.acquire() as conn:
            subject_id = await rag_db.subject_id_for(rag or conn, args.subject)
            if subject_id is None:
                raise SystemExit(f"corpus.subjects-те '{args.subject}' жоқ")
            entities, positions, edges = await load_inputs(rag or conn, subject_id)
            if not positions:   # бос корпуспен жазу пәннің барлық түйінін is_learnable = false қылар еді
                raise SystemExit(f"'{args.subject}' пәнінің индекстелген оқулығы жоқ")
            drafts = build_drafts(entities, positions)
            prerequisites = textbook_prerequisites(drafts, edges)
            stats = {"subject": args.subject, "entities": len(entities), "chunks_with_position": len(positions),
                     "edges": len(edges), **summary(drafts, prerequisites)}
            if not args.dry_run:
                stats.update(await write(conn, subject_id, drafts, prerequisites))
            print(json.dumps(stats, ensure_ascii=False, indent=2))
    finally:
        await pool.close()
        await rag_db.close_pool()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(asyncio.run(main()))
