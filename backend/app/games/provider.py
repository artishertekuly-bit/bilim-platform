"""Ойын сұрақтарының біртұтас көзі: «Пәндер» (D102; бұрын D98–D100).

Оқушы не мұғалім пәнді таңдайды, қаласа тақырыпты жазады (бос — бүкіл пән). Бөлме ашылғанда «колода» (deck)
құрылады: сұрақтың көзі, id-і, масштабтағы аймағы мен қиындығы ғана. Мазмұн мен кілт колодада жоқ: сұрақ ойын кезінде
көзінен оқылып, тек сервер күйіне қойылады (кілт клиентке бармайды).

Тест сұрақтары бір банктен — `examiner.questions` (импортталған мен генерацияланған бірге):
  1. емтихан сервисінің гибридті іздеуі (D96): метадерек, жетпесе вектор;
  2. ойынның ең аз қажетіне (`MIN_BANK`) жетпесе ғана, тапшылық оқулық § мәтінінен генерацияланып, сол банкке
     жазылады (дәлелімен). Оқулығы RAG базасында жоқ пән тек банкпен ойналады. Күндік шек емтиханмен ортақ.
Ойын емтихан кестелеріне жазбайды: іздеу мен генерация — `exam_bank` арқылы емтихан сервисінде, сұрақтың мазмұны —
тек оқу көпірі (`games.examiner_*`) арқылы (D68).

«Шпион» (term_card) мен «Бункер» (role_card) карталары банктен ғана, $0 (D100): тақырыпшалар мен дәуірлер — ұғым,
банктің бір тест дерегі — «Бункер» элементінің күшті жағы. Карта генерациясы жоқ.
«Сенемін — Сенбеймін» тестті тұжырымға, «Эскейп рум» тестті құлыпқа кодпен айналдырады ($0, D99).
"""

from __future__ import annotations

import json
import random
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..subject_names import subject_titles
from .exam_bank import GAME_TIERS, on_demand_daily_limit, on_demand_enabled
from .tasks import TASK_FORMATS

SOURCE = "subject"
ITEM_SOURCES: tuple[str, ...] = ("game", "examiner")   # game — D98-ге дейінгі бөлмелер (games.game_questions)
FORMATS: tuple[str, ...] = ("mcq", "debate_topic", "true_false_fix", "term_card", "role_card", "escape_step")
# D104: емтихан банкінің код форматтары да ойналады (аралас деңгей); escape_step — ескі кэш.
PLAYABLE_FORMATS: frozenset[str] = frozenset({*TASK_FORMATS, "escape_step"})
GEN_CAP = 12              # D104: бір бөлмеге генерацияның ең көбі (күнделікті $1.5 бюджеті)

MAX_TOPICS = 8            # масштабтың аймағы (Әдіс жорығында — карта аймағы)
DECK_MIN, DECK_MAX = 30, 50   # DECK_MAX — емтихан іздеуінің бір жинағы (retrieval.MAX_SET)
DECK_FACTOR = 3           # колода MIN_BANK-тан үш есе: ойын ішінде қайталану сирек болады
PREVIEW_CAP = DECK_MAX
POOL_LIMIT = 200          # көпір функциясының шегі (карталар)
LABEL_CHARS = 40
STEM_CHARS = 5
MIN_WORD_CHARS = 3
STOPWORDS = frozenset({
    "және", "мен", "пен", "бен", "туралы", "бойынша", "тақырып", "тақырыбы", "сабақ", "ойын", "тест", "сұрақ",
})
TIER_DIFFICULTY = {"X1": 1, "X2": 2, "X3": 3}

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)

# ------------------------------------------------------------------ SQL (`/* games:<атау> */` — журнал мен тестке)

BANK_SUBJECTS = """/* games:bank_subjects */
select subject_id::text as subject_id, title, mcq from games.examiner_bank_subjects()
"""

# RAG базасы: оқулығы бар пәндер — тек олар генерациялай алады.
RAG_SUBJECTS = """/* games:rag_subjects */
select s.id::text as subject_id, s.name_kk as title
from corpus.subjects s
where exists (select 1 from corpus.paragraphs p where p.subject_id = s.id)
order by s.sort_order nulls last, s.name_kk
"""

# RAG базасы: § атауы — генерацияланған сұрақтың (дәуірі жоқ) аймағы.
RAG_PARAGRAPH_LABELS = """/* games:rag_paragraph_labels */
select topic_id, paragraph_no, paragraph_title from corpus.paragraphs where topic_id = any($1::text[])
"""

EXAMINER_POOL = """/* games:examiner_pool */
select question_id::text as question_id, topic_id, era, subtopic, tier
from games.examiner_mcq_pool($1::uuid, $2::text[], $3::text[], $4)
"""

