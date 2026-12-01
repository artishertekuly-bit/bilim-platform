"""D103: a subject's name in the request language.

Source of truth: Supabase `corpus.subjects` (a view over `public.subjects` with `name_kk`, `name_ru`, `name_en`).
The RAG database keeps its own copy of the subjects table for joins, so a title read there is replaced from
Supabase by id. Any error (for example `name_en` not migrated yet) keeps the titles as they were: names are
cosmetic and must never break a list.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

logger = logging.getLogger("bilim.subject_names")

NAMES_SQL = (
    "/* subjects:names */ select id::text as id, name_kk, name_ru, name_en "
    "from corpus.subjects where id = any($1::uuid[])"
)


def pick_name(row: Mapping[str, Any], lang: str) -> str:
    """`name_ru` / `name_en` for ru / en when filled, otherwise the Kazakh name."""
    if lang == "ru" and row.get("name_ru"):
        return str(row["name_ru"])
    if lang == "en" and row.get("name_en"):
        return str(row["name_en"])
    return str(row.get("name_kk") or "")


async def subject_titles(db: Any, ids: Iterable[str | None], lang: str) -> dict[str, str]:
    """{subject_id: name in `lang`} read from Supabase; {} when the names can't be read."""
    wanted = sorted({str(subject_id) for subject_id in ids if subject_id})
    if not wanted:
        return {}
    try:
        rows = await db.fetch(NAMES_SQL, wanted)
    except Exception:  # noqa: BLE001 — a cosmetic lookup must not fail the request
        logger.warning("subject names unavailable; keeping stored titles", exc_info=True)
        return {}
    titles: dict[str, str] = {}
    for row in rows or []:
        try:
            name = pick_name(row, lang)
            subject_id = str(row["id"])
        except (KeyError, TypeError):
            continue
        if name:
            titles[subject_id] = name
    return titles
