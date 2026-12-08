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

from . import visuals as V
from .prompts import INTERNAL_LABELS

_ROUTE_WORDS = ("scenario=", "voice=", "style=")
_LABEL_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:" + "|".join(re.escape(label) for label in INTERNAL_LABELS) + r")(?![A-Za-z0-9_])[ \t]*:?[ \t]*"
)
_ROUTE_RE = re.compile(r"(?<![A-Za-z])(?:scenario|voice|style)=[A-Za-z0-9_]*;?[ \t]*|</?route>[ \t]*")
_ROUTE_TAGS = ("<route>", "</route>")
_MARKDOWN_RE = re.compile(r"\*\*|__")
_TAIL_RE = re.compile(r"[A-Za-z0-9_=*]+$")
_MAX_HOLD = max(len(label) for label in INTERNAL_LABELS) + len("scenario=") + 4


def _could_grow(tail: str) -> bool:
    """`tail` келесі бөлікпен бірге белгіге, маршрут фрагментіне не `**`/`__` жұбына айналуы мүмкін бе."""
    if not tail or len(tail) > _MAX_HOLD:
        return False
    if tail.endswith(("*", "_")):
        return True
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

    def __init__(self) -> None:
        self._visual = V.VisualTagFilter()
        self._held = ""
        self._out: list[str] = []
        self.label_stripped = 0

    @property
    def ids(self) -> list[str]:
        return self._visual.ids

    @property
    def text(self) -> str:
        return "".join(self._out)

    def _clean(self, text: str) -> str:
        text, labels = _LABEL_RE.subn("", text)
        text, routes = _ROUTE_RE.subn("", text)
        text, marks = _MARKDOWN_RE.subn("", text)
        self.label_stripped += labels + routes + marks
        return text

    def _emit(self, text: str) -> str:
        if text:
            self._out.append(text)
        return text

    def _process(self, piece: str, *, final: bool) -> str:
        buf = self._held + piece
        self._held = ""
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