EXAMINER_META = """/* games:examiner_meta */
select question_id::text as question_id, topic_id, era, subtopic, tier
from games.examiner_mcq_items($1::uuid[])
"""

EXAMINER_ITEMS = """/* games:examiner_items */
select question_id::text as question_id, topic_id, era, subtopic, tier, content, correct_option_id
from games.examiner_mcq_items($1::uuid[])
"""

# D103: ru/en бөлме — көпірдің тілді нұсқасы аударманы береді (жоқ болса қазақшасы). kk бұрынғы сұрауды қолданады.
EXAMINER_META_LANG = """/* games:examiner_meta_lang */
select question_id::text as question_id, topic_id, era, subtopic, tier
from games.examiner_mcq_items($1::uuid[], $2::text)
"""

EXAMINER_ITEMS_LANG = """/* games:examiner_items_lang */
select question_id::text as question_id, topic_id, era, subtopic, tier, content, correct_option_id
from games.examiner_mcq_items($1::uuid[], $2::text)
"""

# D104: кез келген код форматы (мазмұны тілде, кілті — серверде). kk-де аударма жоқ, түпнұсқа беріледі.
TASK_ITEMS = """/* games:task_items */
select question_id::text as question_id, topic_id, era, subtopic, level, format, tier, content, key, explanation
from games.examiner_task_items($1::uuid[], $2::text)
"""

GAME_ITEMS = """/* games:game_items */
select question_id::text as question_id, topic_id, paragraph, difficulty, content, answer_key
from games.game_questions
where question_id = any($1::uuid[]) and kind = 'mcq' and status = 'active'
"""

ROOMS_GENERATED_TODAY = """/* games:rooms_generated_today */
select count(*)::int from games.rooms
where host_id = $1::uuid and created_at >= date_trunc('day', now())
  and coalesce((scope ->> 'generated')::int, 0) > 0
"""

SEEN = """/* games:seen */
select question_id::text as question_id, max(created_at) as seen_at,
       max(created_at) > now() - interval '14 days' as recent
from games.game_answer_log
where user_id = any($1::uuid[]) and question_id = any($2::uuid[])
group by 1
"""

CARD_FACTS_EXAMINER = """/* games:card_facts_examiner */
select question_id::text as question_id, content, correct_option_id from games.examiner_mcq_items($1::uuid[])
"""

CARD_FACTS_LANG = """/* games:card_facts_lang */
select question_id::text as question_id, content, correct_option_id from games.examiner_mcq_items($1::uuid[], $2::text)
"""

# D102: таңдалған нұсқа (option_id) да жазылады — типтік қателер мен эталон бағалау үшін.
INSERT_ANSWERS_SOURCED = """/* games:insert_answers_sourced */
insert into games.game_answer_log (room_id, user_id, question_id, correct, source, option_id)
select $1::uuid, t.user_id, t.question_id, t.correct, t.source, t.option_id
from unnest($2::uuid[], $3::uuid[], $4::boolean[], $5::text[], $6::text[])
  as t(user_id, question_id, correct, source, option_id)
"""


# ------------------------------------------------------------------ таза функциялар


@dataclass(frozen=True)
class DeckItem:
    src: str          # examiner (game — ескі бөлмелер)
    id: str
    topic: str        # масштабтағы аймақ кілті (дәуір, тақырыпша не §)
    difficulty: int = 2
    format: str = "mcq"
    level: int = 1    # D104: емтихан деңгейі (тек сервер біледі; ойыншыға көрсетілмейді)

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {"src": self.src, "id": self.id, "topic": self.topic, "d": self.difficulty}
        if self.format != "mcq":
            data["f"] = self.format
        if self.level != 1:
            data["l"] = self.level
        return data

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "DeckItem":
        return cls(str(data["src"]), str(data["id"]), str(data["topic"]), int(data.get("d", 2)),
                   str(data.get("f", "mcq")), int(data.get("l", 1)))


@dataclass
class Deck:
    """Бөлменің масштабы: аймақ кілттері мен атаулары (қозғалтқыштар үшін) және сұрақ сілтемелері."""

    topic_ids: list[str]
    labels: list[str]
    items: list[DeckItem]
    meta: dict[str, Any] = field(default_factory=dict)

    def scope(self, source: str, **extra: Any) -> dict[str, Any]:
        return {"source": source, "topic_ids": self.topic_ids, "labels": self.labels,
                "deck": [item.to_json() for item in self.items], **self.meta, **extra}


def normalize_key(text: str | None, limit: int = 200) -> str:
    """Салыстыру кілті: кіші әріп, тек сөздер, бір бос орын. «Абылай  хан!» → «абылай хан»."""
    return " ".join(_WORD_RE.findall((text or "").casefold()))[:limit]


def clean_title(text: str | None, limit: int) -> str:
    return " ".join((text or "").split())[:limit]


