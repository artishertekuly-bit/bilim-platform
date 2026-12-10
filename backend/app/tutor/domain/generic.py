"""Пәнге тәуелсіз әдепкі пакет және пакеттерге ортақ тіл ережелері (docs/GAP_CORE_SPEC_KK.md §2).

`GenericDomainPack` — пәні белгілі, бірақ өз пакеті жоқ пән: түйін типтері тең, хронология жоқ, тек мега-хаб пен
тым төмен сынып алғышарт болмайды. Тарих ешқашан әмбебап әдепкі емес.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from ..aliases import fold_text

if TYPE_CHECKING:
    from ..retrieval import NodeInfo

PREREQ_HUB_FANOUT = 50   # ≥ 50 түйіннің алғышарты — мега-хаб, түсіндіруге жарамайды (red-team H4)
PREREQ_GRADE_GAP = 2

# Байланыс не салыстыру сұрағы (тілге қатысты, пәнге емес): «Абылай ханның Ресеймен байланысы»,
# «Бұланты мен Аңырақай», «X пен Y-тің айырмашылығы», «связь …», «compare …».
_RELATION_WORDS = (
    "байланыс", "салыстыр", "айырма", "ұқсас", "арасында", "қатынас", "ықпал",
    "связ", "отношени", "сравн", "разниц", "отлич", "сходств", "между",
    "relation", "connect", "compare", "comparison", "difference", "between", "versus",
)
_RELATION_FOLDED = tuple(fold_text(w) for w in _RELATION_WORDS)
# Бөлек тұрған жалғаулық екі сөздің арасында: «Бұланты мен Аңырақай». Сөйлем басындағы «Мен» (есімдік) саналмайды.
_CONNECTOR_RE = re.compile(r"(?<=[^\W\d_])\s+(?:мен|бен|пен|және|vs\.?)\s+(?=[^\W\d_])", re.IGNORECASE)


def relation_query(text: str) -> bool:
    low = " ".join((text or "").lower().split())
    if not low:
        return False
    if any(w in low for w in _RELATION_WORDS) or _CONNECTOR_RE.search(low):
        return True
    folded = fold_text(low)
    return any(w in folded for w in _RELATION_FOLDED)


def hub_and_grade_ok(focal: NodeInfo, prereq: NodeInfo, fanout: int) -> bool:
    """Кез келген пәнге ортақ сүзгі: мега-хаб емес, сыныбы фокустан тым төмен емес."""
    if fanout >= PREREQ_HUB_FANOUT:
        return False
    return not (focal.grade is not None and prereq.grade is not None and prereq.grade < focal.grade - PREREQ_GRADE_GAP)


class GenericDomainPack:
    key = "generic"
    subject_slugs: frozenset[str] = frozenset()
    visual_key: str | None = None
    clarifying_visual_types: frozenset[str] = frozenset({"diagram", "table", "chart", "map"})
    allow_code_blocks = False

    def target_rank(self, entity_type: str) -> int:
        return 1   # тең: тегердің реті сақталады

    def is_relation_query(self, text: str) -> bool:
        return relation_query(text)

    def prereq_eligible(self, focal: NodeInfo, prereq: NodeInfo, fanout: int = 0) -> bool:
        return hub_and_grade_ok(focal, prereq, fanout)

    def time_anchor(self, description: str) -> int | None:
        return None

    def expand_term(self, term: str) -> list[str]:
        return [term]

    def visual_conflict(self, title: str, context_texts: Sequence[str]) -> str | None:
        return None

    def preserve_spans(self, text: str) -> list[tuple[int, int]]:
        return []


GENERIC = GenericDomainPack()
