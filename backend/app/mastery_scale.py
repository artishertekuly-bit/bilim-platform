"""Бір меңгеру шкаласы (D107, аудиттің 3.1-бөлімі, MASTERY_BANDS).

Бұрын әр модуль өз шегін жазатын: емтихан `composition.THRESHOLDS` (80/85/75/75), оқу талдауы (`learning_analysis`)
өту шегі 70% пен жолақтар <50 / <65 / <80, тьютор M ∈ [0, 1] шектері (0.30, 0.75), ал ойындар тек ұпай. Мәндер
өзгерген жоқ — олар енді бір жерде тұр, әр модуль осы жерден оқиды, ал дәлелдер журналы (`student_evidence_events`)
көздердің салмағын да осыдан алады.
"""

from __future__ import annotations

# Емтихан деңгейінің «меңгерілді» шегі (bagalau §4.3), пайыз.
LEVEL_THRESHOLDS: dict[int, int] = {1: 80, 2: 85, 3: 75, 4: 75}

# Пайыздық шкала: (жолақ, жоғарғы шегі — қоса емес). Соңғысынан жоғарысы — STABLE_BAND.
MASTERY_BANDS: tuple[tuple[str, float], ...] = (
    ("needs_immediate_review", 50.0),
    ("needs_review", 65.0),
    ("developing", 80.0),
)
STABLE_BAND = "stable"
UNKNOWN_BAND = "unknown"
PASS_PERCENT = 70.0          # бір әрекет (mini quiz, тест) «өтті» деп саналатын шек

# Тьютор түйінінің M ∈ [0, 1] шектері (personarag §5.1).
TUTOR_EXPOSED_MAX = 0.30
TUTOR_MASTERED_MIN = 0.75

# Дәлелдер журналындағы көздің салмағы: емтихан — ресми, тьютор — оқу диалогы, ойын — жаттығу (D3: ойын ресми
# бағаға кірмейді, журналға ғана жазылады).
EVIDENCE_WEIGHTS: dict[str, float] = {"exam": 1.00, "tutor": 0.70, "game": 0.25}
EXAM_CORRECT_MIN_SCORE = 3   # s ≥ 3 (0–4) — тапсырма «дұрыс» (bagalau «қатесіз» шарты)


def band_for(percent: float | None) -> str:
    if percent is None:
        return UNKNOWN_BAND
    for name, upper in MASTERY_BANDS:
        if percent < upper:
            return name
    return STABLE_BAND


def passed(percent: float | None) -> bool:
    return percent is not None and percent >= PASS_PERCENT
