"""Информатика пакеті (docs/GAP_CORE_SPEC_KK.md §2, Phase C).

Ұғым/термин/функция — негізгі мақсат; код блогына рұқсат; шығыс сүзгісі (`ReplyFilter`) кодты, Excel формуласын
(`=СУММ(A1:A5)`), HTML/CSS тегін (`<div style="…">`) және JS/Python операторларын (`x**2`, `&&`, `__init__`)
өзгертпейді. Ішкі маршрут тегі `<route>` қорғалмайды: ол бәрібір алынады.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from .generic import hub_and_grade_ok, relation_query

if TYPE_CHECKING:
    from ..retrieval import NodeInfo

TARGET_RANK = {
    "concept": 0, "term": 0, "function": 0,
    "artifact": 1, "process": 1,
    "organization": 2, "location": 2,
    "person": 3,
}
DEFAULT_RANK = 1

_UPPER = "A-ZА-ЯЁӘҒҚҢӨҰҮҺІ"
_SPANS = (
    re.compile(r"```[\s\S]*?```"),                                   # код блогы
    re.compile(r"`[^`\n]+`"),                                       # жол ішіндегі код
    re.compile(rf"=[{_UPPER}][{_UPPER}0-9.]*\([^()\n]*\)"),          # =СУММ(A1:A5), =СРЗНАЧ(B2:B10)
    re.compile(r"</?(?!route\b)[A-Za-z][A-Za-z0-9-]*(?:\s+[^<>\n]*)?/?>"),   # <div style="color:red">, </div>
    re.compile(r"\b__[A-Za-z][A-Za-z0-9_]*__\b"),                    # __init__
    re.compile(r"[A-Za-z0-9_)\]]\s*\*\*\s*[A-Za-z0-9_(]"),           # x**2
    re.compile(r"&&|\|\||===?|!==?|=>|->|<=|>=|\+=|-=|//"),            # операторлар
)
# A1:A5, B2:B10 — ұяшық аралығы; СУММ(…) — функция атауы бөлек те ізделеді.
_FUNC_RE = re.compile(rf"([{_UPPER.lower()}{_UPPER}][{_UPPER.lower()}{_UPPER}0-9.]*)\(", re.IGNORECASE)


def merge_spans(spans: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


class InformaticsDomainPack:
    key = "informatics"
    subject_slugs = frozenset({"informatics"})
    visual_key: str | None = None
    clarifying_visual_types = frozenset({"diagram", "table", "chart"})
    allow_code_blocks = True

    def target_rank(self, entity_type: str) -> int:
        return TARGET_RANK.get(entity_type, DEFAULT_RANK)

    def is_relation_query(self, text: str) -> bool:
        return relation_query(text)

    def prereq_eligible(self, focal: NodeInfo, prereq: NodeInfo, fanout: int = 0) -> bool:
        return hub_and_grade_ok(focal, prereq, fanout)

    def time_anchor(self, description: str) -> int | None:
        return None

    def expand_term(self, term: str) -> list[str]:
        """Формула мен ұяшық аралығы бүтін қалады («=сумм(a1:a5)», «a1:a5»); функция атауы бөлек те ізделеді."""
        out = [term]
        for name in _FUNC_RE.findall(term):
            name = name.lstrip("=")
            if name and name not in out:
                out.append(name)
        return out

    def visual_conflict(self, title: str, context_texts: Sequence[str]) -> str | None:
        return None

    def preserve_spans(self, text: str) -> list[tuple[int, int]]:
        return merge_spans([m.span() for rx in _SPANS for m in rx.finditer(text or "")])


INFORMATICS = InformaticsDomainPack()
