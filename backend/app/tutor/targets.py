"""GAP-Core Phase A: жауаптың мақсат түйіндері (docs/GAP_CORE_SPEC_KK.md §3.1). LLM жоқ, $0.

Тег моделі бір фокус таңдайды. Байланыс не салыстыру сұрағында ол екінші дәрежелі түйінді (жерді) фокус ете алады:
«Абылай ханның Рсеймен байланысы» → focal = Ресей (2026-12-09, 3A). Мұнда тегердің focal/bridge-і, мәтінде аты
аталған түйіндер және үміткер атауларына 1 әріптік fuzzy сәйкестік біріктіріліп, пәннің басымдығымен (`target_rank`)
реттеледі. Байланыс сұрағы болмаса, тегердің шешімі өзгермейді.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from .aliases import TITLE_WORDS, MAX_SUFFIX_CHARS, fold, mentions, tokens
from .contracts import DomainPack, Gap, Target, TargetSource, TurnDiagnostics

if TYPE_CHECKING:
    from .engine import Tags
    from .retrieval import NodeInfo

FUZZY_MIN_CHARS = 5      # бұдан қысқа сөз fuzzy салыстырылмайды («хан», «би»)
MAX_TARGETS = 2          # primary + pair


def _within_one_edit(a: str, b: str) -> bool:
    """Левенштейн қашықтығы ≤ 1 (бір әріп қосылған, түскен не ауысқан)."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la > lb:
        a, b, la, lb = b, a, lb, la
    i = j = 0
    edited = False
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
            continue
        if edited:
            return False
        edited = True
        if la == lb:
            i += 1
        j += 1
    return True


def _head_word(name: str) -> str | None:
    """Атаудың ең ұзын мазмұнды сөзі (атақсыз): «Абылай хан» → «абылай», «Ресей» → «ресей»."""
    words = [w for w in tokens(name) if w not in TITLE_WORDS and len(w) >= FUZZY_MIN_CHARS]
    return fold(max(words, key=len)) if words else None


def target_names(name: str) -> tuple[str, ...]:
    """Чанкта мақсат аталды ма деп тексерілетін атаулар: толық атауы және атақсыз негізгі сөзі
    («Абылай хан» → «Абылай хан», «абылай»): оқулық көбіне атақсыз жазады."""
    words = [w for w in tokens(name) if w not in TITLE_WORDS and len(w) >= FUZZY_MIN_CHARS]
    head = max(words, key=len) if words else None
    return (name, head) if head and len(tokens(name)) > 1 else (name,)


def fuzzy_mentions(text: str, name: str) -> str | None:
    """Мәтін сөзінің басы атаумен ≤ 1 әріп айырмашылықта ма (жалғау ≤ MAX_SUFFIX_CHARS): «Рсеймен» ~ «Ресей».
    Сәйкес келген мәтін сөзін қайтарады. Тек ≥ FUZZY_MIN_CHARS әріпті сөздер."""
    head = _head_word(name)
    if head is None:
        return None
    for word in tokens(text):
        if len(word) < FUZZY_MIN_CHARS - 1:
            continue
        folded = fold(word)
        for k in (len(head) - 1, len(head), len(head) + 1):
            if k < FUZZY_MIN_CHARS - 1 or k > len(folded) or len(folded) - k > MAX_SUFFIX_CHARS:
                continue
            if _within_one_edit(folded[:k], head):
                return word
    return None


def resolve_targets(
    tags: Tags,
    *,
    lexical: Sequence[int],
    info: Mapping[int, NodeInfo],
    text: str,
    pack: DomainPack,
) -> TurnDiagnostics:
    """Мақсаттар мен System GAP-тар. targets[0] — жаңа focal; байланыс сұрағы болмаса, ол тегердің focal-ы."""
    relation = pack.is_relation_query(text)
    named = [n for n in dict.fromkeys(lexical) if n in info]
    gaps: list[Gap] = []

    # Аты дәл табылмаған үміткер: мәтінде 1 әріп қателікпен аталған ба («Рсеймен» → Ресей).
    fuzzy: list[int] = []
    for node_id, node in info.items():
        if node_id in named or mentions(text, node.name):
            continue
        word = fuzzy_mentions(text, node.name)
        if word is not None:
            fuzzy.append(node_id)
            gaps.append(Gap("SYSTEM", "LEXICAL_MISS", f"fuzzy:{fold(word)}->{node_id}"))

    focal = tags.focal_node if tags.focal_node in info else None
    bridge = tags.bridge_node if tags.bridge_node in info else None

    sources: dict[int, TargetSource] = {}
    for node_id, source in ((focal, "tagger"), (bridge, "tagger"), *((n, "lexical") for n in named),
                            *((n, "fuzzy") for n in fuzzy)):
        if node_id is not None and node_id not in sources:
            sources[node_id] = source  # type: ignore[assignment]

    if not relation or len(sources) < 2:
        primary = focal if focal is not None else None
        targets = (Target(primary, "primary", "tagger"),) if primary is not None else ()
        return TurnDiagnostics(tags=tags, gaps=tuple(gaps), targets=targets, relation_query=relation)

    # Жұпты тегер мен мәтін анықтайды (тегер → аталған → fuzzy реті), пакет тек қайсысы негізгі екенін шешеді:
    # үшінші аталған түйін (мысалы, «Абылайлап» сияқты қайталанған үміткер) жұпты ығыстырмайды.
    chosen = list(sources)[:MAX_TARGETS]
    order = {node_id: i for i, node_id in enumerate(chosen)}
    primary, pair = sorted(chosen, key=lambda n: (pack.target_rank(info[n].entity_type), order[n]))
    if focal is not None and primary != focal:
        gaps.append(Gap("SYSTEM", "FOCUS_INVERSION",
                        f"tagger:{info[focal].entity_type}->rank:{info[primary].entity_type}"))
    targets = (Target(primary, "primary", sources[primary]), Target(pair, "pair", sources[pair]))
    return TurnDiagnostics(tags=tags, gaps=tuple(gaps), targets=targets, relation_query=True)
