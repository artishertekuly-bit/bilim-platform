"""Оқушының сыныбы (D107, аудиттің 2.2-бөлімі): `public.profiles.grade`, оқушы баптауларда өзі көрсетеді.

Бұрын сынып платформаның еш жерінде сақталмайтын: тьютор 5- мен 11-сынып оқушысына бірдей тілмен жауап беретін,
ал «бүкіл пән» емтиханы 5-сынып оқушысына 9-сыныптың тақырыбын беретін. Баған әлі көшірілмеген, рұқсат жоқ не
сынып көрсетілмеген болса — None: әр сервис бұрынғыдай (сыныпсыз) жұмыс істейді.
"""

from __future__ import annotations

import logging
from typing import Any

import asyncpg

logger = logging.getLogger("bilim.student_grade")

MIN_GRADE, MAX_GRADE = 1, 11
STUDENT_GRADE_SQL = "select grade::int from public.profiles where user_id = $1::uuid"


def clean_grade(value: Any) -> int | None:
    try:
        grade = int(value)
    except (TypeError, ValueError):
        return None
    return grade if MIN_GRADE <= grade <= MAX_GRADE else None


async def student_grade(conn: Any, student_id: str, *, label: str | None = None) -> int | None:
    """`conn` — пул не қосылым (`fetchval`). Қате болса (баған жоқ, рұқсат жоқ) — None, сұраныс құламайды.
    `label` — сұраудың белгісі (`/* tutor:grade */`), өлшеу мен тесттер үшін."""
    sql = f"/* {label} */ {STUDENT_GRADE_SQL}" if label else STUDENT_GRADE_SQL
    try:
        return clean_grade(await conn.fetchval(sql, student_id))
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError) as exc:
        logger.debug("student grade unavailable: %s", type(exc).__name__)
        return None


def grade_band(grade: int | None) -> str | None:
    """Тьютор жауабының деңгейі: 5–6 (1–4 де осында), 7–9, 10–11."""
    if grade is None:
        return None
    if grade <= 6:
        return "5-6"
    return "7-9" if grade <= 9 else "10-11"