def clean_query(text: str | None) -> str | None:
    return clean_title(text, 200) or None


def topic_words(query: str | None) -> list[str]:
    return list(dict.fromkeys(w for w in _WORD_RE.findall((query or "").casefold())
                              if len(w) >= MIN_WORD_CHARS and w not in STOPWORDS and not w.isdigit()))


def like_patterns(query: str | None) -> list[str] | None:
    """Тақырып сөздерінің түбірі (алғашқы 5 әріп, қазақша жалғау әсер етпейді) → LIKE үлгілері. Сөз жоқ — None."""
    stems = list(dict.fromkeys(w[:STEM_CHARS] for w in topic_words(query)))
    return [f"%{s}%" for s in stems] or None


def deck_size(min_bank: int) -> int:
    return max(DECK_MIN, min(DECK_MAX, min_bank * DECK_FACTOR))


REGION_LABELS: dict[str, tuple[str, str]] = {   # (жалпы, аралас) — D103
    "kk": ("Жалпы", "Аралас"), "ru": ("Общее", "Смешанное"), "en": ("General", "Mixed"),
}


def regions(rows: Sequence[Mapping[str, Any]], *, max_regions: int = MAX_TOPICS,
            lang: str = "kk") -> tuple[list[str], list[str], list[str]]:
    """Сұрақтарды карта аймақтарына бөлу: дәуір бойынша (бір дәуір болса — тақырыпша бойынша). Ең үлкен
    `max_regions − 1` топ өз аймағы, қалғаны «Аралас» аймағына қосылады. (кілттер, атаулар, әр жолдың кілті)."""
    def era_of(row: Mapping[str, Any]) -> str:
        return clean_title(row.get("era") or "", LABEL_CHARS)

    key_of = era_of
    if len({era_of(r) for r in rows}) < 2:
        def key_of(row: Mapping[str, Any]) -> str:
            return clean_title(row.get("subtopic") or row.get("era") or "", LABEL_CHARS)

    sizes: dict[str, int] = {}
    for row in rows:
        sizes[key_of(row)] = sizes.get(key_of(row), 0) + 1
    ordered = sorted(sizes, key=lambda k: (-sizes[k], k))
    kept = ordered if len(ordered) <= max_regions else ordered[: max_regions - 1]
    general, mixed = REGION_LABELS.get(lang, REGION_LABELS["kk"])
    topic_ids = [f"r{i + 1}" for i in range(len(kept))]
    labels = [name or general for name in kept]
    if len(ordered) > len(kept):
        topic_ids.append(f"r{len(kept) + 1}")
        labels.append(mixed)
    index = {name: topic_ids[i] for i, name in enumerate(kept)}
    rest = topic_ids[-1]
    return topic_ids, labels, [index.get(key_of(row), rest) for row in rows]


def paragraph_label(row: Mapping[str, Any]) -> str:
    title = clean_title(row.get("paragraph_title"), LABEL_CHARS)
    return clean_title(f"§{row.get('paragraph_no')} {title}", LABEL_CHARS) if row.get("paragraph_no") else title


def order_candidates(items: Sequence[DeckItem], seen: Mapping[str, Mapping[str, Any]], difficulty: int,
                     rng: random.Random) -> list[DeckItem]:
    """D45 реті: ойыншылар 14 күнде көрмегені, қиындығы жақыны, бұрын көрілгенінің ең ертедегісі, сосын кездейсоқ."""
    def key(item: DeckItem) -> tuple:
        row = seen.get(item.id) or {}
        seen_at = row.get("seen_at")
        stamp = seen_at.timestamp() if isinstance(seen_at, datetime) else float("-inf")
        return (bool(row.get("recent")), abs(item.difficulty - difficulty), seen_at is not None, stamp, rng.random())

    return sorted(items, key=key)


def _json(value: Any) -> Any:
    if value is None or isinstance(value, (dict, list)):
        return value
    return json.loads(value)


def tier_difficulty(tier: str | None) -> int:
    return TIER_DIFFICULTY.get(str(tier or ""), 2)


def sources_of(deck: Iterable[Mapping[str, Any]] | None) -> dict[str, str]:
    return {str(d["id"]): str(d["src"]) for d in deck or ()}


# ------------------------------------------------------------------ D100: карта колодалары ($0)

CARD_DECKS = 3            # term_card: бөлмеге ең көбі 3 карта, ойын біреуін кездейсоқ таңдайды
CARD_CANDIDATES = 12
CARD_GROUP_MIN = 8        # бір дәуірде осынша ұғым болса, санат — сол дәуір
ROLE_CARDS = 12
CARD_TRANSLATE_MAX = 40   # D103: ru/en карталарында аударылатын ұғым өкілдерінің ең көп саны
TERM_CHARS = 60
ARCHIVE_TITLE = "Тарихи мұрағат апаты"
ARCHIVE_TEXT = ("Мұрағатты өрт шалды. «{subject}» жинағының бәрін құтқаруға үлгермейсіздер: тек бірнеше оқиға мен "
                "дәуір болашаққа жетеді. Әрқайсыңыз бір элементті қорғайсыз — неге дәл ол сақталуы керек?")
