"""0-қадамның лексикалық бөлігі (D87): оқушы мәтінінде аты аталған түйіндер. LLM мен эмбеддинг жоқ.

Неге керек: сипаттамасы ұзын entity-нің («Қазақ хандығы», 3 696 таңба) векторы «шайылады», сондықтан оқушы оны
дәл атымен сұраса да, вектор бойынша үздік 40-қа кірмейді. Аты аталған түйін үміткерлердің басына қойылады.

Ережелер:
* Атау мен мәтін бірдей токенделеді: кіші әріп, тек әріп пен сан («Ш.Уәлиханов» → «ш», «уәлиханов»).
* 5 таңбадан қысқа атау тек дәл сәйкес келеді («ат» «атау»-ға сәйкес келмейді).
* 5+ таңбалы атаудың соңғы сөзіне ≤ 6 таңбалы жалғау жалғана алады, соңғы қ/к/п ұяңдай алады
  («хандық» → «хандығы», «Абылай хан» → «Абылай ханның»). Алдыңғы сөздер дәл сәйкес келуі керек.
* Көп сөзді, содан кейін ұзынырақ атау басым. Ұзын сәйкестіктің ішіндегі қысқасы алынбайды:
  «Қазақ хандығын» мәтінінде «Қазақ хандығы» бар, «Қазақ» жоқ.
* Оқушы қазақ әрпін нақты жазса, ол атауда да сол әріп болуы керек: «қатар» — «Катар» емес, «ең» — «Ен» емес.
* Атау иесінің кітабы да сақталады: `books` берілсе, тек сол пәннің түйіндері ізделеді (routing.py).
* Атаулар тізімі процесс жадында сақталады (TTL), іске қосылғанда фонда жүктеледі, ескіргенде фонда жаңарады (D88).
  Жаңарту сәтсіз болса, ескі тізім қолданыла береді.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Collection, Iterable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("bilim.tutor")

PREFIX_MIN_CHARS = 5
MAX_SUFFIX_CHARS = 6
MAX_LEXICAL = 3
ALIAS_CACHE_TTL_S = 900.0
ALIAS_RETRY_S = 30.0
ALIAS_FIRST_WAIT_S = 3.0

_TOKEN_RE = re.compile(r"[^\W_]+")
# Бір сөзді жалпы атаулар (корпустан шыққан «Тарих», «Хан», «Сурет» түйіндері): мәтіндегі «тарихтағы», «Шыңғыс хан»
# оларды аталған ұғым қылмауы керек, әйтпесе олардың чанктары контекстегі орынды алады. Векторлық іздеуде қалады.
GENERIC_WORDS = frozenset({
    "тарих", "хан", "сұлтан", "тұлға", "билеуші", "мемлекет", "халық", "ел", "ғасыр", "кезең",
    "сурет", "карта", "кесте", "сызба", "диаграмма", "инфографика", "мәтін", "оқулық", "сабақ", "тақырып",
    "параграф", "тапсырма", "сұрақ", "жауап", "мысал",
})
# Қызметші сөздер, есімдіктер мен сан есімдер: корпуста «Мен», «Үш» деген түйіндер бар, ал мәтіндегі «мен» —
# жалғаулық. GENERIC_WORDS-тан бөлек: targets.py оны жалғауымен қарайды («алты» «Алтын Орданы» өшіріп тастар еді).
FUNCTION_WORDS = frozenset({
    "мен", "пен", "бен", "және", "немесе", "сен", "біз", "сіз", "ол", "олар", "бұл", "осы", "сол", "өз",
    "бір", "екі", "үш", "төрт", "бес", "алты", "жеті", "сегіз", "тоғыз", "он",
})
_NOT_NAMES = GENERIC_WORDS | FUNCTION_WORDS   # жалғыз өзі атау бола алмайтын сөздер
# Атақ бөлек не бірге жазылады: «Шыңғысхан» = «Шыңғыс хан», «Төле би» = «Төлеби». Екі нұсқа да индекстеледі, әйтпесе
# «Шыңғыс хан» тек «Шыңғыс» (Шоқанның әкесі) түйінімен сәйкесіп, бөтен адам туралы жауап шығады.
TITLE_WORDS = ("хан", "сұлтан", "батыр", "би")
SPLIT_TITLES = ("хан",)          # бір сөзді атаудан бөлінетін атақ (қысқа «би» бөлінбейді: «араби» т.б.)


def is_generic_name(name: str) -> bool:
    """Бір сөзді жалпы атау («Тарих», «Хан», «Сурет»): оқу түйіні бола алмайды (nodes.build_drafts, tree_audit)."""
    words = tokens(name)
    return len(words) == 1 and words[0] in _NOT_NAMES


def alias_variants(words: tuple[str, ...]) -> list[tuple[str, ...]]:
    out = [words]
    if len(words) == 2 and words[1] in TITLE_WORDS:
        out.append((words[0] + words[1],))
    elif len(words) == 1:
        for title in SPLIT_TITLES:
            stem = words[0][: -len(title)]
            if words[0].endswith(title) and len(stem) >= 4:
                out.append((stem, title))
    return out
_VOICING = {"қ": "ғ", "к": "г", "п": "б"}

# Red-team: оқушы көбіне диакритикасыз («Аныракай», «Тауке хан») не латынша («Kenesary», «Abylai») жазады. Атау
# мен мәтін екінші, «бүктелген» түрде де салыстырылады: ә→а, і→и, ң→н, ғ→г, ү/ұ→у, қ→к, ө→о, һ→х, й→и;
# латын әріптері кириллге. Алдымен дәл сәйкестік ізделеді, бүктелгені тек қосымша (сол түйін екі рет алынбайды).
_KK_FOLD = str.maketrans({
    "ә": "а", "і": "и", "ң": "н", "ғ": "г", "ү": "у", "ұ": "у", "қ": "к", "ө": "о", "һ": "х", "й": "и",
    "ё": "е", "э": "е", "ъ": "", "ь": "",
})
_LATIN_RE = re.compile(r"[a-zäğıñöşüūé]")
_LATIN_MULTI = (("shch", "щ"), ("sh", "ш"), ("ch", "ч"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"),
                ("ya", "я"), ("yu", "ю"), ("yo", "е"))
_LATIN_SINGLE = {
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и", "j": "ж", "k": "к",
    "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у", "v": "в",
    "w": "у", "x": "кс", "z": "з", "ä": "а", "ğ": "г", "ı": "ы", "ñ": "н", "ö": "о", "ş": "ш", "ü": "у", "ū": "у",
    "é": "е",
}
_VOWELS = set("aeiouäöüūı")


def _latin_to_cyrillic(word: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(word):
        for latin, cyr in _LATIN_MULTI:
            if word.startswith(latin, i):
                out.append(cyr)
                i += len(latin)
                break
        else:
            ch = word[i]
            if ch == "y":   # «Abylay» → ай (дауыстыдан кейін), «Kenesary» → ы
                out.append("и" if i and word[i - 1] in _VOWELS else "ы")
            else:
                out.append(_LATIN_SINGLE.get(ch, ch))
            i += 1
    return "".join(out)


def fold(word: str) -> str:
    """Бір сөздің бүктелген түрі (кіші әріппен): диакритикасыз кирилл, латын әріптері кириллге ауысқан."""
    word = (word or "").lower()
    if _LATIN_RE.search(word):
        word = _latin_to_cyrillic(word)
    return word.translate(_KK_FOLD)


def fold_text(text: str) -> str:
    """Мәтіннің бүктелген түрі (сөз бөлгіштері сақталады): маркерлерді диакритикасыз іздеу үшін (tags.py)."""
    return _TOKEN_RE.sub(lambda m: fold(m.group(0)), (text or "").lower())


def tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


def _stems(word: str) -> tuple[str, ...]:
    """Жалғау жалғанатын түбір: сөздің өзі және соңғы дауыссызы ұяңдаған түрі («хандық» → «хандығ»)."""
    voiced = _VOICING.get(word[-1:])
    return (word, word[:-1] + voiced) if voiced else (word,)


def _inflected(text_word: str, alias_word: str) -> bool:
    return any(
        text_word.startswith(stem) and 0 < len(text_word) - len(stem) <= MAX_SUFFIX_CHARS
        for stem in _stems(alias_word)
    )


@dataclass(frozen=True)
class _Entry:
    node_id: int
    words: tuple[str, ...]
    chars: int
    prefix: bool  # соңғы сөзге жалғау рұқсат па (атау ≥ PREFIX_MIN_CHARS)
    raw: tuple[str, ...] = ()   # бүктелген сөздікте — атаудың түпнұсқа жазылуы (letters_agree)


@dataclass(frozen=True)
class AliasMatch:
    node_id: int
    alias: str
    start: int  # мәтін токенінің индексі
    end: int    # қоса алынбайды


_GENERIC_FOLDED = frozenset(fold(w) for w in _NOT_NAMES)
_KK_LETTERS = frozenset("әіңғүұқөһ")


def letters_agree(text_word: str, name_word: str) -> bool:
    """Бүктелген сәйкестікте оқушы нақты жазған қазақ әрпі атауда да тұр ма: «қатар» ↔ «катар» — жоқ, «Аныракай» ↔
    «аңырақай» — иә (оқушы диакритикасыз жазған). Түбір соңының ұяңдауы («хандық» → «хандығы») сәйкес саналады."""
    if _LATIN_RE.search(text_word) or _LATIN_RE.search(name_word):
        return True
    return all(t not in _KK_LETTERS or t == n or (t == "ғ" and n == "қ") for t, n in zip(text_word, name_word))


class _Table:
    """Бір сөздік (дәл не бүктелген): бірінші сөз бойынша және бір сөзді атаулардың түбірі бойынша."""

    def __init__(self, generic: frozenset[str]) -> None:
        self.by_first: dict[str, list[_Entry]] = defaultdict(list)
        self.by_stem: dict[str, list[_Entry]] = defaultdict(list)
        self._generic = generic
        self._seen: set[tuple[tuple[str, ...], int, tuple[str, ...]]] = set()

    def add(self, words: tuple[str, ...], node_id: int, raw: tuple[str, ...] = ()) -> None:
        if not words or (words, node_id, raw) in self._seen or (len(words) == 1 and words[0] in self._generic):
            return
        self._seen.add((words, node_id, raw))
        chars = sum(len(w) for w in words)
        entry = _Entry(node_id, words, chars, chars >= PREFIX_MIN_CHARS, raw)
        self.by_first[words[0]].append(entry)
        if len(words) == 1 and entry.prefix:
            for stem in _stems(words[0]):
                self.by_stem[stem].append(entry)

    def scan(self, words: list[str], found: dict[tuple[_Entry, int], int]) -> None:
        for i, word in enumerate(words):
            for entry in self.by_first.get(word, ()):
                n = len(entry.words)
                if i + n > len(words):
                    continue
                if n > 1 and tuple(words[i + 1:i + n - 1]) != entry.words[1:-1]:
                    continue
                last = words[i + n - 1]
                if n == 1 or last == entry.words[-1] or (entry.prefix and _inflected(last, entry.words[-1])):
                    found.setdefault((entry, i), i + n)
            low = max(len(word) - MAX_SUFFIX_CHARS, PREFIX_MIN_CHARS)
            for size in range(len(word) - 1, low - 1, -1):
                for entry in self.by_stem.get(word[:size], ()):
                    found.setdefault((entry, i), i + 1)


class AliasIndex:
    """Атау → түйін. Іздеу тек мәтіндегі сөздер бойынша жүреді, бүкіл тізімді аралап шықпайды."""

    def __init__(self, rows: Iterable[tuple[Any, ...]]) -> None:
        """`rows` — (атау, node_id[, кітап])."""
        self._exact = _Table(_NOT_NAMES)
        self._folded = _Table(_GENERIC_FOLDED)   # red-team: диакритикасыз және латынша жазу
        originals: set[tuple[tuple[str, ...], int]] = set()   # size — тек нақты атаулар (нұсқалар санамайды)
        self._book: dict[int, str] = {}
        for alias, node_id, *book in rows:
            if book and book[0]:
                self._book[int(node_id)] = str(book[0])
            original = tuple(tokens(alias))
            if original and not (len(original) == 1 and original[0] in _NOT_NAMES):
                originals.add((original, int(node_id)))
            for words in alias_variants(original):
                self._exact.add(words, int(node_id))
                self._folded.add(tuple(fold(w) for w in words), int(node_id), words)
        self.size = len(originals)
        self.books: frozenset[str] = frozenset(self._book.values())

    def match(self, text: str, limit: int = MAX_LEXICAL, books: Collection[str] | None = None) -> list[AliasMatch]:
        """`books` — тек осы кітаптардың түйіндері (бір пән); None — бәрі."""
        words = tokens(text)
        found: dict[tuple[_Entry, int], int] = {}
        self._exact.scan(words, found)
        exact_nodes = {entry.node_id for entry, _ in found}
        folded: dict[tuple[_Entry, int], int] = {}
        self._folded.scan([fold(w) for w in words], folded)
        for key, end in folded.items():
            entry, start = key
            if entry.node_id in exact_nodes:   # дәл сәйкестік басым: бүктелген тек қосымша
                continue
            if all(letters_agree(t, n) for t, n in zip(words[start:end], entry.raw)):
                found.setdefault(key, end)
        if books is not None:
            found = {key: end for key, end in found.items() if self._book.get(key[0].node_id) in books}

        ranked = sorted(found.items(), key=lambda item: (-len(item[0][0].words), -item[0][0].chars, item[0][1]))
        chosen: list[tuple[_Entry, int, int]] = []
        for (entry, start), end in ranked:
            if any(entry.node_id == c.node_id for c, _, _ in chosen):
                continue
            # Ұзын сәйкестіктің ішіндегі басқа атау алынбайды; атауы бірдей омонимдер қалады.
            if any(s <= start and end <= e and entry.words != c.words for c, s, e in chosen):
                continue
            chosen.append((entry, start, end))
            if len(chosen) >= limit:
                break
        return [AliasMatch(e.node_id, " ".join(e.words), s, end) for e, s, end in chosen]


SHORT_REPLY_WORDS = 3


def is_short_reply(text: str, max_words: int = SHORT_REPLY_WORDS) -> bool:
    """«Иә», «Білмеймін, түсіндірші»: өз алдына мағынасы жоқ, алдыңғы тақырыпқа байланған қысқа жауап."""
    return len(tokens(text)) <= max_words


def mentions(text: str, name: str) -> bool:
    """Мәтінде атау (жалғауымен) аталды ма: сол ережелермен («Ресей» → «Ресейдің»)."""
    return bool(AliasIndex([(name, 0)]).match(text, limit=1))


class AliasCache:
    """Процесс жадындағы атаулар индексі (D88).

    * `warm()` — қосымша іске қосылғанда фонда жүктейді: бірінші хабарлама 12 мың атауды күтпейді.
    * TTL біткенде ескі индекс бірден қайтады, жаңасы фонда жүктеледі (stale-while-revalidate).
    * Индекс әлі жоқ болса, `get()` жүктеуді ең көбі `first_wait_s` күтеді, содан кейін атаусыз жалғасады.
    * Жүктеу сәтсіз болса, `retry_s`-тан кейін қайталанады; ескі индекс сақталады.
    """

    def __init__(
        self,
        loader: Callable[[], Awaitable[Iterable[tuple[Any, ...]]]],
        *,
        ttl_s: float = ALIAS_CACHE_TTL_S,
        retry_s: float = ALIAS_RETRY_S,
        first_wait_s: float = ALIAS_FIRST_WAIT_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._loader = loader
        self._ttl = ttl_s
        self._retry = retry_s
        self._first_wait = first_wait_s
        self._clock = clock
        self._index: AliasIndex | None = None
        self._next_refresh = -math.inf
        self._task: asyncio.Task[None] | None = None

    @property
    def ready(self) -> bool:
        return self._index is not None

    def _refresh(self) -> asyncio.Task[None] | None:
        if self._task is not None and not self._task.done():
            return self._task
        if self._clock() < self._next_refresh:
            return None
        self._task = asyncio.create_task(self._load())
        return self._task

    async def _load(self) -> None:
        try:
            self._index = AliasIndex(await self._loader())
            self._next_refresh = self._clock() + self._ttl
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — атаулар міндетті емес: тьютор вектормен жалғасады
            logger.warning("tutor alias index was not refreshed: %s", type(exc).__name__)
            self._next_refresh = self._clock() + self._retry

    async def get(self) -> AliasIndex | None:
        task = self._refresh()
        if self._index is not None or task is None:
            return self._index  # ескісі бірден, жаңасы (керек болса) фонда
        try:
            await asyncio.wait_for(asyncio.shield(task), self._first_wait)
        except asyncio.TimeoutError:
            logger.warning("tutor alias index is still loading; continuing without it")
        return self._index

    async def warm(self) -> None:
        task = self._refresh()
        if task is not None:
            await asyncio.shield(task)

    async def join(self) -> None:
        """Фондағы жаңартудың бітуін күту (тесттерге)."""
        if self._task is not None:
            await asyncio.shield(self._task)

    async def close(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
