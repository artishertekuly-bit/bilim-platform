"""Ойынның емтихан банкіне көпірі (D102): сол процестегі `ExaminerService`.

Ойын тест сұрағын емтихан сервисінің гибридті іздеуімен алады: метадерек → вектор → жетпесе ғана оқулық § мәтінінен
генерация (дәлелі `reference_context`-те). Генерацияны да, `examiner.questions`-ке жазуды да examiner_svc жасайды;
ойын емтихан кестелеріне жазбайды, сұрақтың мазмұнын тек оқу көпірі (`games.examiner_*` функциялары) арқылы оқиды
(D68). Ойынның examiner-ге тәуелділігі тек осы файлда.
"""

from __future__ import annotations

from typing import Any

from ..examiner.session.errors import ExaminerError
from ..examiner.session.grading import AnswerInvalid, check_answer
from ..examiner.session.practice import PracticeEntry
from ..examiner.session.service import on_demand_daily_limit, on_demand_enabled

GAME_TIERS: tuple[str, ...] = ("X1", "X2")   # көпір (games.examiner_mcq_pool) де тек осы санаттарды береді


async def examiner_service() -> Any:
    """Процестің ортақ ExaminerService-і (емтихан API-ымен бір пул). Ашылмаса — ExaminerError (503)."""
    from ..examiner.session.api import get_service

    return await get_service()


__all__ = ["GAME_TIERS", "AnswerInvalid", "ExaminerError", "PracticeEntry", "check_answer", "examiner_service",
           "on_demand_daily_limit", "on_demand_enabled"]
