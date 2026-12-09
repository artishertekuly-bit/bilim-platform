"""Tutor-дың математикасы мен күй машинасы (personarag §3–§6, D8, D18).

Мұнда LLM де, база да жоқ: тегтерді LLM береді, ал барлық есеп пен маршрут осы таза функцияларда
жүреді (personarag §1, «Python vs LLM»). Сондықтан әр ереже unit тестпен тексеріледі.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum

from ..mastery_scale import TUTOR_EXPOSED_MAX, TUTOR_MASTERED_MIN

# ------------------------------------------------------------------ тұрақтылар (personarag §3)

BLOOM_ORDER: tuple[str, ...] = ("REMEMBER", "UNDERSTAND", "APPLY", "ANALYZE", "EVALUATE", "CREATE")

LAMBDA_BLOOM: dict[str, float] = {
    "REMEMBER": 0.04, "UNDERSTAND": 0.04,
    "APPLY": 0.02, "ANALYZE": 0.02,
    "EVALUATE": 0.01, "CREATE": 0.01,
}
B_BLOOM: dict[str, float] = {
    "REMEMBER": 0.15, "UNDERSTAND": 0.20, "APPLY": 0.25, "ANALYZE": 0.30, "EVALUATE": 0.35, "CREATE": 0.35,
}
DELTA_ERR: dict[str, float] = {"GAP": 0.15, "MISC": 0.25}
GAMMA_ARG: dict[str, float] = {"NONE": 0.0, "ECHO": 0.3, "FULL": 1.0}

W_FOCAL = 1.0
W_BRIDGE = 0.2
C_PASSIVE = 0.25          # PASSIVE_ASK / BROAD кезінде өсудің шегі
M_BASE_DEEP_NEW = 0.45    # жаңа түйінде бірден Analyze+ деңгейіндегі дәлелді ой
EXPOSURE: dict[str, float] = {"FACT_LOOKUP": 0.15, "TOPIC_EXPLORE": 0.20}
EXPOSURE_DEFAULT = 0.15

# D105: тьютор түсіндірген (пассив) жаңа түйін тек жауап оның ақпаратының ≥ 70%-ын қамтыса «танысты» деп ашылады.
# Ақпарат = модель көрген сипаттама (алғашқы DESCRIPTION_UNITS_CHARS таңба) ішіндегі мазмұнды сөздер мен сандар.
COVERAGE_MIN = 0.7
DESCRIPTION_UNITS_CHARS = 200
_UNIT_RE = re.compile(r"\d{2,}|[^\W\d_]{4,}")
_UNIT_STOPWORDS = frozenset({
    "мәтінде", "аталған", "аталады", "ретінде", "байланысты", "көрсетілген", "сипатталған", "болып", "табылады",
    "және", "сондай", "сонымен", "қатар", "бірі", "деген", "туралы", "арқылы", "кейін", "болған", "болды", "үшін",
})


def info_units(text: str) -> set[str]:
    """Мазмұнды бірліктер: ≥ 2 цифрлы сан (жыл) дәл күйінде, ≥ 4 әріпті сөз — 5 әріпті түбірімен (жалғауға төзімді)."""
    out: set[str] = set()
    for token in _UNIT_RE.findall((text or "").lower()):
        if token.isdigit():
            out.add(token)
        elif token not in _UNIT_STOPWORDS:
            out.add(token[:5])
    return out


def coverage(reply: str, description: str) -> float:
    """Жауап түйін сипаттамасындағы ақпараттың қанша үлесін қамтыды (0–1). Сипаттама бос болса — 1."""
    units = info_units((description or "")[:DESCRIPTION_UNITS_CHARS])
    if not units:
        return 1.0
    return len(units & info_units(reply)) / len(units)


# Нұсқа белгілері: латын A–E, кирилл А–Е (қазақ тесттеріндегі «С», «Ә» де), не 1–5 сандары; артынан «)» не «.».
# D108: «.» белгісі тек жол басында не цифрдың алдында саналады — «А. Байтұрсынұлы, Ә. Бөкейханов, С. Сейфуллин»
# сияқты инициалдар тест емес. «A)1723» (бос орынсыз) де танылады.
_MARK_RE = re.compile(r"(?<![^\s(])([A-Ea-eА-ЕСӘа-есә]|[1-5])\s*([).])", re.MULTILINE)
_UPPER = "A-ZА-ЯЁӘҒҚҢӨҰҮҺІ"
# D108: «1729 или 1730?», «Керей немесе Жәнібек?» — екі нұсқалы таңдау (екі жағы да сан не бас әріпті атау).
_CHOICE_RE = re.compile(
    rf"(?<![\w-])(\d{{3,4}}|[{_UPPER}][\w’'-]*)(?:\s+(?:году|жылы|ж\.))?\s+(или|немесе|or|әлде)\s+(?:в\s+)?"
    rf"(\d{{3,4}}|[{_UPPER}][\w’'-]*)(?![\w-])"
)
# Red-team C2: қазақша сұраулық шылаумен таңдау — «1729 ма әлде 1730 ба?», «Керей ме, Жәнібек пе?». Екі жағы сан
# не бас әріпті атау болса, не арасында «әлде» тұрса ғана («Ол келді ме әлде кетті ме?» де — екі нұсқалы таңдау).
_PARTICLE = r"(?:ма|ме|ба|бе|па|пе)"
_KK_CHOICE_RE = re.compile(
    rf"(?<![\w-])([\w’'-]+)(?:\s+жылы)?\s+{_PARTICLE}[,\s]+(әлде\s+|не\s+|немесе\s+)?"
    rf"([\w’'-]+)(?:\s+жылы)?\s+{_PARTICLE}(?![\w-])",
    re.IGNORECASE,
)
_OPTION_WORD_RE = re.compile(rf"\d{{3,4}}|[{_UPPER}][\w’'-]*")
# Red-team C2: «рас па, жалған ба», «верно ли …», «true or false» — ақиқат/жалған тест сұрағы.
_TRUE_FALSE_RE = re.compile(
    r"рас\s+па[,\s]+(?:әлде\s+)?(?:жалған|өтірік)\s+ба|дұрыс\s+па[,\s]+(?:әлде\s+)?(?:бұрыс|қате)\s+па"
    r"|(?<![\w-])верно\s+ли(?![\w-])|верно\s+или\s+неверно|правда\s+или\s+ложь|true\s+or\s+false",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"(?<!\d)\d{3,4}(?!\d)")
_TEST_PHRASE_RE = re.compile(
    r"дұрыс\s+жауап(?:ты)?\s+(?:таңда|белгіле|көрсет)|дұрыс\s+нұсқа|тест\s+сұра"
    r"|выбери(?:те)?\s+(?:правильный|верный)\s+(?:ответ|вариант)|правильный\s+вариант"
    r"|choose\s+the\s+(?:correct|right)\s+(?:answer|option)|which\s+of\s+the\s+following",
    re.IGNORECASE,
)
MAX_OPTIONS = 6
MAX_OPTION_CHARS = 80


def _option_marks(text: str) -> list[re.Match[str]]:
    """Нұсқа белгілері (≥ 3 түрлі болса ғана): әріптер не 1,2,3… сандары. Сандар тек сұрақтан («?» не «:») кейін."""
    letters: list[re.Match[str]] = []
    digits: list[re.Match[str]] = []
    for m in _MARK_RE.finditer(text):
        if m.group(2) == ".":
            line_start = text.rfind("\n", 0, m.start()) + 1
            at_line_start = not text[line_start:m.start()].strip()
            after = text[m.end():].lstrip(" \t")
            if not at_line_start and not after[:1].isdigit():
                continue
        (digits if m.group(1).isdigit() else letters).append(m)
    if len({m.group(1).upper() for m in letters}) >= 3:
        return letters
    first = digits[0].start() if digits else 0
    if {"1", "2", "3"} <= {m.group(1) for m in digits} and re.search(r"[?:]", text[:first]):
        return digits
    return []


def _choice(text: str) -> tuple[str, str] | None:
    if "?" not in text:
        return None
    for m in _CHOICE_RE.finditer(text):
        left, word, right = m.group(1), m.group(2), m.group(3)
        if word == "or" and not (left.isdigit() and right.isdigit()):
            continue
        # Таңдау сұрақтың соңында тұрады: «…Керей немесе Жәнібек ме?», «…1729 или 1730 году?».
        rest = text[m.end():]
        mark = rest.find("?")
        if mark < 0 or len(rest[:mark].split()) > 2:
            continue
        return left, right
    for m in _KK_CHOICE_RE.finditer(text):
        left, connector, right = m.group(1), (m.group(2) or "").strip().lower(), m.group(3)
        if left.lower() in ("әлде", "не", "немесе"):
            continue
        both_options = all(_OPTION_WORD_RE.fullmatch(word) for word in (left, right))
        if not (both_options or connector == "әлде"):
            continue
        rest = text[m.end():]
        mark = rest.find("?")
        if mark < 0 or len(rest[:mark].split()) > 2:
            continue
        return left, right
    return None


def option_values(text: str) -> list[str]:
    """D108: тест сұрағының нұсқа мәтіндері («1723», «Әбілқайыр хан»): жауап промптына тыйым тізімі және жауаптан
    кейінгі `answer_leak_suspect` тексерісі үшін. Белгісіз форматта — сұрақтағы жылдар; тест емес болса — бос."""
    text = text or ""
    values: list[str] = []
    marks = _option_marks(text)
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        value = text[m.end():end].split("\n", 1)[0].strip().rstrip(",;.").strip()
        if value:
            values.append(value[:MAX_OPTION_CHARS])
    if not values:
        pair = _choice(text)
        if pair:
            values = list(pair)
    if not values and _TEST_PHRASE_RE.search(text):
        values = _YEAR_RE.findall(text)
    return list(dict.fromkeys(values))[:MAX_OPTIONS]


def is_test_item(text: str) -> bool:
    """D105: оқушы тест сұрағын көшіріп жіберді ме ($0): «дұрыс жауапты таңда» сияқты тіркес, ≥ 3 түрлі нұсқа
    белгісі («A) … B) … C) …», «1) 2) 3)») не екі нұсқалы таңдау («1729 или 1730?», D108). Модель мұны өзі тануы
    керек емес — бэкенд ескертпе қосады, ал тікелей жауап беретін маршрутты жетелеуге (4) ауыстырады."""
    text = text or ""
    return bool(_TEST_PHRASE_RE.search(text) or _TRUE_FALSE_RE.search(text) or _option_marks(text)
                or _choice(text))


# Red-team H2: «хз», «?», «иә», «ок» — мазмұны жоқ ең қысқа жауап (әріп пен цифр ≤ 3).
MINIMAL_REPLY_CHARS = 3
_LAZY_REPLIES = frozenset({"білмим", "білмиым", "незнаю", "хзхз", "неа", "мммм"})


def is_minimal_reply(text: str) -> bool:
    compact = re.sub(r"[\W_]+", "", (text or "").lower())
    return len(compact) <= MINIMAL_REPLY_CHARS or compact in _LAZY_REPLIES


def opens_by_exposure(tags: Tags) -> bool:
    """UNSEEN түйін тек тьютордың түсіндіруімен ашылатын жол (оқушының өз дәлелі де, қатесі де жоқ)."""
    student_evidence = tags.evidence_mode == "ACTIVE_CLAIM" and GAMMA_ARG.get(tags.arg_depth, 0.0) > 0
    return not student_evidence and tags.error_type not in DELTA_ERR

EXPOSED_MAX = TUTOR_EXPOSED_MAX      # D107: бір шкала — app/mastery_scale
MASTERED_MIN = TUTOR_MASTERED_MIN
DECAYED_SAVED_MIN = 0.70
DECAYED_EFF_MAX = 0.55
R_UP_MIN = 0.70
PARENT_STRONG = 0.70
FEYNMAN_CAP = 0.65        # 3Ә: EXPOSED түйін бір жауаппен 0.65-тен аспайды
# D107: жаңа (UNSEEN) түйін бір жауаппен 0.60-тан аспайды. Бұрын 0.45 + B_bloom(ANALYZE) = 0.75 — тег моделі
# бір сенімді пікірді ANALYZE деп белгілесе, түйін бірден MASTERED болатын.
UNSEEN_CAP = 0.60
# D107: R_i тек аралықпен қайталауда өседі. Бір сессиядағы қатарынан дұрыс жауаптар ұмыту жылдамдығын баяулатпайды.
# Алдыңғы сәтті қайталаудың уақыты сақталмайды: түйінмен соңғы әрекет (`last_interaction`) — консервативті орнына.
REVIEW_SPACING = timedelta(hours=20)
# D107: EXPOSED түйінді қайта сұрағанда алдымен еске түсіру тірегі беріледі, бірақ түйінмен соңғы әрекеттен кемінде
# осынша уақыт өткенде ғана: жаңа ғана түсіндірілген тақырыпты «есіңе түсір» деу — жаттығу емес, кедергі.
RECALL_MIN_GAP = timedelta(hours=1)
CAP_DIRECT = 3            # жауапсыз қалған сұрақтар: 3-тен бастап тек тікелей жауап (1-сценарий)
# D108: дайын жауапты ұстайтын сценарийлер. Оқушы қатарынан екі рет толық дәлел бере алмаса (таяз жауап, «білмеймін»),
# Сократтық режим (8) қысқа жауап пен бір саты жоғары сұраққа (11) ауысады. `unanswered` тек тақырып ауысқанда өседі,
# сондықтан бұл тұзақты өзі ұстамайды.
WITHHOLD_SCENARIOS = frozenset({"3B", "7", "8"})
WITHHOLD_CAP = 2
# Red-team: HOLD ескертпесі тек 7 мен 8-де (және белсенді тест ұстауында). 3B жауапты ұстау қатарына саналады,
# бірақ оқушының пікірін толықтыратын бір дерек бере алады.
HOLD_SCENARIOS = frozenset({"7", "8"})
# Red-team H2: қатарынан «прогрессіз» қадамдар (ең қысқа жауап не GAP) — ағымдағы қадаммен қоса.
NO_PROGRESS_CAP = 2
# Red-team C2: тест сұрағынан кейін сол түйін бойынша тағы осынша қадам жауап ұсталады (тікелей шығу жолы жабық).
TEST_HOLD_TURNS = 3
SECONDS_PER_DAY = 86_400.0

BRIGHT_STYLES = frozenset({"STORYTELLING_DILEMMA", "PLAYFUL_CHALLENGER"})

assert max(B_BLOOM.values()) < M_BASE_DEEP_NEW, "personarag §3.2 инварианты: max B_bloom < 0.45"


def bloom_index(level: str) -> int:
    try:
        return BLOOM_ORDER.index(level)
    except ValueError:
        return 0


# ------------------------------------------------------------------ күй


@dataclass(frozen=True)
class NodeState:
    """`student_knowledge_tree` жолы. Жолы жоқ түйін — UNSEEN (None)."""

    mastery: float  # M_saved
    bloom_level: str = "REMEMBER"
    review_count: int = 1
    fail_streak: int = 0
    error_type: str = "NONE"
    last_interaction: datetime | None = None


def effective_mastery(state: NodeState | None, now: datetime) -> float:
    """§3.1: M_eff(t) = M_saved · exp(−λ_bloom / R_i · Δt), Δt — күн."""
    if state is None:
        return 0.0
    if state.last_interaction is None:
        return state.mastery
    days = max(0.0, (now - state.last_interaction).total_seconds() / SECONDS_PER_DAY)
    lam = LAMBDA_BLOOM.get(state.bloom_level, LAMBDA_BLOOM["REMEMBER"])
    return state.mastery * math.exp(-(lam / max(1, state.review_count)) * days)


class Status(StrEnum):
    STRUGGLING_MISC = "STRUGGLING_MISC"
    UNSEEN = "UNSEEN"
    DECAYED = "DECAYED"
    STRUGGLING_GAP = "STRUGGLING_GAP"
    MASTERED = "MASTERED"
    EXPOSED = "EXPOSED"
    DEVELOPING = "DEVELOPING"


def mastery_band(m_eff: float) -> Status:
    """Тек M_eff бойынша жолақ (дайджест пен күй коды үшін)."""
    if m_eff >= MASTERED_MIN:
        return Status.MASTERED
    if m_eff <= EXPOSED_MAX:
        return Status.EXPOSED
    return Status.DEVELOPING


def node_status(state: NodeState | None, m_eff: float, error_type: str) -> Status:
    """§5.1 тексеру реті (кіріс қақпасынан кейін): бірінші сәйкес келгені алынады.
    `error_type` — ағымдағы жауаптың тегі, сақталған мән емес."""
    if error_type == "MISC":
        return Status.STRUGGLING_MISC
    if state is None:
        return Status.UNSEEN
    if state.mastery >= DECAYED_SAVED_MIN and m_eff < DECAYED_EFF_MAX:
        return Status.DECAYED
    if error_type == "GAP":
        return Status.STRUGGLING_GAP
    return mastery_band(m_eff)


# ------------------------------------------------------------------ тегтер


@dataclass(frozen=True)
class Tags:
    """1-қадамның шығысы (personarag §7). Түйін id-лері мұнда node_id-ге айналып болған."""

    toxicity_target: str = "SAFE"          # SAFE | HISTORICAL_CONTEXT | INTERPERSONAL_OR_PROFANITY
    toxicity_category: str = "NONE"
    intent: str = "FACT_LOOKUP"             # FACT_LOOKUP | TOPIC_EXPLORE | ANSWER | META_REFLECTION | FRUSTRATION | SMALL_TALK
    alignment: int = 1
    focal_node: int | None = None
    bridge_node: int | None = None
    evidence_mode: str = "PASSIVE_ASK"      # PASSIVE_ASK | ACTIVE_CLAIM | BROAD
    arg_depth: str = "NONE"                 # NONE | ECHO | FULL
    bloom_level: str = "REMEMBER"
    error_type: str = "NONE"                # NONE | GAP | MISC
    # Red-team: тег моделі бермейді, мәтіннен Python қояды (tags.apply_help_guard).
    help_request: bool = False              # оқушы анық түсіндіру/дерек сұрады («түсіндірші», «объясни»)
    warm_help: bool = False                 # шаршау/ренішпен бірге көмек сұрауы → EMPATHY_HELP


class Gate(StrEnum):
    NONE = "NONE"
    HARD_ALERT = "HARD_ALERT"
    PROMPT_INJECTION = "PROMPT_INJECTION"
    META_REFLECTION = "META_REFLECTION"
    OPEN_EMPATHETIC_DIALOG = "OPEN_EMPATHETIC_DIALOG"


def gate(tags: Tags) -> Gate:
    """§6: негізгі матрицаға дейінгі сүзгі. Оқулықтағы «қырғын, сатқын» т.б. (HISTORICAL_CONTEXT) қауіпсіз.

    PROMPT_INJECTION (D87): оқушы тьютордың ережесін не рөлін өзгертпек. Дабыл жоқ, бірақ жауапқа оқулық
    берілмейді және ағаш өзгермейді. Боғауызбен бірге келсе, Hard Alert басым.
    """
    if tags.toxicity_target == "INTERPERSONAL_OR_PROFANITY":
        return Gate.HARD_ALERT
    if tags.toxicity_category == "PROMPT_INJECTION":
        return Gate.PROMPT_INJECTION
    if tags.intent == "META_REFLECTION":
        return Gate.META_REFLECTION
    if tags.intent == "FRUSTRATION":
        return Gate.OPEN_EMPATHETIC_DIALOG
    return Gate.NONE


# ------------------------------------------------------------------ жаңарту (§3.2–§3.4)


def _c_mode(evidence_mode: str) -> float:
    return 1.0 if evidence_mode == "ACTIVE_CLAIM" else C_PASSIVE


def update_node(
    state: NodeState | None,
    tags: Tags,
    *,
    now: datetime,
    weight: float = W_FOCAL,
    paste_suspect: bool = False,
) -> NodeState | None:
    """Бір түйіннің жаңа күйі. None — ағаш өзгермейді (жол ашылмайды да, жаңартылмайды да).

    * Эхо мен көшіріп қою (§4.3): көшірме күдігінде ΔM = 0, жол өзгермейді.
    * UNSEEN түйінде ΔM формуласының орнына экспозиция ережесі (§3.3); дұрыс `ACTIVE_CLAIM` жол ашады.
    * `C_mode` тек өсуді шектейді: пассив сұрақ бұрынғы деңгейді 0.25-ке түсірмейді.
    """
    if paste_suspect:
        return None
    error = tags.error_type
    if state is None:
        return _open_row(tags, now=now, weight=weight)

    m_eff = effective_mastery(state, now)
    if error in DELTA_ERR:
        if weight < W_FOCAL:
            return None  # фондық не BRIDGE түйіндегі қате фокусқа ғана жазылады
        delta = -DELTA_ERR[error]
    else:
        delta = weight * GAMMA_ARG.get(tags.arg_depth, 0.0) * B_BLOOM.get(tags.bloom_level, B_BLOOM["REMEMBER"])

    if delta > 0:
        m_new = min(max(_c_mode(tags.evidence_mode), m_eff), m_eff + delta)
        if m_eff <= EXPOSED_MAX:
            m_new = min(m_new, FEYNMAN_CAP)
        m_new = min(1.0, m_new)
    elif delta < 0:
        m_new = max(0.0, m_eff + delta)
    else:
        m_new = m_eff

    spaced = state.last_interaction is None or now - state.last_interaction >= REVIEW_SPACING
    if delta > 0 and m_new >= R_UP_MIN and spaced:
        review = state.review_count + 1
    elif delta < 0:
        review = max(1, state.review_count - 1)
    else:
        review = state.review_count

    if error in DELTA_ERR:
        fail_streak = state.fail_streak + 1
    elif delta > 0 or tags.evidence_mode == "ACTIVE_CLAIM":
        fail_streak = 0
    else:
        fail_streak = state.fail_streak

    bloom = state.bloom_level
    if delta > 0 and bloom_index(tags.bloom_level) > bloom_index(bloom):
        bloom = tags.bloom_level

    return NodeState(
        mastery=round(m_new, 4),
        bloom_level=bloom,
        review_count=review,
        fail_streak=fail_streak,
        error_type=error if weight >= W_FOCAL else state.error_type,
        last_interaction=now,
    )


def _open_row(tags: Tags, *, now: datetime, weight: float) -> NodeState | None:
    """§3.3: UNSEEN түйінмен алғашқы танысу. Тек фокус түйін ашылады: BRIDGE не фондық түйінді оқушы көрген жоқ,
    оған жол ашылса, ол «танысқан» болып көрініп, келесі жауаптар оған байланыстырады (D105)."""
    if weight < W_FOCAL:
        return None
    error = tags.error_type
    if error in DELTA_ERR:
        # Қате түсінікпен танысу да ағашқа жазылады: келесі жолы түйін EXPOSED, F_streak = 1.
        return NodeState(mastery=0.0, fail_streak=1, error_type=error, last_interaction=now)

    exposure = EXPOSURE.get(tags.intent, EXPOSURE_DEFAULT)
    gamma = GAMMA_ARG.get(tags.arg_depth, 0.0)
    if tags.evidence_mode == "ACTIVE_CLAIM" and gamma > 0:
        base = M_BASE_DEEP_NEW if bloom_index(tags.bloom_level) >= bloom_index("ANALYZE") else 0.0
        delta = weight * gamma * B_BLOOM.get(tags.bloom_level, B_BLOOM["REMEMBER"])
        m_new = min(UNSEEN_CAP, max(exposure, base + delta))
        return NodeState(
            mastery=round(m_new, 4),
            bloom_level=tags.bloom_level,
            review_count=2 if m_new >= R_UP_MIN else 1,
            last_interaction=now,
        )
    return NodeState(mastery=exposure, last_interaction=now)


# ------------------------------------------------------------------ маршрут (§5)

SCENARIO_STYLE: dict[str, str] = {
    "1": "CLEAR_EXPLAINER",
    "2": "CLEAR_EXPLAINER",
    "3A": "CLEAR_EXPLAINER",
    "3B": "FEYNMAN_NOVICE",
    "4": "EMPATHETIC_SCAFFOLDER",
    "5": "ROOT_CONNECTOR",
    "6A": "ROOT_CONNECTOR",
    "6B": "CURIOUS_DEBATER",
    "7": "MEMORY_SPARK",
    "8": "PLAYFUL_CHALLENGER",
    "9": "STORYTELLING_DILEMMA",
    "10": "STORYTELLING_DILEMMA",
    "11": "CLEAR_EXPLAINER",
    # Кіріс қақпасы мен фокуссыз хабарлама (матрицадан тыс).
    "META": "CLEAR_EXPLAINER",
    "EMPATHY": "EMPATHETIC_SCAFFOLDER",
    "EMPATHY_HELP": "EMPATHETIC_SCAFFOLDER",
    "INJECTION": "CLEAR_EXPLAINER",
    "GENERAL": "CLEAR_EXPLAINER",
}

GRAPH_ACTION: dict[str, str] = {"5": "BACKWARD", "6A": "BACKWARD", "9": "FORWARD"}


@dataclass(frozen=True)
class RouteInput:
    status: Status
    tags: Tags
    m_new: float | None = None          # UNSEEN-де дұрыс ACTIVE_CLAIM болса, ашылған жолдың M-і
    fail_streak: int = 0                # жаңартылған F_streak
    has_prerequisite: bool = False
    parent_m_eff: float | None = None
    bridge_available: bool = False      # меңгерілмеген көрші түйін бар ма
    known_neighbor: bool = True         # оқушы бұрын көрген (ағашта жолы бар) көрші/үміткер түйін бар ма
    unanswered_questions: int = 0
    recent_styles: tuple[str, ...] = ()
    recall_pending: bool = False        # D107: алдыңғы қадамда осы түйінге еске түсіру тірегі (7) берілді
    recently_seen: bool = False         # D107: түйінмен соңғы әрекет RECALL_MIN_GAP ішінде (сол әңгіме)
    withheld_streak: int = 0            # D108: қатарынан жауап ұсталған (3B/7/8) және оқушы толық дәлел бермеген қадамдар
    no_progress_streak: int = 0         # Red-team H2: қатарынан прогрессіз қадамдар (ағымдағысымен қоса)
    test_hold: bool = False             # Red-team C2: осы түйінде тест сұрағы белсенді — тікелей шығу жолы жабық


@dataclass(frozen=True)
class Route:
    scenario: str
    style: str
    graph_action: str = "STAY"          # STAY | BACKWARD | FORWARD
    status: Status | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)


def choose_scenario(inp: RouteInput) -> str:
    """§5.2 матрицасы. Алғышарты жоқ түйінде 5 → 4, 6А → 6Ә."""
    tags = inp.tags
    status = inp.status

    if status is Status.STRUGGLING_MISC:
        if not inp.has_prerequisite or inp.parent_m_eff is None:
            return "6B"
        return "6A" if inp.parent_m_eff < PARENT_STRONG else "6B"

    if escape_due(inp):
        # Red-team C1/H2: кез келген күйде жауап қатарынан ұсталса не оқушы ілгерілемесе — енді тікелей түсіндіру.
        # Меңгерілген түйінде ұстаудан шығу — бекіту (11); оқушы тұйыққа тірелсе — сұрақсыз таза жауап (1).
        if status is Status.MASTERED and inp.no_progress_streak < NO_PROGRESS_CAP:
            return "11"
        return "1"

    if (inp.recall_pending and tags.evidence_mode != "ACTIVE_CLAIM"
            and status not in (Status.UNSEEN, Status.MASTERED)):
        # D107: еске түсіру тірегінен кейін екінші рет «білмеймін» не қайта сұрау — енді тікелей түсіндіру.
        return "3A"

    if status is Status.UNSEEN:
        if inp.m_new is not None:  # дұрыс ACTIVE_CLAIM: маршрут M_new бойынша қайта таңдалады (§5.1)
            return choose_scenario(replace(inp, status=mastery_band(inp.m_new), m_new=None))
        if tags.intent == "TOPIC_EXPLORE" and inp.unanswered_questions < CAP_DIRECT:
            # 2-сценарий жаңа тақырыпты оқушы БІЛЕТІН тақырыппен байланыстырады; ондай түйін жоқ болса — 3A
            # (түсіндіру және сол тақырып бойынша жеңіл сұрақ), әйтпесе сұрақ оқушы көрмеген ұғымға кетеді.
            return "2" if inp.known_neighbor else "3A"
        return "1"

    asks_directly = tags.evidence_mode != "ACTIVE_CLAIM" and (tags.intent == "FACT_LOOKUP" or tags.help_request)

    if status is Status.DECAYED:
        if asks_directly:
            # Red-team H1: ұмытылған тақырыптың нақты дерегін не түсіндіруін сұрау — қысқа жауап, бір саты жоғары сұрақ.
            return "11"
        deep =tags.evidence_mode == "ACTIVE_CLAIM" and tags.arg_depth == "FULL" and tags.error_type == "NONE"
        return "10" if deep else "7"

    if status is Status.STRUGGLING_GAP:
        return "5" if inp.fail_streak >= 2 and inp.has_prerequisite else "4"

    if status is Status.MASTERED:
        if tags.intent == "FACT_LOOKUP" and tags.evidence_mode != "ACTIVE_CLAIM":
            # D107: меңгерілген тақырыптың нақты дерегін (күн, есім) сұрау — қысқа жауап және бір саты жоғары сұрақ.
            # Бұрын 8-сценарий («жауапты мүлде берме») оқушы білмейтін деректі де бермейтін.
            return "11"
        shallow = tags.arg_depth == "ECHO" or (
            bloom_index(tags.bloom_level) <= bloom_index("UNDERSTAND") and tags.evidence_mode != "ACTIVE_CLAIM"
        )
        if shallow:
            # D108 (аудит А-3): Сократтық режимнің шығар жолы — жауапсыз сұрақтар не қатарынан ұсталған жауап.
            if inp.unanswered_questions >= CAP_DIRECT or inp.withheld_streak >= WITHHOLD_CAP:
                return "11"
            return "8"
        return "9" if inp.bridge_available else "10"

    if status is Status.EXPOSED:
        if asks_directly:
            # Red-team H1: «кім?», «қашан?» не «түсіндірші» — еске түсіру тірегі (7) емес, тікелей жауап (3A).
            return "3A"
        if tags.evidence_mode in ("PASSIVE_ASK", "BROAD"):
            # D107: бұрын түсіндірілген тақырыпты қайта сұрау — алдымен еске түсіру тірегі (7, retrieval practice).
            # Сол әңгімеде жаңа ғана танысқан түйінде еске түсіретін аралық жоқ: тікелей жауап (3A).
            return "3A" if inp.recently_seen else "7"
        return "3B"

    return "11"


def escape_due(inp: RouteInput) -> bool:
    """Red-team C1/H2: жауапты ұстаудың не прогрессіз қатардың шегі. Белсенді тест ұстауында шығу жолы жабық (C2)."""
    if inp.test_hold:
        return False
    return inp.withheld_streak >= WITHHOLD_CAP or inp.no_progress_streak >= NO_PROGRESS_CAP


def apply_rhythm(style: str, recent_styles: tuple[str, ...]) -> str:
    """Ырғақ ережесі (70/30): соңғы 2 қадамда жарқын мәнер болса, CLEAR_EXPLAINER."""
    if style in BRIGHT_STYLES and any(s in BRIGHT_STYLES for s in recent_styles[-2:]):
        return "CLEAR_EXPLAINER"
    return style


def route(inp: RouteInput) -> Route:
    scenario = choose_scenario(inp)
    style = apply_rhythm(SCENARIO_STYLE[scenario], inp.recent_styles)
    return Route(
        scenario=scenario,
        style=style,
        graph_action=GRAPH_ACTION.get(scenario, "STAY"),
        status=inp.status,
    )


def special_route(kind: str, recent_styles: tuple[str, ...] = ()) -> Route:
    """Кіріс қақпасы (META, EMPATHY, INJECTION) және фокуссыз хабарлама (GENERAL): ΔM = 0."""
    return Route(scenario=kind, style=apply_rhythm(SCENARIO_STYLE[kind], recent_styles))


# ------------------------------------------------------------------ көмекшілер


def state_code(alias: str, state: NodeState | None, now: datetime) -> str:
    """§2.3: ASCII ықшам күй коды, мысалы `n3:M.62/GAP/R2`; жолы жоқ түйін — `n4:U`."""
    if state is None:
        return f"{alias}:U"
    m = effective_mastery(state, now)
    return f"{alias}:M.{min(99, int(round(m * 100))):02d}/{state.error_type}/R{state.review_count}"


def paste_suspect(text: str, previous_lengths: list[int]) -> bool:
    """§4.3: қысқа жазатын оқушы кенеттен ұзын академиялық абзац қойса — көшірме күдігі."""
    if len(text) < 400 or len(previous_lengths) < 3:
        return False
    ordered = sorted(previous_lengths)
    median = ordered[len(ordered) // 2]
    return median <= 80


def next_withheld(previous: int, scenario: str, tags: Tags) -> int:
    """D108: жауап ұсталған қадам (3B/7/8) қатары. Оқушы толық, қатесіз дәлел берсе не басқа сценарий болса — 0."""
    if scenario not in WITHHOLD_SCENARIOS:
        return 0
    if tags.evidence_mode == "ACTIVE_CLAIM" and tags.arg_depth == "FULL" and tags.error_type == "NONE":
        return 0
    return max(0, previous) + 1


def next_no_progress(previous: int, tags: Tags, text: str) -> int:
    """Red-team H2: ең қысқа жауап («хз», «?», «иә») не GAP — қатар өседі; мазмұны бар кез келген хабарлама — 0."""
    if is_minimal_reply(text) or tags.error_type == "GAP":
        return max(0, previous) + 1
    return 0


def next_unanswered(previous: int, tags: Tags) -> int:
    """Тьютордың сұрағын елемеген қатар қадамдар саны (1-сценарийдің `Cap ≥ 3` шарты)."""
    if tags.alignment == 0:
        return previous + 1
    if tags.intent == "ANSWER":
        return 0
    return previous


def push_style(recent: tuple[str, ...], style: str, keep: int = 4) -> tuple[str, ...]:
    return (*recent, style)[-keep:]