FLAWS = (
    "Бұл тақырыптан банкте небәрі {n} сұрақ бар: дерегі аз.",
    "«{category}» кезеңінен бункерде басқа элемент те бар: біреуі ғана сыюы мүмкін.",
    "Жалғыз өзі қалса, оқиғаның себебі мен салдары түсініксіз болады.",
    "Бүгінгі өмірмен байланысын дәлелдеу оңай емес.",
    "Оны білмейтін адам басқа оқиғамен шатастыруы мүмкін.",
)


def group_concepts(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Ұғымдар (термин + санат): қайталанбайды, банкте көп кездесетіні алдымен. ids — (көз, id) жұптары."""
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        term = clean_title(row.get("term"), TERM_CHARS)
        key = normalize_key(term, TERM_CHARS)
        if not key:
            continue
        concept = found.setdefault(key, {"term": term, "category": clean_title(row.get("category"), LABEL_CHARS),
                                         "ids": [], "n": 0})
        concept["n"] += 1
        if row.get("id"):
            concept["ids"].append((str(row.get("src") or "examiner"), str(row["id"])))
    return sorted(found.values(), key=lambda c: (-c["n"], c["term"]))


def exam_concepts(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Банк жолдары: тақырыпша — термин (жоқ болса дәуір), дәуір — санат."""
    return group_concepts({"term": r.get("subtopic") or r.get("era"), "category": r.get("era") or "",
                           "src": "examiner", "id": r.get("question_id")} for r in rows)


def term_cards(concepts: Sequence[Mapping[str, Any]], fallback: str, rng: random.Random) -> list[dict[str, Any]]:
    """«Шпион» карталары: бір дәуірде ұғым көп болса, санат — дәуір; әйтпесе — пән (бүкіл тізімнен)."""
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for concept in concepts:
        if concept["category"]:
            groups.setdefault(concept["category"], []).append(concept)
    pools = [(cat, items) for cat, items in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0]))
             if len(items) >= CARD_GROUP_MIN and len(groups) > 1]
    pools.append((fallback, list(concepts)))
    cards: list[dict[str, Any]] = []
    for category, items in pools[:CARD_DECKS]:
        if len(items) < 2:
            continue
        sample = rng.sample(list(items), min(CARD_CANDIDATES, len(items)))
        cards.append({"term": rng.choice(sample)["term"], "category": clean_title(category, LABEL_CHARS),
                      "candidates": [c["term"] for c in sample]})
    return cards


def fact_text(content: Any, correct: str) -> str | None:
    """Тест дерегі: «сұрақ — дұрыс жауап» (кілт тек осы серверлік мәтінге, клиентке нұсқалар бармайды)."""
    content = _json(content) or {}
    stem = clean_title(content.get("stem"), 140)
    answer = next((clean_title(o.get("text"), 80) for o in content.get("options") or []
                   if str(o.get("id")) == correct), "")
    return f"{stem} — {answer}" if stem and answer else None


# D103: «Бункер» мәтіндері ru/en тілінде (kk — жоғарыдағы тұрақтылар, бұрынғыдай).
ROLE_TEXTS: dict[str, dict[str, Any]] = {
    "kk": {"title": ARCHIVE_TITLE, "text": ARCHIVE_TEXT, "flaws": FLAWS, "fact": "Дерек: {fact}",
           "bank": "Банкте {n} сұрақпен бекітілген тақырып.", "subject": "Тарих"},
    "ru": {"title": "Катастрофа в историческом архиве",
           "text": ("Архив охватил пожар. Спасти всё собрание «{subject}» вы не успеете: в будущее попадут лишь "
                    "несколько событий и эпох. Каждый из вас защищает один элемент — почему сохранить нужно именно его?"),
           "flaws": ("По этой теме в банке всего {n} вопроса: сведений мало.",
                     "Из периода «{category}» в бункере есть и другой элемент: поместится только один.",
                     "Если он останется один, причины и последствия события будут непонятны.",
                     "Связь с сегодняшней жизнью доказать непросто.",
                     "Кто его не знает, может спутать с другим событием."),
           "fact": "Факт: {fact}", "bank": "Тема подтверждена {n} вопросами банка.", "subject": "История"},
    "en": {"title": "Disaster in the history archive",
           "text": ("A fire has broken out in the archive. You can't save the whole “{subject}” collection: only a few "
                    "events and eras will reach the future. Each of you defends one item — why must it be the one?"),
           "flaws": ("The bank has only {n} questions on this topic: little evidence.",
                     "The bunker holds another item from “{category}”: only one may fit.",
                     "Left alone, the event's causes and effects would be unclear.",
                     "Its link to today's life is hard to prove.",
                     "Someone who doesn't know it may confuse it with another event."),
           "fact": "Fact: {fact}", "bank": "A topic backed by {n} bank questions.", "subject": "History"},
}


