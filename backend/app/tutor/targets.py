"""GAP-Core Phase A: жауаптың мақсат түйіндері (docs/GAP_CORE_SPEC_KK.md §3.1). LLM жоқ, $0.

Тег моделі бір фокус таңдайды. Байланыс не салыстыру сұрағында ол екінші дәрежелі түйінді (жерді) фокус ете алады:
«Абылай ханның Рсеймен байланысы» → focal = Ресей (2026-12-09, 3A). Мұнда тегердің focal/bridge-і, мәтінде аты
аталған түйіндер және үміткер атауларына 1 әріптік fuzzy сәйкестік біріктіріліп, пәннің басымдығымен (`target_rank`)
реттеледі. Байланыс сұрағы болмаса, тегердің шешімі өзгермейді.

OOD hardening (2026-12-10, F1–F3):
* fuzzy тек нақты 1 әріптік қатеде (қашықтық 0 — дәл сөз, LEXICAL_MISS емес), атаудың барлық мазмұнды сөзі мәтінде
  болғанда ғана; атақ пен жалпы сөздер («хан/ханның», «карта», «сөзсіз», «деректер») head бола алмайды;
* тегердің фокусын тек дәл аталған (fuzzy емес), пәннің 0-дәрежелі мақсаты ғана ығыстырады, фокустың дәрежесі ≥ 2
  болса («Деректер» терминіне не fuzzy-ге фокус берілмейді);
* «мен/бен/пен/және/и» жалғаулығы байланыс сұрағы болады, тек оның екі жағында екі түрлі мазмұнды түйін аталса
  («жылдары мен деректерін» — жоқ, «Қасым хан мен Тәуке хан» — иә).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING

from .aliases import GENERIC_WORDS, MAX_SUFFIX_CHARS, TITLE_WORDS, _inflected, fold, fold_text, mentions, tokens
from .contracts import DomainPack, Gap, Target, TargetSource, TurnDiagnostics
from .domain.generic import _CONNECTOR_RE, _RELATION_FOLDED, _RELATION_WORDS

if TYPE_CHECKING:
    from .engine import Tags
    from .retrieval import NodeInfo

FUZZY_MIN_CHARS = 5      # бұдан қысқа сөз fuzzy салыстырылмайды («хан», «би»)
CONTENT_MIN_CHARS = 3    # мазмұнды сөздің ең қысқасы («Есім хан» → «есім»)
STOP_SUFFIX_CHARS = 4    # жалпы сөздің жалғаулы түрі: «ханның», «деректер», «жылдары», «картасы»
CONNECTOR_WINDOW = 2     # жалғаулықтың әр жағынан қаралатын сөздер («Қасым хан мен Тәуке ханның»)
MAX_TARGETS = 2          # primary + pair
TOP_RANK = 0             # пәннің ең басым мақсат түрі (тарих: тұлға/оқиға; география: жер)
INVERTIBLE_RANK = 2      # фокус осыдан төмен (≥) болса ғана ығыстырылады (тарих: артефакт, жер, ұйым)
INVERT_SOURCES = frozenset({"tagger", "lexical"})

# Мақсат атауының өзегі бола алмайтын жалпы сөздер (кез келген пән). Пәннің қосымшасы — `pack.generic_words`.
CORE_GENERIC_WORDS = frozenset({
    *GENERIC_WORDS, "дерек", "деректер", "жыл", "жылдар", "саясат", "сөзсіз", "нақты", "жалпы", "мәлімет",
    "ақпарат", "туралы", "кезең", "мағына", "маңыз",
})
_RU_AND_RE = re.compile(r"(?<=[^\W\d_])\s+и\s+(?=[^\W\d_])", re.IGNORECASE)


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


def stop_words(pack: DomainPack | None = None) -> frozenset[str]:
    """Бүктелген жалпы сөздер мен атақтар: ядроныкі + пәннің `generic_words` / `title_words` (болса)."""
    extra: Iterable[str] = ()
    if pack is not None:
        extra = (*getattr(pack, "generic_words", ()), *getattr(pack, "title_words", ()))
    return frozenset(fold(w) for w in (*CORE_GENERIC_WORDS, *TITLE_WORDS, *extra))


_CORE_STOP = stop_words()


def _is_stop(word: str, stop: frozenset[str]) -> bool:
    """`word` бүктелген. Жалпы сөздің өзі не оның қысқа жалғаулы түрі («ханның», «картасы», «деректерін»)."""
    if word in stop:
        return True
    return any(len(s) >= CONTENT_MIN_CHARS and word.startswith(s) and len(word) - len(s) <= STOP_SUFFIX_CHARS
               for s in stop)


def content_words(name: str, stop: frozenset[str] = _CORE_STOP) -> list[str]:
    """Атаудың мазмұнды (бүктелген) сөздері: атақ пен жалпы сөзсіз. «Қасым ханның қасқа жолы» → қасым, қасқа, жолы."""
    return [w for w in (fold(t) for t in tokens(name)) if len(w) >= CONTENT_MIN_CHARS and not _is_stop(w, stop)]


def substantive(name: str, stop: frozenset[str] = _CORE_STOP) -> bool:
    """Түйін атауында кемінде бір мазмұнды сөз бар ма («Деректер», «Карта» — жоқ)."""
    return bool(content_words(name, stop))


def _head_word(name: str, stop: frozenset[str] = _CORE_STOP) -> str | None:
    """Атаудың ең ұзын мазмұнды сөзі (атақсыз, жалпы сөзсіз): «Абылай хан» → «абылай», «Ресей» → «ресей»."""
    words = [w for w in content_words(name, stop) if len(w) >= FUZZY_MIN_CHARS]
    return max(words, key=len) if words else None


def target_names(name: str) -> tuple[str, ...]:
    """Чанкта мақсат аталды ма деп тексерілетін атаулар: толық атауы және атақсыз негізгі сөзі
    («Абылай хан» → «Абылай хан», «абылай»): оқулық көбіне атақсыз жазады. Жалпы сөз («хандығы») негізгі емес."""
    words = [w for w in tokens(name)
             if len(w) >= FUZZY_MIN_CHARS and not _is_stop(fold(w), _CORE_STOP)]
    head = max(words, key=len) if words else None
    return (name, head) if head and len(tokens(name)) > 1 else (name,)


def _typo(word: str, target: str) -> bool:
    """`word`-тың басы `target`-тен дәл 1 әріпке өзгеше (жалғау ≤ MAX_SUFFIX_CHARS): «рсеймен» ~ «ресей»."""
    for k in (len(target) - 1, len(target), len(target) + 1):
        if k < FUZZY_MIN_CHARS - 1 or k > len(word) or len(word) - k > MAX_SUFFIX_CHARS:
            continue
        if word[:k] != target and _within_one_edit(word[:k], target):
            return True
    return False


def _word_hit(word: str, target: str) -> bool:
    """Бүктелген мәтін сөзі `target`-тің өзі не жалғаулы түрі."""
    return word == target or _inflected(word, target)


def fuzzy_mentions(text: str, name: str, stop: frozenset[str] = _CORE_STOP) -> str | None:
    """Атау мәтінде 1 әріп қателікпен аталды ма: «Рсеймен» ~ «Ресей». Сәйкес келген (қате жазылған) мәтін сөзін
    қайтарады. Шарттары: атаудың барлық мазмұнды сөзі мәтінде бар (дәл не 1 әріп қатемен), кемінде біреуі нақты
    қатемен (қашықтығы 0 емес) және негізгі сөз (head) ≥ FUZZY_MIN_CHARS. Жалғыз жалпы сөз («карта», «ханның»)
    көп сөзді атауды («Қазы-қарта», «Қасым ханның қасқа жолы») fuzzy етпейді."""
    head = _head_word(name, stop)
    if head is None:
        return None
    words = [(raw, fold(raw)) for raw in tokens(text)]
    typo_word: str | None = None
    for target in content_words(name, stop):
        if any(_word_hit(w, target) for _, w in words):
            continue
        if len(target) < FUZZY_MIN_CHARS:
            return None
        hit = next((raw for raw, w in words if len(w) >= FUZZY_MIN_CHARS - 1 and _typo(w, target)), None)
        if hit is None:
            return None
        typo_word = typo_word or hit
    return typo_word


def has_relation_keyword(text: str) -> bool:
    """Байланыс/салыстыру сөзі бар ма («байланыс», «салыстыр», «айырма», «сравни», «отличие»); жалғаулықсыз."""
    low = " ".join((text or "").lower().split())
    if any(w in low for w in _RELATION_WORDS):
        return True
    folded = fold_text(low)
    return any(w in folded for w in _RELATION_FOLDED)


def _connector_sides(text: str) -> list[tuple[list[str], list[str]]]:
    """Әр жалғаулықтың («мен/бен/пен/және/vs/и») сол және оң жағындағы ≤ CONNECTOR_WINDOW бүктелген сөз."""
    low = " ".join((text or "").lower().split())
    sides: list[tuple[list[str], list[str]]] = []
    for m in [*_CONNECTOR_RE.finditer(low), *_RU_AND_RE.finditer(low)]:
        left = [fold(w) for w in tokens(low[: m.start()])][-CONNECTOR_WINDOW:]
        right = [fold(w) for w in tokens(low[m.end():])][:CONNECTOR_WINDOW]
        sides.append((left, right))
    return sides


def _hits(word: str, target: str) -> bool:
    return _word_hit(word, target) or (len(target) >= FUZZY_MIN_CHARS and _typo(word, target))


def _side_nodes(side: Sequence[str], names: Mapping[int, list[str]], text_words: Sequence[str]) -> list[int]:
    """Жалғаулықтың бір жағында аталған түйіндер (мазмұнды сөзінің кемінде біреуі осы жақта), атауының мәтінде
    қамтылған үлесі бойынша: «Қасым хан мен…» — алдымен «Қасым хан» (1/1), «Қасым ханның қасқа жолы» (1/3) кейін;
    «Кенесары и …» — «Кенесары Қасымұлы» (1/2) жалғыз болса, сол."""
    scored: list[tuple[float, int, int]] = []
    for order, (n, words) in enumerate(names.items()):
        if not words or not any(_hits(w, c) for w in side for c in words):
            continue
        covered = sum(1 for c in words if any(_hits(w, c) for w in text_words)) / len(words)
        scored.append((-covered, order, n))
    return [n for _, _, n in sorted(scored)]


def connector_pair(text: str, names: Mapping[int, list[str]]) -> tuple[int, int] | None:
    """F3: жалғаулықтың сол және оң жағында аталған екі ТҮРЛІ мазмұнды түйін (мәтіндегі ретімен), әйтпесе None.
    `names` — node_id → мазмұнды сөздері (реті — дереккөз басымдығы: тегер → аталған → fuzzy)."""
    text_words = [fold(w) for w in tokens(text)]
    for left, right in _connector_sides(text):
        lnodes, rnodes = _side_nodes(left, names, text_words), _side_nodes(right, names, text_words)
        for a in lnodes:
            for b in rnodes:
                if a != b:
                    return a, b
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
    stop = stop_words(pack)
    named = [n for n in dict.fromkeys(lexical) if n in info]
    gaps: list[Gap] = []

    # Аты дәл табылмаған үміткер: мәтінде 1 әріп қателікпен аталған ба («Рсеймен» → Ресей).
    fuzzy: list[int] = []
    for node_id, node in info.items():
        if node_id in named or mentions(text, node.name):
            continue
        word = fuzzy_mentions(text, node.name, stop)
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

    # Жұпқа тек мазмұнды түйін түседі: жалпы терминдер («Деректер», «Карта») мақсат емес.
    words = {n: content_words(info[n].name, stop) for n in sources}
    usable = [n for n in sources if words[n]]
    named_pair = connector_pair(text, {n: words[n] for n in usable})
    relation = named_pair is not None or (has_relation_keyword(text) and pack.is_relation_query(text))

    if not relation or len(usable) < 2:
        primary = focal if focal is not None else None
        targets = (Target(primary, "primary", "tagger"),) if primary is not None else ()
        return TurnDiagnostics(tags=tags, gaps=tuple(gaps), targets=targets, relation_query=relation)

    # Оқушы «X мен Y» деп екеуін анық атаса — жұп солар (мәтіндегі ретімен). Әйтпесе жұпты тегер мен мәтін
    # анықтайды (тегер → аталған → fuzzy реті): үшінші аталған түйін жұпты ығыстырмайды.
    chosen = list(named_pair) if named_pair is not None else usable[:MAX_TARGETS]
    rank = {n: pack.target_rank(info[n].entity_type) for n in chosen}
    if focal in chosen:
        other = chosen[1] if chosen[0] == focal else chosen[0]
        # F2: фокусты тек дәл аталған, пәннің ең басым түрі ығыстырады, ал фокустың өзі әлсіз түр болса ғана.
        invert = (sources[other] in INVERT_SOURCES and rank[other] == TOP_RANK
                  and rank[focal] >= INVERTIBLE_RANK)
        primary, pair = (other, focal) if invert else (focal, other)
    else:
        order = {n: i for i, n in enumerate(chosen)}
        primary, pair = sorted(chosen, key=lambda n: (sources[n] == "fuzzy", rank[n], order[n]))
    if focal is not None and primary != focal:
        gaps.append(Gap("SYSTEM", "FOCUS_INVERSION",
                        f"tagger:{info[focal].entity_type}->rank:{info[primary].entity_type}"))
    targets = (Target(primary, "primary", sources[primary]), Target(pair, "pair", sources[pair]))
    return TurnDiagnostics(tags=tags, gaps=tuple(gaps), targets=targets, relation_query=True)
