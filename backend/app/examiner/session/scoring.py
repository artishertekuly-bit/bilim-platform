"""Деңгей балы мен сессия нәтижесі (bagalau §4.2–§4.3).

`P = Σs / (4·n) × 100`, мұндағы `n` — X1 мен X2 тапсырмаларының саны. X3 деңгей балына кірмейді:
ол тек X1 мен X2-ден «қатесіз» (әр тапсырмада `s ≥ 3`) өткенге беріледі (D10, D13).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

from .composition import THRESHOLDS

PASS_SCORE = 3  # «Қатесіз» шарты: s ≥ 3 (D13)
# D107: 3-деңгейде бір D-тапсырмасының 1 балы P3-ті 8.75 пунктке жылжытатын (0.7 · 1/8). D блогында ЖИ бағалайтын
# 2 тапсырма ғана, сондықтан салмақ теңестірілді: 1 балл енді P3-ті 6.9 пунктке жылжытады.
P3_WEIGHT_D = 0.55
P3_WEIGHT_A = 0.45
ABANDONED_REASON = "Сессия аяқталмады: жауап берілмеген тапсырмалар 0 балмен есептелді."


@dataclass(frozen=True)
class GradedItem:
    tier: str
    format: str
    block: str | None
    s: int | None  # None — әлі бағаланбаған
    is_final: bool = True


@dataclass(frozen=True)
class FormatScore:
    format: str
    block: str | None
    tasks: int
    score: int
    max: int


@dataclass(frozen=True)
class LevelScore:
    p: float
    mastered: bool
    threshold: int
    breakdown: tuple[FormatScore, ...]
    score: int
    max: int
    x3_status: str
    x3_reason: str | None
    part_d: float | None = None
    part_a: float | None = None
    is_final: bool = True
    x3_rating_valid: bool = True
    p_low: float | None = None      # D107: 95% Wilson аралығы, пайыз
    p_high: float | None = None


# D107 (аудит 2.4): 10 тапсырмадан алынған P-дің 95% аралығы ±25 пункттей. Бір сессиядағы 85% «меңгерілді»
# дегенге жеткіліксіз: белгі аралықтың төменгі шегі межеден асқанда не межеден екі тәуелсіз сессия асқанда қойылады.
WILSON_Z = 1.96


def wilson_interval(k: float, n: int, z: float = WILSON_Z) -> tuple[float, float]:
    """`k` сәттілік (бөлшек болуы мүмкін: Σs/4) `n` әрекеттен; (төменгі, жоғарғы) шек 0..1."""
    if n <= 0:
        return 0.0, 1.0
    p = min(1.0, max(0.0, k / n))
    z2 = z * z
    denom = 1 + z2 / n
    centre = (p + z2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def wilson_lower_bound(k: float, n: int, z: float = WILSON_Z) -> float:
    return wilson_interval(k, n, z)[0]


def x3_eligible(items: Sequence[GradedItem]) -> bool:
    base = [item for item in items if item.tier != "X3"]
    return bool(base) and all(item.s is not None and item.s >= PASS_SCORE for item in base)


def level_score(level: int, items: Sequence[GradedItem], *, x3_available: bool = True,
                prior_mastered: bool = False) -> LevelScore:
    """`prior_mastered` (D107): осы деңгейде бұрын межеден асқан басқа сессия бар ма."""
    base = [item for item in items if item.tier != "X3"]
    if not base or any(item.s is None for item in base):
        raise ValueError("Барлық X1/X2 тапсырмасы бағаланбаған")
    score = sum(item.s or 0 for item in base)
    maximum = 4 * len(base)
    part_d: float | None = None
    part_a: float | None = None
    if level == 3:
        a_items = [item for item in base if item.block == "A"]
        d_items = [item for item in base if item.block == "D"]
        if not a_items or not d_items:
            raise ValueError("3-деңгейде A және D блоктарының екеуі де болуы керек")
        part_a = round(sum(item.s or 0 for item in a_items) / (4 * len(a_items)), 4)
        part_d = round(sum(item.s or 0 for item in d_items) / (4 * len(d_items)), 4)
        p = round((P3_WEIGHT_D * part_d + P3_WEIGHT_A * part_a) * 100.0, 2)
    else:
        p = round(score / maximum * 100, 2)
    threshold = THRESHOLDS[level]

    breakdown: dict[tuple[str, str | None], list[int]] = {}
    for item in base:
        breakdown.setdefault((item.format, item.block), []).append(item.s or 0)
    rows = tuple(FormatScore(fmt, block, len(scores), sum(scores), 4 * len(scores))
                 for (fmt, block), scores in breakdown.items())

    x3 = [item for item in items if item.tier == "X3"]
    x3_rating_valid = True
    if x3 and x3[0].s is not None:
        if any((item.s or 0) < PASS_SCORE for item in base):
            # D37: мұғалім бағаны 3-тен төмен түсірсе, X3 рейтингке саналмайды.
            x3_rating_valid = False
        status, reason = ("passed", None) if x3[0].s >= PASS_SCORE else ("failed", None)
    elif not x3_eligible(items):
        status, reason = "not_eligible", "Ашылу үшін әр тапсырма кемінде 3 балл алуы керек."
    elif not x3_available:
        status, reason = "not_eligible", "Деңгей боссының сұрағы банкте әлі жоқ."
    else:
        raise ValueError("X3 тапсырмасы бағаланбаған")
    low, high = wilson_interval(p / 100 * len(base), len(base))
    return LevelScore(
        p=p,
        mastered=mastery_confirmed(p, low * 100, threshold, prior_mastered),
        threshold=threshold,
        breakdown=rows,
        score=score,
        max=maximum,
        x3_status=status,
        x3_reason=reason,
        part_d=part_d,
        part_a=part_a,
        is_final=all(item.is_final for item in items),
        x3_rating_valid=x3_rating_valid,
        p_low=round(low * 100, 2),
        p_high=round(high * 100, 2),
    )


def mastery_confirmed(p: float, p_low: float, threshold: int, prior_mastered: bool) -> bool:
    """D107: аралықтың төменгі шегі межеден асты, не P межеден асты және бұрын да асқан (екі тәуелсіз сессия)."""
    # Қазіргі n = 15/10/10/3 кезінде p_low ≥ шек орындалмайды (100%: 79.6/72.2/72.2/43.8) — әдейі, bagalau §4.3, D107.
    return p_low >= threshold or (p >= threshold and prior_mastered)


def abandoned_level_score(level: int, items: Sequence[GradedItem], *, prior_mastered: bool = False) -> LevelScore:
    """D107: тасталған сессияның балы. Бұрын тасталған сессия профильге мүлде кірмейтін: нашар басталған емтиханды
    тастап, жақсысы шыққанша қайта бастауға болатын (тек соңғы аяқталғаны есептеледі).

    Жауап берілмеген (не бағасы әлі жоқ) X1/X2 тапсырмасы `s = 0`; X3 есептелмейді (боссқа жетпеді). Шақырушы
    `is_final`-ды береді: жауап берілмеген тапсырманың 0-і — ақырғы, бағасы күтілетіндікі — алдын ала."""
    base = [replace(item, s=item.s if item.s is not None else 0) for item in items if item.tier != "X3"]
    score = level_score(level, base, x3_available=False, prior_mastered=prior_mastered)
    return replace(score, x3_status="not_eligible", x3_reason=ABANDONED_REASON, x3_rating_valid=True)