def role_deck(concepts: Sequence[Mapping[str, Any]], facts: Mapping[str, str], subject: str,
              lang: str = "kk") -> dict[str, Any]:
    """«Тарихи мұрағат апаты»: әр ұғым — бір элемент. Күшті жағы — банктің дерегі, әлсіз жағы — үлгі (LLM жоқ)."""
    texts = ROLE_TEXTS.get(lang, ROLE_TEXTS["kk"])
    flaws = texts["flaws"]
    chosen = list(concepts[:ROLE_CARDS])
    categories = Counter(c["category"] for c in chosen if c["category"])
    roles = []
    for index, concept in enumerate(chosen):
        fact = next((facts[qid] for _, qid in concept["ids"] if qid in facts), None)
        if concept["n"] <= 2:
            flaw = flaws[0].format(n=concept["n"])
        elif concept["category"] and categories[concept["category"]] > 1:
            flaw = flaws[1].format(category=concept["category"])
        else:
            flaw = flaws[2 + index % 3]
        roles.append({"title": concept["term"],
                      "strength": texts["fact"].format(fact=fact) if fact else texts["bank"].format(n=concept["n"]),
                      "flaw": flaw})
    return {"title": texts["title"], "text": texts["text"].format(subject=subject or texts["subject"]), "roles": roles}


def card_count(fmt: str, cards: Sequence[Mapping[str, Any]]) -> int:
    """Бөлмеге жететін элемент: term_card — ең үлкен үміткерлер тізімі, role_card — ең көп рөл."""
    if fmt == "term_card":
        return max((len({normalize_key(t, TERM_CHARS) for t in card["candidates"]}) for card in cards), default=0)
    return max((len({normalize_key(r["title"], TERM_CHARS) for r in card["roles"]}) for card in cards), default=0)


# ------------------------------------------------------------------ колода құру (I/O)


class BankShort(Exception):
    """Масштабта сұрақ жеткіліксіз: `found` — табылғаны, `needed` — керегі."""

    def __init__(self, found: int, needed: int, unit: str = "сұрақ") -> None:
        super().__init__(f"{found} < {needed}")
        self.found = found
        self.needed = needed
        self.unit = unit


class GenerationLimit(Exception):
    """Пайдаланушының бүгінгі генерация шегі бітті (емтиханмен ортақ), ал банк ойынға жетпейді."""


@dataclass
class SubjectInfo:
    subject_id: str
    title: str
    mcq: int
    can_generate: bool

    def to_json(self) -> dict[str, Any]:
        return {"subject_id": self.subject_id, "title": self.title, "mcq": self.mcq, "can_generate": self.can_generate}


