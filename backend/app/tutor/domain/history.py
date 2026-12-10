"""Тарих пакеті: Қазақстан тарихы мен дүниежүзі тарихы (docs/GAP_CORE_SPEC_KK.md §2).

Мұнда бұрын `service.py`-да ядро ішінде тұрған тарихқа тән ережелер: алғышарт сүзгісі (жер/ұйым түйіні алғышарт
емес, хронология, анахронизм), уақыт белгісі және байланыс сұрағындағы түйін басымдығы (тұлға/оқиға > жер).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from ..retrieval import _expand_term
from .generic import hub_and_grade_ok, relation_query

if TYPE_CHECKING:
    from ..retrieval import NodeInfo

# Red-team H4: textbook_order алғышарттары тексерілмеген (11 012 байланыс, 0 curated). 5/6А-сценарийдің «алғышарт
# тақырыбы» детерминистік сүзгіден өтеді: жер/ұйым түйіні, мега-хаб (≥ 50 түйіннің алғышарты), тым төмен сынып
# және хронологиясы кейін келетін тұлға/оқиға алынбайды. Ешқайсысы қалмаса — 5 → 4 (бөтен тақырыпқа бұрылмайды).
PREREQ_EXCLUDED_TYPES = frozenset({"location", "organization"})
TIMELINE_TYPES = frozenset({"person", "historical_event", "period"})
ANACHRONISM_YEARS = 50
_YEAR_ANCHOR_RE = re.compile(r"(?<!\d)(1[0-9]{3}|20[0-2][0-9])(?!\d)")
_CENTURY_RE = re.compile(r"(?<![A-Za-zА-Яа-я])([IVXІ]{1,6})\s*(?:ғасыр|ғ\.|век|в\.)", re.IGNORECASE)
_ROMAN = {"I": 1, "V": 5, "X": 10}

# Байланыс сұрағындағы басымдық (аз — негізгі): «Абылай ханның Ресеймен байланысы» — Абылай хан негізгі, Ресей жұп.
TARGET_RANK = {
    "person": 0, "historical_event": 0, "period": 0,
    "concept": 1, "term": 1,
    "artifact": 2,
    "organization": 3, "location": 3,
}
DEFAULT_RANK = 2

# Сурет пен мәтіннің қарама-қарсы полюстері: «Сыртқы саясат» суреті «ішкі саясат» туралы жауапқа қосылмайды.
_POLES: tuple[tuple[str, str], ...] = (("сыртқы", "ішкі"), ("внешн", "внутрен"), ("foreign", "domestic"))
# Phase C (Phase B edge case #1): «Абылай ханның Ресеймен байланысы» — «сыртқы» сөзі жоқ, бірақ шет мемлекетпен
# байланыс сұрағы сыртқы саясат контексі. Мемлекет атауы сөз басында (жалғауымен: «Ресеймен», «Қытайға»).
_FOREIGN_STATES_RE = re.compile(
    r"(?<![^\W\d_])(?:ресей|росси|орыс|патшалы|цин|қытай|китай|жоңғар|жонгар|джунгар|хиуа|хива|бұхар|бухар|"
    r"қоқан|кокан|осман|иран|парсы|персия|моңғол|монгол|англи|британ|франци|герман|жапон|япони|russia|china|qing)",
    re.IGNORECASE,
)
_FOREIGN_RELATION_RE = re.compile(r"қарым-қатынас|дипломат|елшілі|елші|внешнеполит|посольств|посол\b", re.IGNORECASE)
_INNER_RE = re.compile(r"ішкі|внутрен|domestic", re.IGNORECASE)
_OUTER_RE = re.compile(r"сыртқы|внешн|foreign", re.IGNORECASE)
_INNER_CODES = {"ішкі": "POLARITY:ішкі/сыртқы", "внутрен": "POLARITY:внутрен/внешн",
                "domestic": "POLARITY:domestic/foreign"}


def external_context(context: str) -> bool:
    """Сұрау шет мемлекетпен байланыс не дипломатия туралы ма (сөзбе-сөз «сыртқы» болмаса да)."""
    if _FOREIGN_RELATION_RE.search(context):
        return True
    return bool(_FOREIGN_STATES_RE.search(context)) and relation_query(context)


def _roman(value: str) -> int:
    digits = [_ROMAN.get(ch, 0) for ch in value.upper().replace("І", "I")]
    total = 0
    for i, digit in enumerate(digits):
        total += -digit if i + 1 < len(digits) and digit < digits[i + 1] else digit
    return total


def time_anchor(description: str) -> int | None:
    """Сипаттамадағы ең ерте уақыт белгісі: жыл («1730») не ғасыр («XVIII ғасыр» → 1700). Жоқ болса — None."""
    text = description or ""
    years = [int(y) for y in _YEAR_ANCHOR_RE.findall(text)]
    years += [(c - 1) * 100 for c in (_roman(m) for m in _CENTURY_RE.findall(text)) if 1 <= c <= 21]
    return min(years) if years else None


def prereq_eligible(focal: NodeInfo, prereq: NodeInfo, fanout: int = 0) -> bool:
    """Red-team H4: алғышарт ретінде оқушыға түсіндіруге жарай ма (LLM-сіз, тек түйін деректерімен)."""
    if prereq.entity_type in PREREQ_EXCLUDED_TYPES or not hub_and_grade_ok(focal, prereq, fanout):
        return False
    if focal.entity_type in TIMELINE_TYPES and prereq.entity_type in TIMELINE_TYPES:
        if (focal.order_key is not None and prereq.order_key is not None and prereq.order_key > focal.order_key):
            return False
        focal_year, prereq_year = time_anchor(focal.description), time_anchor(prereq.description)
        if focal_year is not None and prereq_year is not None and prereq_year - focal_year > ANACHRONISM_YEARS:
            return False   # «Ш. Уәлиханов (XIX ғ.)» → «Абылай хан (XVIII ғ.)» алғышарты емес
    return True


class HistoryDomainPack:
    key = "history"
    subject_slugs = frozenset({"history", "world_history"})
    visual_key: str | None = None   # екі пәнде әртүрлі: кілт slug-тан (visual_assets.SUBJECT_BY_SLUG)
    clarifying_visual_types = frozenset({"map", "diagram", "portrait", "artifact", "table"})
    allow_code_blocks = False
    # OOD F1/F3: мақсат атауының өзегі бола алмайтын тарихи жалпы сөздер мен атақтар (жалғаулы түрлері де,
    # targets.stop_words): «Қасым ханның қасқа жолы» → «ханның» емес, «Қоқан хандығы» → «қоқан».
    generic_words = frozenset({"шайқас", "соғыс", "көтеріліс", "хандық", "империя", "заң", "заңдар", "саясат"})
    title_words = frozenset({"хан", "сұлтан", "батыр", "би", "қаған", "патша", "төре"})

    def target_rank(self, entity_type: str) -> int:
        return TARGET_RANK.get(entity_type, DEFAULT_RANK)

    def is_relation_query(self, text: str) -> bool:
        return relation_query(text)

    def prereq_eligible(self, focal: NodeInfo, prereq: NodeInfo, fanout: int = 0) -> bool:
        return prereq_eligible(focal, prereq, fanout)

    def time_anchor(self, description: str) -> int | None:
        return time_anchor(description)

    def expand_term(self, term: str) -> list[str]:
        return _expand_term(term)   # «1465-1466» → «1465», «1466»

    def visual_conflict(self, title: str, context_texts: Sequence[str]) -> str | None:
        own = (title or "").lower()
        context = " ".join(context_texts).lower()
        for left, right in _POLES:
            for pole, opposite in ((left, right), (right, left)):
                if pole in own and opposite not in own and opposite in context and pole not in context:
                    return f"POLARITY:{pole}/{opposite}"
        # «ішкі саясат» суреті шет мемлекетпен байланыс сұрағына (сөзбе-сөз «сыртқы»-сыз) қосылмайды.
        inner = _INNER_RE.search(own)
        if inner and not _OUTER_RE.search(own) and not _INNER_RE.search(context) and external_context(context):
            return _INNER_CODES[inner.group(0).lower()]
        return None

    def preserve_spans(self, text: str) -> list[tuple[int, int]]:
        return []


HISTORY = HistoryDomainPack()
