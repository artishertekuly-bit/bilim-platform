"""География пакеті (docs/GAP_CORE_SPEC_KK.md §2, Phase C).

Тарихтан айырмасы: жер (location/region/natural_object) — негізгі мақсат және алғышарт бола алады; хронология
сүзгісі жоқ; «100–200 м», «-40°C» сияқты аралық пен өлшем бөлінбейді (жыл аралығы емес).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from .generic import hub_and_grade_ok, relation_query

if TYPE_CHECKING:
    from ..retrieval import NodeInfo

TARGET_RANK = {
    "location": 0, "region": 0, "natural_object": 0,
    "concept": 1, "term": 1, "process": 1,
    "organization": 2, "historical_event": 2, "artifact": 2,
    "person": 3,
}
DEFAULT_RANK = 2


class GeographyDomainPack:
    key = "geography"
    subject_slugs = frozenset({"geography"})
    visual_key: str | None = None   # visual_assets.SUBJECT_BY_SLUG["geography"]
    clarifying_visual_types = frozenset({"map", "chart", "diagram", "table"})
    allow_code_blocks = False

    def target_rank(self, entity_type: str) -> int:
        return TARGET_RANK.get(entity_type, DEFAULT_RANK)

    def is_relation_query(self, text: str) -> bool:
        return relation_query(text)

    def prereq_eligible(self, focal: NodeInfo, prereq: NodeInfo, fanout: int = 0) -> bool:
        # Жер алғышарттан алынбайды; тек мега-хаб пен тым төмен сынып (пәнге ортақ сүзгі). Хронология жоқ.
        return hub_and_grade_ok(focal, prereq, fanout)

    def time_anchor(self, description: str) -> int | None:
        return None

    def expand_term(self, term: str) -> list[str]:
        return [term]   # «100–200 м», «-40°C» — бүтін күйінде

    def visual_conflict(self, title: str, context_texts: Sequence[str]) -> str | None:
        return None

    def preserve_spans(self, text: str) -> list[tuple[int, int]]:
        return []


GEOGRAPHY = GeographyDomainPack()