class QuestionBank:
    """Колода құрушы. `examiner` — () -> ExaminerService (тестте — жалған): гибридті іздеу мен генерация сонда.
    `rag` — оқулық базасы (оқулығы бар пәндер, § атаулары)."""

    def __init__(self, pool: Any, *, rag: Any, rng: random.Random, examiner: Any) -> None:
        self._pool = pool
        self._rag = rag
        self._rng = rng
        self._examiner = examiner

    async def _textbook_subjects(self) -> list[dict[str, Any]]:
        return [dict(r) for r in await self._rag.fetch(RAG_SUBJECTS)]

    async def subjects(self, lang: str = "kk") -> list[SubjectInfo]:
        """«Пәндер»: банкте тесті бар не RAG базасында оқулығы бар пәндер. Генерация — тек оқулығы барына.
        D103: атауы сұраныстың тілінде, Supabase-тен (RAG базасындағы пәндер көшірмесі ескі болуы мүмкін)."""
        async with self._pool.acquire() as conn:
            bank = [dict(r) for r in await conn.fetch(BANK_SUBJECTS)]
        textbooks = await self._textbook_subjects()
        generate = on_demand_enabled()
        with_textbook = {r["subject_id"] for r in textbooks}
        found = {r["subject_id"]: SubjectInfo(r["subject_id"], r["title"], int(r["mcq"]),
                                              generate and r["subject_id"] in with_textbook) for r in bank}
        for row in textbooks:
            found.setdefault(row["subject_id"], SubjectInfo(row["subject_id"], row["title"], 0, generate))
        titles = await subject_titles(self._pool, found, lang)
        for subject_id, info in found.items():
            info.title = titles.get(subject_id, info.title)
        return list(found.values())

    async def _can_generate(self, subject_id: str) -> bool:
        return on_demand_enabled() and subject_id in {r["subject_id"] for r in await self._textbook_subjects()}

    async def _limit_reached(self, user_id: str, examiner: Any) -> bool:
        """Күндік шек емтиханмен ортақ: емтиханның генерация сессиялары + ойынның генерацияланған бөлмелері."""
        async with self._pool.acquire() as conn:
            rooms = int(await conn.fetchval(ROOMS_GENERATED_TODAY, user_id) or 0)
        return rooms + await examiner.on_demand_used_today(user_id) >= on_demand_daily_limit()

    async def preview(self, user_id: str, subject_id: str, topic_query: str | None, *, needed: int,
                      lang: str = "kk", formats: Sequence[str] = TASK_FORMATS) -> dict[str, Any]:
        """Бөлме ашпай: банкте қанша табылады (метадерек, LLM мен вектор жоқ) және ЖИ қанша тапсырма құрады.
        D104: аралас деңгейге жетпейтін форматтар да (ең көбі GEN_CAP) генерацияға кіреді."""
        examiner = await self._examiner()
        can_generate = await self._can_generate(subject_id)
        found = await examiner.assemble_tasks(user_id, subject_id, clean_query(topic_query), deck_size(needed),
                                              formats=list(formats), lang=lang, generate=can_generate, cap=GEN_CAP,
                                              bank_only=True)
        available = len(found.question_ids)
        deficit = min(GEN_CAP, max(found.deficit, needed - available)) if can_generate else 0
        return {"available": available, "needed": needed, "deficit": deficit, "generate": bool(deficit),
                "ready": available >= needed or available + deficit >= needed, "can_generate": can_generate}

    async def needs_generation(self, user_id: str, subject_id: str, topic_query: str | None, *, min_bank: int,
                               lang: str = "kk", formats: Sequence[str] = TASK_FORMATS) -> bool:
        """D104: бөлмені фонда дайындау керек пе — генерация мүмкін, шек бітпеген және банктің өзі аралас колодаға
        жетпейді. Тек метадерек ($0, LLM жоқ)."""
        if not await self._can_generate(subject_id):
            return False
        examiner = await self._examiner()
        if await self._limit_reached(user_id, examiner):
            return False
        found = await examiner.assemble_tasks(user_id, subject_id, clean_query(topic_query), deck_size(min_bank),
                                              formats=list(formats), lang=lang, generate=True, cap=GEN_CAP,
                                              bank_only=True)
        return found.deficit > 0

    async def subject_deck(self, user_id: str, subject_id: str, topic_query: str | None, *, min_bank: int,
                           lang: str = "kk", formats: Sequence[str] = TASK_FORMATS) -> Deck:
        """D104: аралас деңгейлі колода — емтихан банкі бірінші, аралас құрамға жетпегені (ең көбі GEN_CAP)
        § мәтінінен генерацияланып, банкте қалады. Күндік шек біткенде генерация жоқ: колода банктің өзінен.
        D103: ru/en бөлмеде колоданың жетпейтін аудармалары емтихан сервисінде бір рет жасалады (кэш); сәтсіз
        болса, тапсырма қазақша беріледі."""
        examiner = await self._examiner()
        query = clean_query(topic_query)
        can_generate = await self._can_generate(subject_id)
        limited = can_generate and await self._limit_reached(user_id, examiner)
        # LLM шақырылуы мүмкін: games_svc байланысы бұл кезде ұсталмайды.
        assembly = await examiner.assemble_tasks(user_id, subject_id, query, deck_size(min_bank),
                                                 formats=list(formats), lang=lang,
                                                 generate=can_generate and not limited, cap=GEN_CAP)
        ids = list(dict.fromkeys(assembly.question_ids))
        if len(ids) < min_bank:
            if limited:
                raise GenerationLimit()
            raise BankShort(len(ids), min_bank)
        # D104: kk бөлмеде де — басқа тілде құрылған тапсырманың қазақшасы (қазақ түпнұсқаға ештеңе жасалмайды).
        await examiner.ensure_translations(ids, lang)
        async with self._pool.acquire() as conn:
            meta = {r["question_id"]: dict(r) for r in await conn.fetch(TASK_ITEMS, ids, lang)}
        rows = [meta[qid] for qid in ids if qid in meta]
        if len(rows) < min_bank:
            raise BankShort(len(rows), min_bank)
        await self._label_paragraphs(rows)
        topic_ids, labels, keys = regions(rows, lang=lang)
        items = [DeckItem("examiner", r["question_id"], key, tier_difficulty(r["tier"]), str(r.get("format") or "mcq"),
                          int(r.get("level") or 1)) for r, key in zip(rows, keys)]
        extra = {"lang": lang} if lang != "kk" else {}
        return Deck(topic_ids, labels, items, {"topic_query": query, "generated": assembly.generated,
                                               "from_bank": assembly.from_bank, **extra})

    async def _label_paragraphs(self, rows: list[dict[str, Any]]) -> None:
        """Дәуірі жоқ (генерацияланған) сұрақтың аймағы — оның §-і: «§12 Абылай хан»."""
        bare = list(dict.fromkeys(r["topic_id"] for r in rows if not r.get("era") and r.get("topic_id")))
        if not bare:
            return
        labels = {r["topic_id"]: paragraph_label(r) for r in await self._rag.fetch(RAG_PARAGRAPH_LABELS, bare)}
        for row in rows:
            if not row.get("era") and row.get("topic_id") in labels:
                row["era"] = labels[row["topic_id"]]

    # -------------------------------------------------------------- D100: карта колодалары ($0)

    @staticmethod
    async def _facts(conn: Any, question_ids: Sequence[str], lang: str = "kk") -> dict[str, str]:
        """Ұғымның бір тест дерегі (сұрақ — жауап): «Бункер» элементінің күшті жағы."""
        facts: dict[str, str] = {}
        ids = [qid for qid in question_ids if _uuid_like(qid)]
        if ids:
            rows = await (conn.fetch(CARD_FACTS_EXAMINER, ids) if lang == "kk" else conn.fetch(CARD_FACTS_LANG, ids, lang))
            for row in rows:
                text = fact_text(row["content"], str(row["correct_option_id"] or ""))
                if text:
                    facts[row["question_id"]] = text
        return facts

    async def _translated_terms(self, rows: list[dict[str, Any]], lang: str) -> list[dict[str, Any]]:
        """D103: карта ұғымдары (тақырыпша, дәуір) ru/en тілінде. Әр ұғымның бір өкілі аударылады (кэш; импортталған
        банктің ru аудармасы бар — $0), аударма атау бойынша сол ұғымның барлық жолына қойылады: бір ұғым екі тілде
        екі ұғым болып кетпейді. Аудармасы жоқ ұғым қазақша қалады."""
        representatives = [c["ids"][0][1] for c in exam_concepts(rows)[:CARD_TRANSLATE_MAX] if c["ids"]]
        examiner = await self._examiner()
        await examiner.ensure_translations(representatives, lang)
        async with self._pool.acquire() as conn:
            meta = {r["question_id"]: r for r in await conn.fetch(EXAMINER_META_LANG, [r["question_id"] for r in rows],
                                                                   lang)}
        eras: dict[str, str] = {}
        subtopics: dict[str, str] = {}
        for row in rows:
            translated = meta.get(row["question_id"])
            if translated is None:
                continue
            if row.get("era") and translated["era"] and translated["era"] != row["era"]:
                eras.setdefault(row["era"], translated["era"])
            if row.get("subtopic") and translated["subtopic"] and translated["subtopic"] != row["subtopic"]:
                subtopics.setdefault(row["subtopic"], translated["subtopic"])
        return [row | {"era": eras.get(row.get("era"), row.get("era")),
                       "subtopic": subtopics.get(row.get("subtopic"), row.get("subtopic"))} for row in rows]

    async def subject_cards(self, subject_id: str, topic_query: str | None, *, fmt: str, need: int,
                            lang: str = "kk") -> Deck:
        """«Шпион» мен «Бункер»: банктің тақырыпшалары мен дәуірлері — ұғымдар. LLM жоқ (ru/en-да — тек жетпейтін
        аударма, бір рет)."""
        query = clean_query(topic_query)
        async with self._pool.acquire() as conn:
            rows = [dict(r) for r in await conn.fetch(EXAMINER_POOL, subject_id, None, like_patterns(query), POOL_LIMIT)]
            title = next((r["title"] for r in await conn.fetch(BANK_SUBJECTS) if r["subject_id"] == subject_id), "")
        if lang != "kk":  # D103: «Бункер» сценарийіндегі пән атауы бөлменің тілінде
            title = (await subject_titles(self._pool, [subject_id], lang)).get(subject_id, title)
        if lang != "kk" and rows:
            rows = await self._translated_terms(rows, lang)   # LLM мүмкін: байланыс ұсталмайды
        async with self._pool.acquire() as conn:
            concepts = exam_concepts(rows)
            if fmt == "term_card":
                cards = term_cards(concepts, title, self._rng)
            else:
                chosen = concepts[:ROLE_CARDS]
                facts = await self._facts(conn, [c["ids"][0][1] for c in chosen if c["ids"]], lang)
                cards = [role_deck(chosen, facts, title, lang)] if chosen else []
        count = card_count(fmt, cards)
        if count < need:
            raise BankShort(count, need, "элемент")
        label = f"{title} · {query}" if query else title
        extra = {"lang": lang} if lang != "kk" else {}
        return Deck(["cards"], [clean_title(label or "Пән", 120)], [],
                    {"cards": cards, "card_count": count, "topic_query": query, "generated": 0, **extra})

    async def card_preview(self, subject_id: str, topic_query: str | None, *, fmt: str, need: int) -> dict[str, Any]:
        try:
            deck = await self.subject_cards(subject_id, topic_query, fmt=fmt, need=need)
            available = int(deck.meta["card_count"])
        except BankShort as exc:
            available = exc.found
        return {"available": available, "needed": need, "deficit": 0, "generate": False, "ready": available >= need,
                "can_generate": False, "unit": "cards"}


