"""GAP-Core Phase B: үш класты диагностика және бір сұрақ саясаты (docs/GAP_CORE_SPEC_KK.md §3.2). LLM жоқ, $0.

`diagnose` бар `engine.Tags`-ты орап алады (engine өзгермейді): тегтен Cognitive GAP, мәтін мен тарихтан детерминистік
Communication GAP, Phase A-ның мақсат шешімінен System GAP. `decide` дайын `TurnPlan`-ға бір `QuestionPolicy`
және жөндеу стратегиясын береді. Белсенді тест ұстауында жауап ұстау ешқашан бұзылмайды (REPEAT/FACT те бұза алмайды).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from .contracts import DecisionPlan, Gap, QuestionPolicy, TurnDiagnostics
from .engine import info_units, is_minimal_reply
from .prompts import (
    ANTI_REPEAT_NOTE,
    DIRECT_ANSWER_SCENARIOS,
    FACTS_NOTE,
    HOLD_NOTE,
    NO_QUESTION_NOTE,
    NO_TEXTBOOK_SCENARIOS,
    POLICY_NO_QUESTION_NOTE,
    REPAIR_AVOID_NOTE,
    REPAIR_NOTE,
)
from .tags import _DEMAND_MARKERS, _FATIGUE_MARKERS, _has

if TYPE_CHECKING:
    from .engine import Tags

REPEAT_MARKERS = (
    "түсінбедім", "түсінбей тұрмын", "түсінбей қалдым", "түсініксіз", "қайта түсіндір", "тағы түсіндір",
    "қайтадан түсіндір", "түсінгем жоқ", "түсінген жоқпын",
    "не понял", "не поняла", "непонятно", "не понятно", "объясни еще раз", "объясни ещё раз",
    "еще раз объясни", "ещё раз объясни",
    "didn't understand", "did not understand", "don't understand", "explain again",
    # OOD F4 (2026-12-10): шатасу мен қарапайымдату сұрауы. Тек өтініш тұлғасы: «қарапайым халық», «салықты
    # жеңілдетіп» сияқты тарихи сөз тіркестері іске қосылмайды; болымсыз «шатаспадым», «түсіндім» — сәйкес емес.
    "шатасып кеттім", "шатасып қалдым", "шатасып тұрмын", "шатастым", "шатастырдым", "түк ұқпадым", "ұқпадым",
    "ұқпай тұрмын", "ұқпай қалдым", "ұғынбадым", "қарапайым айт", "қарапайым тілмен", "қарапайым сөзбен",
    "қарапайым мысал", "қарапайым түсіндір", "қарапайымырақ", "қарапайымдап", "жеңілдетіп айт",
    "жеңілдетіп түсіндір", "жеңілдетші", "оңайырақ айт", "оңайырақ түсіндір", "оңайырақ тілмен",
    "не догоняю", "запутался", "запуталась", "попроще", "объясни проще", "проще объясни",
    "проще можно", "по-простому", "простыми словами",
)
FACT_MARKERS = (*_DEMAND_MARKERS, "нақты факт", "тереңірек түсіндір", "сұрақ қойма", "сұрақсыз", "без вопросов",
                "no questions",
                # OOD F4: нақты дерек/жыл талабы («жалпы сөзсіз», «без воды»); «конкретн» _DEMAND_MARKERS-та бар.
                "жалпы сөзсіз", "жалпылама сөзсіз", "нақты жылдар", "нақты жылын", "нақты дата", "без воды", "конкретные факты", "конкретные даты")
REPETITION_JACCARD = 0.6
MIN_REPEAT_UNITS = 4          # бұдан аз мазмұн бірлігі бар қысқа жауаптар салыстырылмайды
CLARIFY_MAX_WORDS = 4         # «Қалай?», «Не деп тұрсың?» — жауаптың орнына нақтылау сұрағы
SNIPPET_CHARS = 120
_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+")
# Сұрақсыз сценарийлер (scenario guide-тың өзі сұрақ қоймайды) және жөнделмейтін арнайы маршруттар.
NO_QUESTION_SCENARIOS = frozenset({"1", "EMPATHY_HELP"})
SPECIAL_SCENARIOS = frozenset({*NO_TEXTBOOK_SCENARIOS, "EMPATHY", "GENERAL"})


def jaccard(a: str, b: str) -> float | None:
    """Мазмұн бірліктерінің (engine.info_units) Jaccard ұқсастығы; кез келгенінде бірлік аз болса — None."""
    ua, ub = info_units(a), info_units(b)
    if len(ua) < MIN_REPEAT_UNITS or len(ub) < MIN_REPEAT_UNITS:
        return None
    return len(ua & ub) / len(ua | ub)


def similar(a: str, b: str, threshold: float = REPETITION_JACCARD) -> bool:
    value = jaccard(a, b)
    return value is not None and value > threshold


def communication_gaps(text: str, *, tutor_last: str, tutor_history: Sequence[str], intent: str) -> list[Gap]:
    """REPEAT_REQUEST, FACT_DEMAND, OVER_QUESTIONED, REPETITION_RISK — маркерлер диакритикасыз да танылады."""
    gaps: list[Gap] = []
    repeat = _has(text, REPEAT_MARKERS)
    demand = _has(text, FACT_MARKERS)
    if repeat:
        gaps.append(Gap("COMMUNICATION", "REPEAT_REQUEST", "marker:repeat"))
    if demand:
        gaps.append(Gap("COMMUNICATION", "FACT_DEMAND", "marker:demand"))
    if "?" in tutor_last[-300:]:
        stripped = (text or "").strip()
        clarify = (stripped.endswith("?") and len(stripped.split()) <= CLARIFY_MAX_WORDS and intent != "ANSWER")
        reason = ("minimal" if is_minimal_reply(text) else "repeat" if repeat else "demand" if demand
                  else "fatigue" if _has(text, _FATIGUE_MARKERS) else "clarify" if clarify else None)
        if reason is not None:
            gaps.append(Gap("COMMUNICATION", "OVER_QUESTIONED", f"after_question:{reason}"))
    recent = [t for t in tutor_history if t and t.strip()][-2:]
    if len(recent) == 2:
        value = jaccard(recent[0], recent[1])
        if value is not None and value > REPETITION_JACCARD:
            gaps.append(Gap("COMMUNICATION", "REPETITION_RISK", f"jaccard:{value:.2f}"))
    return gaps


def cognitive_gaps(tags: Tags) -> list[Gap]:
    gaps: list[Gap] = []
    if tags.error_type in ("GAP", "MISC"):
        gaps.append(Gap("COGNITIVE", tags.error_type, f"tag:{tags.error_type}"))
    if tags.evidence_mode == "ACTIVE_CLAIM" and tags.arg_depth == "ECHO":
        gaps.append(Gap("COGNITIVE", "SHALLOW_ARGUMENT", "tag:ECHO"))
    return gaps


def diagnose(
    tags: Tags, *, text: str, tutor_last: str, tutor_history: Sequence[str], base: TurnDiagnostics | None = None,
) -> TurnDiagnostics:
    """Phase A-ның мақсаттары мен System GAP-тары сақталады, Cognitive мен Communication қосылады."""
    gaps = [*cognitive_gaps(tags),
            *communication_gaps(text, tutor_last=tutor_last, tutor_history=tutor_history, intent=tags.intent)]
    if base is not None:
        return replace(base, tags=tags, gaps=(*base.gaps, *gaps))
    return TurnDiagnostics(tags=tags, gaps=tuple(gaps))


def _snippet(tutor_last: str) -> str:
    """Алдыңғы жауаптың негізгі (бірінші) сөйлемі: «осыны қайталама» тізімі үшін, тырнақшасыз, қысқа."""
    first = _SENTENCE_RE.split(" ".join((tutor_last or "").split()), maxsplit=1)[0]
    first = first.replace("«", "").replace("»", "").strip()
    return first if len(first) <= SNIPPET_CHARS else first[: SNIPPET_CHARS - 1].rstrip() + "…"


def base_strategy(scenario: str) -> str:
    if scenario in DIRECT_ANSWER_SCENARIOS:
        return "DIRECT"
    if scenario in ("4", "5", "6A", "6B", "10"):
        return "SCAFFOLD"
    if scenario in ("3B", "7", "8"):
        return "HOLD"
    if scenario == "EMPATHY_HELP":
        return "EMPATHY_FACTS"
    return scenario


def decide(diag: TurnDiagnostics, plan: Any, *, tutor_last: str = "") -> DecisionPlan:
    """Бір `QuestionPolicy` және жөндеу стратегиясы. `plan` — service.TurnPlan (scenario, notes, test_hold, options)."""
    subtypes = {g.subtype for g in diag.gaps}
    notes_in = list(plan.notes)
    hold = bool(plan.test_hold) or HOLD_NOTE in notes_in
    forbidden = tuple(plan.options or ())
    targets = tuple(t.node_id for t in diag.targets)
    strategy = base_strategy(plan.scenario)
    base_none = plan.scenario in NO_QUESTION_SCENARIOS or NO_QUESTION_NOTE in notes_in
    notes: list[str] = []

    if plan.scenario in SPECIAL_SCENARIOS:
        # EMPATHY/INJECTION/META/GENERAL: маршруттың өз ережесі; жөндеу ескертпесі берілмейді.
        policy = QuestionPolicy(max_questions=0 if base_none else 1, hold_answer=hold, forbidden=forbidden)
        return DecisionPlan(plan=plan, strategy=strategy, questions=policy, targets=targets)

    if hold:
        # CRITICAL: тест/жауап ұстауын REPEAT_REQUEST та, FACT_DEMAND та бұзбайды. HOLD_NOTE бір бағыттаушы сұрақ
        # талап етеді, сондықтан сұрақ саясаты 1; тек қайталамау ескертпесі қосылады.
        if subtypes & {"REPEAT_REQUEST", "REPETITION_RISK"}:
            notes.append(ANTI_REPEAT_NOTE)
        return DecisionPlan(plan=plan, strategy="HOLD",
                            questions=QuestionPolicy(max_questions=1, hold_answer=True, forbidden=forbidden),
                            targets=targets, notes=tuple(notes))

    max_questions = 0 if base_none else 1
    if "REPEAT_REQUEST" in subtypes:
        strategy, max_questions = "REPAIR_SIMPLIFY", 0
        notes.append(REPAIR_NOTE)
        snippet = _snippet(tutor_last)
        if snippet:
            notes.append(REPAIR_AVOID_NOTE.format(snippet=snippet))
        if "FACT_DEMAND" in subtypes:
            notes.append(FACTS_NOTE)
    elif "FACT_DEMAND" in subtypes:
        strategy, max_questions = "DIRECT_FACTS", 0
        notes.append(FACTS_NOTE)
    if subtypes & {"OVER_QUESTIONED", "REPETITION_RISK"}:
        max_questions = 0
        if ANTI_REPEAT_NOTE not in notes and "REPAIR_SIMPLIFY" != strategy:
            notes.append(ANTI_REPEAT_NOTE)
    if max_questions == 0 and not base_none:
        notes.append(POLICY_NO_QUESTION_NOTE)
    return DecisionPlan(plan=plan, strategy=strategy,
                        questions=QuestionPolicy(max_questions=max_questions, hold_answer=False, forbidden=forbidden),
                        targets=targets, notes=tuple(notes))
