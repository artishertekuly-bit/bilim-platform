"""D104: ойындағы тапсырманың пішіні — тест қана емес, емтиханның код тексеретін форматтары да.

Тексеру — емтиханның код тексерушісі (`exam_bank` көпірі арқылы, $0, бірден). Гибрид форматтың тек код бөлігі:
дұрыс/бұрыс — шешім (`verdict`), басымдық — рет (`ranking`); түзету мен негіздеме ойында сұралмайды (оларды ЖИ
бағалайды, ал тірі ойынның таймері оны күтпейді). Кілт тек сервер күйінде; раунд жабылған соң шешімі (`solution`)
ашылады.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .exam_bank import AnswerInvalid, check_answer

TASK_FORMATS: tuple[str, ...] = ("mcq", "matching", "sequence", "error_step", "true_false_fix", "formula_builder",
                                 "slider", "priority")
# Жауаптың ойынға керек өрісі (журнал мен емтихан жағына жазылатын пішін).
ANSWER_FIELDS: dict[str, str] = {
    "mcq": "option_id", "matching": "pairs", "sequence": "order", "error_step": "step_id",
    "true_false_fix": "verdict", "formula_builder": "placement", "slider": "value", "priority": "ranking",
}
# Тесттен ұзағырақ ойланатын форматтар: жауап уақыты осыншаға көбейтіледі.
TIME_FACTOR: dict[str, float] = {"matching": 1.5, "sequence": 1.5, "error_step": 1.5, "priority": 1.5,
                                 "formula_builder": 1.5, "slider": 1.5}


def is_task(fmt: str | None) -> bool:
    """Тест емес, бірақ ойында код тексеретін формат (ескі `escape_step` пен `true_false_fix` кэші — тест пішінді)."""
    return fmt in TASK_FORMATS and fmt != "mcq"


def time_factor(fmt: str | None) -> float:
    return TIME_FACTOR.get(fmt or "mcq", 1.0)


def normalize_answer(fmt: str, answer: Any) -> dict[str, Any]:
    """Ойыншы жіберген жауаптан тек форматқа керек өріс. Объект болмаса не өріс жоқ — AnswerInvalid."""
    if not isinstance(answer, Mapping):
        raise AnswerInvalid("answer объект болуы керек")
    field = ANSWER_FIELDS.get(fmt)
    if field is None or field not in answer:
        raise AnswerInvalid(f"Жауапта «{field}» жоқ")
    return {field: answer[field]}


def grade_task(fmt: str, content: Mapping[str, Any], key: Mapping[str, Any], answer: Mapping[str, Any]) -> bool:
    """Код тексеруі. Пішіні қате — AnswerInvalid (ойында 422)."""
    if fmt == "true_false_fix":
        verdict = answer.get("verdict")
        if not isinstance(verdict, bool):
            raise AnswerInvalid("verdict true не false болуы керек")
        return verdict is bool(key.get("is_true"))
    if fmt == "priority":
        ranking = answer.get("ranking")
        ids = [str(o.get("id")) for o in content.get("options") or []]
        if not isinstance(ranking, list) or sorted(map(str, ranking)) != sorted(ids):
            raise AnswerInvalid("ranking барлық нұсқаны бір-бір реттен қамтуы керек")
        accepted = [[str(x) for x in item] for item in key.get("accepted_rankings") or []]
        return [str(x) for x in ranking] in accepted
    return bool(check_answer(fmt, content, key, answer))


def solution(fmt: str, key: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Раунд жабылған соң көрсетілетін шешім (кілттің оқушыға керек бөлігі ғана)."""
    key = key or {}
    if fmt == "matching":
        return {"pairs": list(key.get("pairs") or [])}
    if fmt == "sequence":
        return {"order": list(key.get("order") or [])}
    if fmt == "error_step":
        return {"step_id": key.get("step_id"), "correction": key.get("correction") or ""}
    if fmt == "true_false_fix":
        return {"is_true": bool(key.get("is_true")), "correction": key.get("correction") or ""}
    if fmt == "priority":
        rankings = key.get("accepted_rankings") or []
        return {"ranking": list(rankings[0]) if rankings else []}
    if fmt == "formula_builder":
        return {"placement": dict(key.get("placement") or {})}
    if fmt == "slider":
        return {"accept_min": key.get("accept_min"), "accept_max": key.get("accept_max")}
    if fmt == "mcq":
        return {"option_id": key.get("correct_option_id")}
    return None