class DeckQuestions:
    """Колодадан сұрақ (`QuestionSource`): D45 реті сақталады, мазмұн көзінен оқылады, кілт тек серверде."""

    LOAD_TRIES = 5

    def __init__(self, conn: Any, deck: Sequence[Mapping[str, Any]], labels: Mapping[str, str], rng: random.Random,
                 lang: str = "kk") -> None:
        self._conn = conn
        self._items = [DeckItem.from_json(d) for d in deck]
        self._labels = dict(labels)
        self._rng = rng
        self._lang = lang   # D103: бөлменің тілі — сұрақ аудармасымен (болмаса қазақша) беріледі

    async def take(self, *, topic_ids: Sequence[str], difficulty: int, viewers: Sequence[str],
                   exclude: Sequence[str]) -> Any:
        wanted, skip = set(topic_ids), set(exclude)
        pool = [i for i in self._items if i.topic in wanted and i.id not in skip and i.format in PLAYABLE_FORMATS
                and i.src in ITEM_SOURCES]
        if not pool:
            return None
        viewers = [v for v in viewers if _uuid_like(v)]
        seen = {}
        if viewers:
            seen = {r["question_id"]: r for r in await self._conn.fetch(SEEN, viewers, [i.id for i in pool])}
        for item in order_candidates(pool, seen, int(difficulty), self._rng)[: self.LOAD_TRIES]:
            question = await self._load(item)
            if question is not None:
                return question
        return None

    async def _load(self, item: DeckItem) -> Any:
        from .engines.base import Question

        if item.src == "examiner":
            # D104: кез келген код форматы бір көпірден (мазмұны бөлме тілінде, кілті — серверде).
            row = await self._conn.fetchrow(TASK_ITEMS, [item.id], self._lang)
            if row is None:
                return None  # тапсырма ойын кезінде шығарылып тасталды
            return task_question(item, row, self._labels.get(item.topic, ""))
        else:
            row = await self._conn.fetchrow(GAME_ITEMS, [item.id])
            key = (_json(row["answer_key"]) or {}) if row else {}
        if row is None:
            return None  # сұрақ ойын кезінде шығарылып тасталды
        content = _json(row["content"]) or {}
        options = tuple({"id": str(o["id"]), "text": str(o["text"])} for o in content.get("options") or [])
        correct = str(key.get("correct_option_id") or "")
        paragraph = row["paragraph"] if item.src == "game" else self._labels.get(item.topic, "")
        paragraph = clean_title(paragraph, LABEL_CHARS)
        if len(options) < 2 or correct not in {o["id"] for o in options}:
            return None
        return Question(item.id, item.topic, paragraph, item.difficulty, str(content.get("stem") or ""), options,
                        correct, item.format or "mcq")


