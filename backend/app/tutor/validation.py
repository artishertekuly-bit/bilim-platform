"""GAP-Core Phase B: шығыс тексерісі және сурет сүзгісі (docs/GAP_CORE_SPEC_KK.md §3.2–3.3). LLM жоқ, $0.

* `QuestionGuard` — ағынға төзімді сұрақ сүзгісі. `max_questions == 0` және `enforce` болса, мәтін сөйлем-сөйлеммен
  шығады: «.»/«!» сөйлемі бірден, «?» сөйлемі ұсталады. Ағын соңында соңғы сөйлем сұрақ болса және алдында мазмұнды мәтін
  болса — ол тасталады (QUESTION_TRIMMED). Бүкіл жауап бір сұрақ болса — сақталады (QUESTION_OVERFLOW): бос жауап жоқ.
  `enforce` болмаса (shadow), бәрі бірден өтеді, белгілер соңында сол ережемен есептеледі.
* `validate_reply` — DEFERRAL_PHRASE, REPEAT_SIMILAR.
* `filter_visuals` — сурет промпт чанкына не мақсат атауына байланған ба, § тақырыбы сәйкес пе, пәнге қайшы ма,
  соңғы суреттердің қайталауы ма.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from .aliases import fold_text
from .contracts import DomainPack, ValidationResult
from .diagnostics import similar

if TYPE_CHECKING:
    from .visuals import VisualCandidate

# Сөйлем шекарасы: тыныс белгісі (+ жабылатын тырнақша/жақша), артынан бос орын.
_BOUNDARY_RE = re.compile(r"([.!?…？]+[»\"'”)\]]*)(\s+)")
_QUESTION_END_RE = re.compile(r"[?？][»\"'”)\]]*\s*$")


def _is_question(sentence: str) -> bool:
    return bool(_QUESTION_END_RE.search(sentence))


def split_sentences(text: str) -> list[str]:
    """Сөйлемдер, артындағы бос орнымен бірге (қосындысы — бастапқы мәтін)."""
    out: list[str] = []
    pos = 0
    for m in _BOUNDARY_RE.finditer(text):
        out.append(text[pos:m.end()])
        pos = m.end()
    if pos < len(text):
        out.append(text[pos:])
    return out


def count_questions(text: str) -> int:
    return sum(1 for s in split_sentences(text) if "?" in s or "？" in s)


def analyze_questions(text: str, max_questions: int) -> tuple[str, tuple[str, ...]]:
    """Ағынсыз эталон: (сүзілген мәтін, белгілер). QuestionGuard-тың нәтижесі осымен бірдей."""
    flags: list[str] = []
    if max_questions != 0:
        if count_questions(text) > max_questions:
            flags.append("QUESTION_OVERFLOW")
        return text, tuple(flags)
    sentences = split_sentences(text)
    cut = len(sentences)
    while cut > 0 and (not sentences[cut - 1].strip() or _is_question(sentences[cut - 1])):
        cut -= 1
    tail = sentences[cut:]
    head = "".join(sentences[:cut])
    if any(s.strip() for s in tail):
        if head.strip():
            flags.append("QUESTION_TRIMMED")
            text = head
        else:
            flags.append("QUESTION_OVERFLOW")
    if "QUESTION_OVERFLOW" not in flags and count_questions(text) > 0:
        flags.append("QUESTION_OVERFLOW")   # сұрақ жауаптың ортасында қалды
    return text, tuple(flags)


class QuestionGuard:
    """ReplyFilter-дан кейін тұрады: `feed` тазартылған бөлікті алады, клиентке баратынын қайтарады."""

    def __init__(self, max_questions: int, *, enforce: bool) -> None:
        self.max_questions = max_questions
        self.enforce = enforce and max_questions == 0
        self._buf = ""          # аяқталмаған ағымдағы сөйлем
        self._pending = ""      # ұсталған сұрақ сөйлем(дер)і
        self._out: list[str] = []
        self._full: list[str] = []   # сүзгіге дейінгі толық мәтін (shadow белгілері үшін)
        self.flags: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        return "".join(self._out)

    def _emit(self, parts: Iterable[str]) -> str:
        chunk = "".join(parts)
        if chunk:
            self._out.append(chunk)
        return chunk

    def feed(self, piece: str) -> str:
        if not piece:
            return ""
        self._full.append(piece)
        if not self.enforce:
            return self._emit([piece])
        self._buf += piece
        released: list[str] = []
        while True:
            m = _BOUNDARY_RE.search(self._buf)
            if m is None:
                break
            sentence, self._buf = self._buf[:m.end()], self._buf[m.end():]
            if _is_question(sentence):
                self._pending += sentence
                continue
            released += [self._pending, sentence]   # сұрақтан кейін мазмұн келді: ол соңғы емес
            self._pending = ""
        return self._emit(released)

    def finish(self) -> str:
        full = "".join(self._full)
        if not self.enforce:
            self.flags = analyze_questions(full, self.max_questions)[1]
            return ""
        rest, self._buf = self._buf, ""
        if rest.strip() and not _is_question(rest):
            released = self._emit([self._pending, rest])
            self._pending = ""
            self.flags = ("QUESTION_OVERFLOW",) if count_questions(self.text) else ()
            return released
        tail = self._pending + rest
        self._pending = ""
        flags: list[str] = []
        released = ""
        if tail.strip():
            if self.text.strip():
                flags.append("QUESTION_TRIMMED")
            else:
                released = self._emit([tail])
                flags.append("QUESTION_OVERFLOW")
        if "QUESTION_OVERFLOW" not in flags and count_questions(self.text):
            flags.append("QUESTION_OVERFLOW")
        self.flags = tuple(flags)
        return released


# ------------------------------------------------------------------ жауаптан кейінгі тексерістер

DEFERRAL_MARKERS = (
    "келесі тақырып", "келесі сабақ", "кейін ораламыз", "кейін оралайық", "кейінірек айтамын",
    "в следующей теме", "на следующем уроке", "в следующий раз", "next topic", "next lesson",
)
_DEFERRAL_FOLDED = tuple(fold_text(m) for m in DEFERRAL_MARKERS)
# 5-сценарий («кейін ораламыз») мен 9-сценарий («Келесі тақырып» көпірі) кейінге сілтеуді өздері талап етеді.
DEFERRAL_ALLOWED_SCENARIOS = frozenset({"5", "9"})


def deferral_phrase(text: str) -> bool:
    low = " ".join((text or "").lower().split())
    return any(m in low for m in DEFERRAL_MARKERS) or any(m in fold_text(low) for m in _DEFERRAL_FOLDED)


def validate_reply(reply: str, *, scenario: str, previous_tutor: str = "",
                   question_flags: Sequence[str] = ()) -> ValidationResult:
    flags = list(question_flags)
    if scenario not in DEFERRAL_ALLOWED_SCENARIOS and deferral_phrase(reply):
        flags.append("DEFERRAL_PHRASE")
    if previous_tutor and similar(reply, previous_tutor):
        flags.append("REPEAT_SIMILAR")
    return ValidationResult(flags=tuple(dict.fromkeys(flags)))


# ------------------------------------------------------------------ сурет сүзгісі (Knowledge Orchestrator)

_TITLE_RE = re.compile(r"Тақырып:\s*([^|\]]+)")
_PARA_RE = re.compile(r"§\s*\d+(?:\s*[-–—]\s*\d+)?\.?\s*")
_WORD_RE = re.compile(r"[^\W\d_]{4,}")


def chunk_title(content: str) -> str | None:
    """Чанк басындағы «[Оқулық: … | Тақырып: §7-8. …]» тақырыбы (§ нөмірісіз)."""
    head = (content or "").lstrip()
    if not head.startswith("[") or "]" not in head[:600]:
        return None
    m = _TITLE_RE.search(head[: head.index("]")])
    title = _PARA_RE.sub("", m.group(1)).strip() if m else ""
    return title or None


def _stems(text: str) -> set[str]:
    return {w[:5] for w in _WORD_RE.findall(fold_text(text or ""))}


def _aligned(context: str, titles: Sequence[str]) -> bool:
    """§ тақырыбы промпт чанкының тақырыбымен сәйкес пе: бірдей не мазмұнды сөз түбірлерінің ≥ жартысы ортақ."""
    mine = _stems(context)
    if not mine:
        return True
    for title in titles:
        theirs = _stems(title)
        if theirs and len(mine & theirs) * 2 >= min(len(mine), len(theirs)):
            return True
    return False


def _names_overlap(candidate: VisualCandidate, names: Sequence[str]) -> bool:
    wanted = {fold_text(n).strip() for n in names if n and n.strip()}
    if not wanted:
        return False
    own = [fold_text(candidate.title), *(fold_text(e) for e in candidate.entities)]
    return any(w in o for w in wanted for o in own)


def filter_visuals(
    candidates: Sequence[VisualCandidate],
    *,
    prompt_ids: Sequence[str],
    prompt_titles: Sequence[str] = (),
    target_names: Sequence[str] = (),
    query_texts: Sequence[str] = (),
    pack: DomainPack | None = None,
    recent_ids: Sequence[str] = (),
) -> tuple[list[VisualCandidate], dict[str, str]]:
    """(қалғандары, {id: себеп}). Себептер: RECENT_DUPLICATE, NOT_PROMPT_LINKED, CONTEXT_MISMATCH, POLARITY:…"""
    kept: list[VisualCandidate] = []
    dropped: dict[str, str] = {}
    linked_ids = set(prompt_ids)
    recent = set(recent_ids)
    titles = [t for t in prompt_titles if t]
    for cand in candidates:
        chunk_linked = cand.chunk_id is not None and cand.chunk_id in linked_ids
        if cand.id in recent:
            dropped[cand.id] = "RECENT_DUPLICATE"
        elif not chunk_linked and not _names_overlap(cand, target_names):
            dropped[cand.id] = "NOT_PROMPT_LINKED"
        elif not chunk_linked and cand.context and titles and not _aligned(cand.context, titles):
            dropped[cand.id] = "CONTEXT_MISMATCH"
        else:
            conflict = pack.visual_conflict(f"{cand.title} {cand.context or ''}", query_texts) if pack else None
            if conflict:
                dropped[cand.id] = conflict
            else:
                kept.append(cand)
    return kept, dropped
