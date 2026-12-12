"""Пән пакеттерінің тізілімі (docs/GAP_CORE_SPEC_KK.md §2).

`registry.for_subject(slug)` — пәннің пакеті; белгісіз пән — `GenericDomainPack` (тарих емес).
`SubjectSlugs` — диалогтың `subject_id`-ін slug-қа айналдыратын процесс кэші. Ол сервис іске қосылғанда (`warm`)
бір рет жүктеледі, сондықтан оқу қадамына жаңа SQL қосылмайды. Кэш әлі жүктелмесе, корпустың әдепкі пәні
(`rag_db.DEFAULT_SUBJECT_SLUG`) алынады — `_corpus_subject`-тің бұрынғы әдепкісімен бірдей.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import Any

from ... import rag_db
from ..contracts import DomainPack
from .generic import GENERIC, GenericDomainPack
from .geography import GEOGRAPHY, GeographyDomainPack
from .history import HISTORY, HistoryDomainPack
from .informatics import INFORMATICS, InformaticsDomainPack

logger = logging.getLogger("bilim.tutor")

# Phase C: пәннің кітаптары да (CANDIDATES/ALIAS_PAGE-ті `n.book = any(...)`-пен шектеу үшін) — сол бір warm сұрауында.
SUBJECT_SLUGS_SQL = """/* tutor:domain_subjects */
select s.id::text as id, s.slug,
       coalesce(array_agg(distinct t.book) filter (where t.book is not null), '{}'::text[]) as books
from corpus.subjects s left join corpus.textbooks t on t.subject_id = s.id
group by s.id, s.slug"""


class DomainRegistry:
    def __init__(self, packs: tuple[DomainPack, ...]) -> None:
        self._by_slug: dict[str, DomainPack] = {slug: p for p in packs for slug in p.subject_slugs}

    def for_subject(self, slug: str | None) -> DomainPack:
        return self._by_slug.get(slug or "", GENERIC)

    def default(self) -> DomainPack:
        """Пәні белгісіз диалог (D93): корпустың әдепкі пәні."""
        return self.for_subject(rag_db.DEFAULT_SUBJECT_SLUG)


registry = DomainRegistry((HISTORY, GEOGRAPHY, INFORMATICS))


def _books(row: Any) -> tuple[str, ...]:
    try:
        value = row["books"]
    except (KeyError, IndexError):
        return ()
    return tuple(sorted({str(b) for b in value or () if b}))


class SubjectSlugs:
    """subject_id → (slug, кітаптар). `load` сәтсіз болса, ескерту жазылады да, тьютор әдепкі пакетпен жалғасады."""

    def __init__(self) -> None:
        self._slugs: dict[str, str] | None = None
        self._books: dict[str, tuple[str, ...]] = {}

    @property
    def ready(self) -> bool:
        return self._slugs is not None

    async def load(self, rag: Any) -> None:
        try:
            rows = await rag.fetch(SUBJECT_SLUGS_SQL)
            self._slugs = {str(r["id"]): str(r["slug"]) for r in rows}
            self._books = {str(r["id"]): _books(r) for r in rows}
        except Exception as exc:  # noqa: BLE001 — пакет кэші міндетті емес
            logger.warning("tutor subject slugs were not loaded: %s", type(exc).__name__)

    def slug_for(self, subject_id: str | None) -> str | None:
        """Диалогтың пәні; пән белгісіз не кэш әлі жоқ — корпустың әдепкі пәні."""
        if subject_id is None or self._slugs is None:
            return rag_db.DEFAULT_SUBJECT_SLUG
        return self._slugs.get(str(subject_id))

    def books_for(self, subject_id: str | None) -> tuple[str, ...]:
        """Пәннің кітаптары; белгісіз болса — бос (SQL шектелмейді: бұрынғы мінез-құлық)."""
        if subject_id is None:
            return ()
        return self._books.get(str(subject_id), ())

    def with_books(self, books: Collection[str]) -> tuple[str, ...]:
        """Осы кітаптардың кемінде бірі бар пәндер (оқуға жарайтын түйіні бар пәндер: routing.py)."""
        return tuple(sorted(s for s, own in self._books.items() if not set(own).isdisjoint(books)))

    def pack_for(self, subject_id: str | None) -> tuple[DomainPack, str]:
        """(пакет, қайдан анықталды): `slug` — кэштен; `default` — пән белгісіз не кэш әлі жоқ."""
        if subject_id is None or self._slugs is None:
            return registry.default(), "default"
        return registry.for_subject(self._slugs.get(str(subject_id))), "slug"


__all__ = [
    "DomainRegistry", "GENERIC", "GEOGRAPHY", "GenericDomainPack", "GeographyDomainPack", "HISTORY",
    "HistoryDomainPack", "INFORMATICS", "InformaticsDomainPack", "SubjectSlugs", "registry",
]