def task_question(item: DeckItem, row: Mapping[str, Any], label: str) -> Any:
    """D104: көпірдің жолынан ойын сұрағы. Тест — бұрынғы пішін (stem, options, correct); басқа код форматы —
    `content` (клиентке) және `key` (тек серверде). Бұзылған жол — None (ойын келесісін алады)."""
    from .engines.base import Question

    fmt = str(row.get("format") or "mcq")
    content = _json(row.get("content")) or {}
    key = _json(row.get("key")) or {}
    paragraph = clean_title(label, LABEL_CHARS)
    explanation = str(row.get("explanation") or "")
    level = int(row.get("level") or item.level or 1)
    if fmt == "mcq":
        options = tuple({"id": str(o["id"]), "text": str(o["text"])} for o in content.get("options") or [])
        correct = str(key.get("correct_option_id") or "")
        if len(options) < 2 or correct not in {o["id"] for o in options}:
            return None
        return Question(item.id, item.topic, paragraph, item.difficulty, str(content.get("stem") or ""), options,
                        correct, "mcq", explanation, level=level)
    if fmt not in TASK_FORMATS or not key or not (content.get("stem") or content.get("statement")):
        return None
    truth = bool(key.get("is_true")) if fmt == "true_false_fix" else None
    return Question(item.id, item.topic, paragraph, item.difficulty, str(content.get("stem") or ""), (), "", fmt,
                    explanation, truth, content=content, key=key, level=level)


def _uuid_like(value: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-fA-F-]{36}", str(value)))
