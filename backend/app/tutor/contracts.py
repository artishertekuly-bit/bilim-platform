"""GAP-Core контрактілері (docs/GAP_CORE_SPEC_KK.md §2): ядро мен пән пакеттерінің арасындағы шекара.

Бұл модульде логика жоқ, тек деректер пішіні. Бар `engine.Tags` пен `service.TurnPlan` өзгермейді: жаңа құрылымдар
оларды орап алады (strangler). Пәнге тән шешімнің бәрі `DomainPack` арқылы өтеді, ядро пәнді білмейді.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from .engine import Tags
    from .retrieval import NodeInfo
    from .visuals import VisualCandidate

GapClass = Literal["COGNITIVE", "COMMUNICATION", "SYSTEM"]
TargetRole = Literal["primary", "pair", "context"]
TargetSource = Literal["tagger", "lexical", "fuzzy", "test_hold", "prev_focus"]
Stage = Literal["context", "diagnostics", "decision", "knowledge", "generation", "validation"]


@dataclass(frozen=True)
class Target:
    """Жауап арналатын түйін. `primary` — бұрынғы focal; `pair` — осы жауапта байланыстырылатын екінші тақырып."""

    node_id: int
    role: TargetRole
    source: TargetSource


@dataclass(frozen=True)
class Gap:
    """Бір олқылық. `evidence` — детерминистік код («tagger:location->rank:person»), оқушы мәтіні емес."""

    cls: GapClass
    subtype: str
    evidence: str = ""


@dataclass(frozen=True)
class TurnDiagnostics:
    tags: Tags
    gaps: tuple[Gap, ...] = ()
    targets: tuple[Target, ...] = ()
    relation_query: bool = False

    @property
    def focal(self) -> int | None:
        """targets[0] == бұрынғы focal (кері үйлесімділік)."""
        return self.targets[0].node_id if self.targets else None

    @property
    def pair(self) -> int | None:
        return next((t.node_id for t in self.targets if t.role == "pair"), None)


@dataclass(frozen=True)
class QuestionPolicy:
    max_questions: Literal[0, 1] = 1
    hold_answer: bool = False
    forbidden: tuple[str, ...] = ()       # тест нұсқаларының мәтіні


@dataclass(frozen=True)
class DecisionPlan:
    plan: Any                             # service.TurnPlan (айналмалы импорт болмас үшін Any)
    strategy: str                         # DIRECT | SCAFFOLD | HOLD | REPAIR_SIMPLIFY | DIRECT_FACTS | EMPATHY_FACTS
    questions: QuestionPolicy = field(default_factory=QuestionPolicy)
    targets: tuple[int, ...] = ()
    notes: tuple[str, ...] = ()           # Phase B: жауап промптының динамикалық <notes> жолдары (бар notes-тан кейін)


@dataclass(frozen=True)
class KnowledgeBundle:
    chunks: tuple[tuple[str, str], ...] = ()                       # (chunk_id, мәтін)
    per_target: Mapping[int, tuple[str, ...]] = field(default_factory=dict)
    visuals: tuple[VisualCandidate, ...] = ()
    dropped_visuals: Mapping[str, str] = field(default_factory=dict)   # id → себеп


@dataclass(frozen=True)
class ValidationResult:
    flags: tuple[str, ...] = ()
    visual: VisualCandidate | None = None


@dataclass(frozen=True)
class GapTraceEvent:
    stage: Stage
    gap_class: GapClass | None = None
    gap_subtype: str | None = None
    action: str | None = None
    evidence: str = ""


class DomainPack(Protocol):
    """Пәннің ережелері. Phase A мүшелері; Phase B/C тег мысалдарын, жауаптың пән блогын, код аралықтарын қосады."""

    key: str
    subject_slugs: frozenset[str]
    visual_key: str | None
    clarifying_visual_types: frozenset[str]
    allow_code_blocks: bool

    def target_rank(self, entity_type: str) -> int:
        """Байланыс сұрағында қай түйін негізгі: аз сан — басым."""
        ...

    def is_relation_query(self, text: str) -> bool: ...

    def prereq_eligible(self, focal: NodeInfo, prereq: NodeInfo, fanout: int = 0) -> bool: ...

    def time_anchor(self, description: str) -> int | None: ...

    def expand_term(self, term: str) -> list[str]: ...

    def visual_conflict(self, title: str, context_texts: Sequence[str]) -> str | None:
        """Сурет мәтін контекстіне қайшы ма; қайшы болса — себеп коды, әйтпесе None."""
        ...

    def preserve_spans(self, text: str) -> list[tuple[int, int]]:
        """Phase C: шығыс сүзгісі (`ReplyFilter`) өзгертпейтін аралықтар (код, формула, HTML тег)."""
        ...
