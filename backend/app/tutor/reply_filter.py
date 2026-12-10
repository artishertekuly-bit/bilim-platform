"""D108: тьютор жауабының бірыңғай шығыс сүзгісі — ағынға да, сақталатын мәтінге де бірдей.

Үш нәрсені алады:
  * `[[VISUAL:…]]` белгісі (`visuals.VisualTagFilter`, id-лер `ids`-те жиналады);
  * ішкі белгілер (3-ереже): мәнер/дауыс кілттері («STORYTELLING_DILEMMA:», «LIVELY») және `scenario=…`,
    `voice=…`, `style=…` фрагменттері;
  * Markdown-ның `**` және `__` жұптары (TutorPage мәтінді `whitespace-pre-wrap` күйінде көрсетеді).
Жалғыз `*` (көбейту) және кирилл аббревиатуралары («КСРО») қалады. Белгінің басы болуы мүмкін соңғы бөлік (латын бас
әріптері, `*`, `_`, `scen…`) келесі бөлік келгенше ұсталады: бөлік шекарасында бөлінген белгі де алынады.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from . import visuals as V
from .prompts import INTERNAL_LABELS

if TYPE_CHECKING:
    from .contracts import DomainPack

_ROUTE_WORDS = ("scenario=", "voice=", "style=")
_LABEL_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:" + "|".join(re.escape(label) for label in INTERNAL_LABELS) + r")(?![A-Za-z0-9_])[ \t]*:?[ \t]*"
)
# GAP-Core Phase C: мәні тырнақшадан басталса (`<div style="color:red">`, `style='…'`), бұл HTML/CSS — алынбайды;
# ішкі маршрут ағуы (`style=CLEAR_EXPLAINER`, `scenario=3A;`) бұрынғыдай алынады.
_ROUTE_RE = re.compile(r"(?<![A-Za-z.\-])(?:scenario|voice|style)=(?![\"'])[A-Za-z0-9_]*;?[ \t]*|</?route>[ \t]*")
_ROUTE_TAGS = ("<route>", "</route>")
# Red-team: `**` жалпы алынады, бірақ екі жағында да сан/әріп тұрса (дәреже: `x**2`, `(a+b)**2`) қалады.
# `__X__` жұбы (X — латын сөз): Python dunder атауы (`__init__`, `__name__`) не артынан `(` келсе — код, қалады;
# әйтпесе қалың мәтін (`__asterisk__` → `asterisk`). Қалған жалқы `__` алынады, бір жағында ASCII әріп/сан/`_`
# тұрса (`a__b`, `snake__case`) қалады. Жауап кириллмен жазылады, сондықтан `__жирный__` бірден алынады.
_MARK_RE = re.compile(r"\*\*|__")
_ASCII_PAIR_RE = re.compile(r"(?<![A-Za-z0-9_])__([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)*)__(?![A-Za-z0-9_])")
_OPEN_PAIR_RE = re.compile(r"__[A-Za-z0-9_]*")
DUNDER_NAMES = frozenset({
    "init", "name", "main", "str", "repr", "dict", "class", "len", "call", "doc", "file", "eq", "ne", "lt", "gt",
    "add", "sub", "mul", "iter", "next", "enter", "exit", "getitem", "setitem", "new", "del", "slots", "all",
    "version", "module", "builtins", "future", "import", "contains", "hash", "bool", "int", "float",
})
_TAIL_RE = re.compile(r"[A-Za-z0-9_=*]+$")
_MAX_HOLD = max(len(label) for label in INTERNAL_LABELS) + len("scenario=") + 4
_MAX_CODE_HOLD = 400


def _ascii_word(ch: str) -> bool:
    return bool(ch) and ch.isascii() and (ch.isalnum() or ch == "_")


def _could_grow(tail: str) -> bool:
    """`tail` келесі бөлікпен бірге белгіге, маршрут фрагментіне не `**`/`__` жұбына айналуы мүмкін бе."""
    if not tail or len(tail) > _MAX_HOLD:
        return False
    if tail.endswith(("*", "_")) or _OPEN_PAIR_RE.fullmatch(tail):
        return True   # `__ast` + `erisk__` — жұптың жабылуын күтеміз
    for label in INTERNAL_LABELS:
        if label.startswith(tail) or tail.startswith(label):
            return True
    lower = tail.lower()
    for word in _ROUTE_WORDS:
        if word.startswith(lower) or lower.startswith(word):
            return True
    return False


class ReplyFilter:
    """`VisualTagFilter` интерфейсімен бірдей: `feed`, `finish`, `text`, `ids`; қосымша `label_stripped` — алынған ішкі
    белгі мен Markdown жұбының саны (meta метрикасы)."""

    def __init__(self, pack: DomainPack | None = None) -> None:
        self._pack = pack   # Phase C: `pack.preserve_spans` — өзгертілмейтін аралықтар (код, формула, HTML)
        self._visual = V.VisualTagFilter()
        self._held = ""
        self._out: list[str] = []
        self._last = ""     # соңғы шығарылған таңба: бөлік басындағы `**`-тің сол жағы
        self._last2 = ""    # соңғы 2 таңба: бөлік басындағы ` ** `-тің сол жақ операнды («i ** 2»)
        self.label_stripped = 0

    @property
    def ids(self) -> list[str]:
        return self._visual.ids

    @property
    def text(self) -> str:
        return "".join(self._out)

    def _clean(self, text: str) -> str:
        spans = self._pack.preserve_spans(text) if self._pack is not None and text else []
        if not spans:
            return self._clean_plain(text)
        out: list[str] = []
        pos = 0
        for start, end in spans:
            if start < pos:
                continue
            out.append(self._clean_plain(text[pos:start]))
            out.append(text[start:end])
            pos = end
        out.append(self._clean_plain(text[pos:]))
        return "".join(out)

    def _clean_plain(self, text: str) -> str:
        if not text:
            return text
        text, labels = _LABEL_RE.subn("", text)
        text, routes = _ROUTE_RE.subn("", text)
        text, marks = self._strip_markdown(text)
        self.label_stripped += labels + routes + marks
        return text

    def _strip_markdown(self, text: str) -> tuple[str, int]:
        count = 0

        def ascii_pair(m: re.Match[str]) -> str:
            nonlocal count
            if m.group(1).lower() in DUNDER_NAMES or m.string[m.end():m.end() + 1] == "(":
                return m.group(0)       # код: `__init__`, `__call__(…)`
            count += 2
            return m.group(1)

        text = _ASCII_PAIR_RE.sub(ascii_pair, text)
        out: list[str] = []
        pos = 0
        context = self._last2 + text
        shift = len(self._last2)
        for m in _MARK_RE.finditer(text):
            before = text[m.start() - 1] if m.start() else self._last
            after = text[m.end():m.end() + 1]
            if m.group(0) == "**":
                keep = (before.isalnum() or (before != "" and before in ")]")) and (after.isalnum() or after == "(")
                if not keep and before == " " and after == " ":
                    # OOD: бос орынмен жазылған дәреже `i ** 2`, `(a + b) ** 2` — екі жағында ASCII операнд.
                    # Қалың мәтін `**сөз**` жабысып жазылады, ал кирилл прозадағы жалқы ` ** ` бұрынғыдай алынады.
                    left = context[shift + m.start() - 2] if shift + m.start() >= 2 else ""
                    right = text[m.end() + 1:m.end() + 2]
                    keep = ((_ascii_word(left) or (left != "" and left in ")]"))
                            and (_ascii_word(right) or right == "("))
            else:
                keep = _ascii_word(before) or _ascii_word(after)
            if keep:
                continue
            out.append(text[pos:m.start()])
            pos = m.end()
            count += 1
        out.append(text[pos:])
        return "".join(out), count

    def _emit(self, text: str) -> str:
        if text:
            self._out.append(text)
            self._last = text[-1]
            self._last2 = (self._last2 + text)[-2:]
        return text

    def _process(self, piece: str, *, final: bool) -> str:
        buf = self._held + piece
        self._held = ""
        if not final and self._pack is not None and self._pack.allow_code_blocks and buf.count("`") % 2:
            # Phase C: жабылмаған `код` аралығы (≤ _MAX_CODE_HOLD) келесі бөлікті күтеді — бөлік шекарасында бөлінген
            # `**kwargs` те `preserve_spans`-қа бүтін түседі. Тым ұзын болса, бұрынғыдай шығарылады.
            tick = buf.rfind("`")
            if len(buf) - tick <= _MAX_CODE_HOLD:
                buf, self._held = buf[:tick], buf[tick:]
                return self._emit(self._clean(buf))
        if not final and buf.endswith("** "):
            # ` ** ` бөлік соңында: оң операнд келгенше ұсталады (`i ** ` + `2`).
            cut = len(buf) - 3
            buf, self._held = buf[:cut], buf[cut:]
            return self._emit(self._clean(buf))
        if not final:
            angle = buf.rfind("<", max(0, len(buf) - len(_ROUTE_TAGS[1])))
            if angle >= 0 and any(tag.startswith(buf[angle:]) and tag != buf[angle:] for tag in _ROUTE_TAGS):
                buf, self._held = buf[:angle], buf[angle:]
                return self._emit(self._clean(buf))
            match = _TAIL_RE.search(buf)
            if match:
                tail = match.group(0)
                # Ұзын латын сөзден тек белгі бола алатын соңғы бөлігі ұсталады («WARM_SC» → «WARM_SCAFFOLD»).
                for start in range(len(tail)):
                    if start and tail[start - 1].isalnum():
                        continue    # сөздің ортасынан басталатын «белгі» — белгі емес
                    if _could_grow(tail[start:]):
                        cut = match.start() + start
                        buf, self._held = buf[:cut], buf[cut:]
                        break
        return self._emit(self._clean(buf))

    def feed(self, piece: str) -> str:
        return self._process(self._visual.feed(piece), final=False)

    def finish(self) -> str:
        return self._process(self._visual.finish(), final=True)
