"""Пән пакеттерінің тізілімі (docs/GAP_CORE_SPEC_KK.md §2).

`registry.for_subject(slug)` — пәннің пакеті; белгісіз пән — `GenericDomainPack` (тарих емес).
`SubjectSlugs` — диалогтың `subject_id`-ін slug-қа айналдыратын процесс кэші. Ол сервис іске қосылғанда (`warm`)
бір рет жүктеледі, сондықтан оқу қадамына жаңа SQL қосылмайды. Кэш әлі жүктелмесе, корпустың әдепкі пәні
(`rag_db.DEFAULT_SUBJECT_SLUG`) алынады — `_corpus_subject`-тің бұрынғы әдепкісімен бірдей.
"""

from __future__ import annotations

import logging
from typing import Any

from ... import rag_db
from ..contracts import DomainPack
from .generic import GENERIC, GenericDomainPack
from .history import HISTORY, HistoryDomainPack

logger = logging.getLogger("bilim.tutor")

SUBJECT_SLUGS_SQL = "/* tutor:domain_subjects */ select id::text as id, slug from corpus.subjects"


class DomainRegistry:
    def __init__(self, packs: tuple[DomainPack, ...]) -> None:
        self._by_slug: dict[str, DomainPack] = {slug: p for p in packs for slug in p.subject_slugs}

    def for_subject(self, slug: str | None) -> DomainPack:
        return self._by_slug.get(slug or "", GENERIC)

    def default(self) -> DomainPack:
        """Пәні белгісіз диалог (D93): корпустың әдепкі пәні."""
        return self.for_subject(rag_db.DEFAULT_SUBJECT_SLUG)


registry = DomainRegistry((HISTORY,))


class SubjectSlugs:
    """subject_id → slug. `load` сәтсіз болса, ескерту жазылады да, тьютор әдепкі пакетпен жалғасады."""

    def __init__(self) -> None:
        self._slugs: dict[str, str] | None = None

    @property
    def ready(self) -> bool:
        return self._slugs is not None

    async def load(self, rag: Any) -> None:
        try:
            rows = await rag.fetch(SUBJECT_SLUGS_SQL)
            self._slugs = {str(r["id"]): str(r["slug"]) for r in rows}
        except Exception as exc:  # noqa: BLE001 — пакет кэші міндетті емес
            logger.warning("tutor subject slugs were not loaded: %s", type(exc).__name__)

    def pack_for(self, subject_id: str | None) -> tuple[DomainPack, str]:
        """(пакет, қайдан анықталды): `slug` — кэштен; `default` — пән белгісіз не кэш әлі жоқ."""
        if subject_id is None or self._slugs is None:
            return registry.default(), "default"
        return registry.for_subject(self._slugs.get(str(subject_id))), "slug"


__all__ = [
    "DomainRegistry", "GENERIC", "GenericDomainPack", "HISTORY", "HistoryDomainPack", "SubjectSlugs", "registry",
]
