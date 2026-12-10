"""GAP-Core Phase C: біріктірілген `meta["gap"]` v1 және `resolved_next_turn` (docs/GAP_CORE_SPEC_KK.md §4).

Phase A (`gap_targets`), Phase B (`gap_diagnostics`, `gap_validation`) нәтижелері бір конвертке жиналады. Тек
детерминистік кодтар мен id-лер: оқушы мәтіні (тіпті fuzzy-дің бүктелген сөзі де) кірмейді, көлемі ≤ 1 KB.

`pending_gaps` диалог күйінде (FINALIZE-тың өз statement-і, қосымша SQL жоқ) келесі қадамға өтеді; келесі қадам
оларды бағалап, өз `meta.gap.prev`-іне жазады (RESOLVED / UNRESOLVED / RECURRENCE). RSR мен RR `tutor.messages.meta`
бойынша read-only SQL-мен есептеледі, миграциясыз.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .engine import is_minimal_reply
from .tags import _FATIGUE_MARKERS, _has

if TYPE_CHECKING:
    from .contracts import DecisionPlan, DomainPack, Gap, TurnDiagnostics
    from .engine import Tags

TRACE_VERSION = 1
MAX_TRACE_BYTES = 1024
MAX_EVENTS = 8
MAX_PENDING = 6
MAX_EVIDENCE_CHARS = 48
MAX_DROPPED = 4
STATUS_RANK = {"RESOLVED": 0, "UNRESOLVED": 1, "RECURRENCE": 2}
# Әрекет кодтары: стратегияға тәуелділері DecisionPlan-нан алынады.
FIXED_ACTIONS = {
    "FOCUS_INVERSION": "SWAP_TARGETS", "LEXICAL_MISS": "FUZZY_TARGET",
    "OVER_QUESTIONED": "NO_QUESTION", "REPETITION_RISK": "ANTI_REPEAT",
}
REASK_INTENTS = frozenset({"FACT_LOOKUP", "TOPIC_EXPLORE"})
_NON_CODE_RE = re.compile(r"[^\x21-\x7e]+")


def safe_evidence(evidence: str) -> str:
    """Тек ASCII код: кириллица/бос орын (оқушы сөзінің бүктелген түрі «fuzzy:рсеимен->53») «*»-ге ауысады."""
    return _NON_CODE_RE.sub("*", evidence or "")[:MAX_EVIDENCE_CHARS]


def _action(gap: Gap, decision: DecisionPlan | None) -> str | None:
    if gap.subtype in FIXED_ACTIONS and not (decision is not None and decision.strategy == "HOLD"
                                             and gap.cls == "COMMUNICATION"):
        return FIXED_ACTIONS[gap.subtype]
    return decision.strategy if decision is not None else None


def _gap_target(gap: Gap, diag: TurnDiagnostics) -> int | None:
    return diag.focal if gap.cls != "SYSTEM" or gap.subtype != "LEXICAL_MISS" else _fuzzy_target(gap.evidence)


def _fuzzy_target(evidence: str) -> int | None:
    tail = (evidence or "").rsplit("->", 1)[-1]
    return int(tail) if tail.isdigit() else None


def pending_from(diag: TurnDiagnostics | None) -> list[dict[str, Any]]:
    """Келесі қадамда бағаланатын GAP-тар: {c: класс, s: subtype, t: мақсат}. Мәтін жоқ."""
    if diag is None:
        return []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for gap in diag.gaps:
        if (gap.cls, gap.subtype) in seen:
            continue
        seen.add((gap.cls, gap.subtype))
        out.append({"c": gap.cls, "s": gap.subtype, "t": _gap_target(gap, diag)})
    return out[:MAX_PENDING]


def resolve_prev(pending: Any, *, current: TurnDiagnostics | None, tags: Tags, text: str) -> dict[str, str]:
    """Алдыңғы қадамның GAP-тары шешілді ме (спец §4):
    * қайталанса (сол subtype; Cognitive-те — сол мақсатта) → RECURRENCE;
    * Communication — хабарлама бос/минимал не шаршау белгісі болса UNRESOLVED, әйтпесе RESOLVED;
    * Cognitive — сол мақсатта `error_type` NONE не ACTIVE_CLAIM болса RESOLVED;
    * System — оқушы сол мақсатты қайта сұраса UNRESOLVED.
    Бір subtype бірнеше рет болса — ең нашар күйі."""
    if not isinstance(pending, list):
        return {}
    now = {(g.cls, g.subtype) for g in (current.gaps if current is not None else ())}
    focal = current.focal if current is not None and current.focal is not None else tags.focal_node
    out: dict[str, str] = {}
    for item in pending[:MAX_PENDING]:
        if not isinstance(item, Mapping):
            continue
        cls, subtype, target = str(item.get("c") or ""), str(item.get("s") or ""), item.get("t")
        if not subtype:
            continue
        same_target = target is None or target == focal
        if (cls, subtype) in now and (cls != "COGNITIVE" or same_target):
            status = "RECURRENCE"
        elif cls == "COMMUNICATION":
            status = "UNRESOLVED" if is_minimal_reply(text) or _has(text, _FATIGUE_MARKERS) else "RESOLVED"
        elif cls == "COGNITIVE":
            ok = same_target and (tags.error_type == "NONE" or tags.evidence_mode == "ACTIVE_CLAIM")
            status = "RESOLVED" if ok else "UNRESOLVED"
        else:
            reask = target is not None and target == focal and tags.intent in REASK_INTENTS
            status = "UNRESOLVED" if reask else "RESOLVED"
        if STATUS_RANK[status] >= STATUS_RANK.get(out.get(subtype, "RESOLVED"), 0):
            out[subtype] = status
    return out


def build_trace(
    *,
    subject: str | None,
    pack: DomainPack,
    modes: Mapping[str, str],
    diag: TurnDiagnostics | None,
    decision: DecisionPlan | None,
    scenario: str,
    targets_applied: bool,
    chunks: int,
    per_target: Mapping[int, int],
    visual_dropped: Mapping[str, str],
    validation_flags: Sequence[str],
    prev: Mapping[str, str],
) -> dict[str, Any]:
    events = [
        {"stage": "diagnostics", "gap_class": g.cls, "gap_subtype": g.subtype, "evidence": safe_evidence(g.evidence),
         "action": _action(g, decision)}
        for g in (diag.gaps if diag is not None else ())
    ][:MAX_EVENTS]
    targets = [t.node_id for t in diag.targets] if diag is not None else []
    trace: dict[str, Any] = {
        "v": TRACE_VERSION, "subject": subject, "pack": f"{pack.key}@{TRACE_VERSION}", "modes": dict(modes),
        "events": events,
        "decision": {
            "strategy": decision.strategy if decision is not None else None, "scenario": scenario,
            "max_questions": decision.questions.max_questions if decision is not None else None,
            "hold": decision.questions.hold_answer if decision is not None else False,
            "targets": targets,
        },
        "knowledge": {
            "chunks": chunks, "per_target": {str(k): v for k, v in list(per_target.items())[:4]},
            "visual_dropped": dict(list(visual_dropped.items())[:MAX_DROPPED]),
        },
        "validation_flags": list(dict.fromkeys(validation_flags))[:6],
        "shadow": _shadow(modes, diag, decision, targets_applied),
        "prev": dict(prev),
    }
    return fit(trace)


def _shadow(modes: Mapping[str, str], diag: TurnDiagnostics | None, decision: DecisionPlan | None,
            targets_applied: bool) -> dict[str, Any]:
    """Есептелген, бірақ қолданылмаған шешімдер (shadow режимі): RSR-дың «әрекет жасалмаған» тобы."""
    out: dict[str, Any] = {}
    if modes.get("targets") == "shadow" and diag is not None and diag.pair is not None and not targets_applied:
        out["targets"] = [t.node_id for t in diag.targets]
    if modes.get("diagnostics") == "shadow" and decision is not None and decision.notes:
        out["notes"] = len(decision.notes)
    if modes.get("validation") == "shadow":
        out["validation"] = True
    return out


def size(trace: Mapping[str, Any]) -> int:
    return len(json.dumps(trace, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def fit(trace: dict[str, Any]) -> dict[str, Any]:
    """≤ 1 KB: алдымен evidence, содан кейін артық оқиғалар мен тасталған суреттер қысқарады."""
    if size(trace) <= MAX_TRACE_BYTES:
        return trace
    for event in trace["events"]:
        event["evidence"] = ""
    while size(trace) > MAX_TRACE_BYTES and trace["knowledge"]["visual_dropped"]:
        trace["knowledge"]["visual_dropped"].popitem()
    while size(trace) > MAX_TRACE_BYTES and len(trace["events"]) > 1:
        trace["events"].pop()
    return trace
