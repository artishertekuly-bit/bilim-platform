"""Tutor-дың деректі оқуы: үміткер түйіндер (0-қадам), оқушы күйі, алғышарттар, оқулық чанктары (3-қадам).

LightRAG кітапханасы іске қосылмайды: оның деректері postgres иеленетін corpus көріністері мен
`corpus.match_entities` / `corpus.match_chunks` функциялары арқылы оқылады (D86). Бір қадамның оқулары
біріккен сұрауларда (queries.VECTOR_HITS, queries.CANDIDATES, queries.GRAPH) жүреді (D88).

Векторлық іздеу мен чанк мәтіні (`VECTOR_HITS`, `node_chunks`) RAG базасынан (`rag` аргументі, RAG_DATABASE_URL),
түйіндер мен оқушы күйі Supabase-тен (`db` / `conn`) оқылады. `rag` берілмесе, бәрі бір базадан.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import queries as Q
from .aliases import GENERIC_WORDS, mentions
from .db import vector_literal
from .engine import DESCRIPTION_UNITS_CHARS, NodeState, info_units

VECTOR_ENTITY_LIMIT = 40
VECTOR_NODE_LIMIT = 6
MAX_CANDIDATES = 8
VECTOR_CHUNK_LIMIT = 4   # кілт сөз бойынша қайта реттелетін векторлық чанктар
NODE_CHUNK_LIMIT = 2
MAX_CHUNKS = 2           # жауапқа 1–2 дәл чанк (D88)
CHUNK_EXCERPT_CHARS = 900
# D105: контекст көлемі сұраудың ауқымына қарай: нақты сұрақ — шағын, кең сұрақ — толық. (чанк саны, үзінді ұзындығы)
CONTEXT_BUDGETS: dict[str, tuple[int, int]] = {
    "narrow": (2, 850),   # D109: 600 → 850, нақты сұрақтың күні мен есімі көрші сөйлемде қалмас үшін
    "default": (MAX_CHUNKS, CHUNK_EXCERPT_CHARS),
    "broad": (3, 1200),
}
_BRIEF_RE = re.compile(
    r"қысқаша|қысқа\s+(?:айт|түсіндір|жауап)|бір\s+сөйлем|кратко|коротко|в\s+двух\s+словах"
    r"|\bbriefly\b|\bin\s+short\b|\bshort\s+answer\b",
    re.IGNORECASE,
)
_BROAD_RE = re.compile(
    r"толық|толығырақ|кеңірек|егжей|жалпы\s+(?:айт|түсіндір|мәлімет)|бәрін|туралы\s+айт"
    r"|подробн|расскажи\s+(?:о|об|про)\b|вс[её]\s+о\b|\bin\s+detail\b|\btell\s+me\s+about\b|\beverything\s+about\b",
    re.IGNORECASE,
)


def context_scope(intent: str, evidence_mode: str, *texts: str) -> str:
    """narrow | default | broad. Оқушының өз сөзі («қысқаша», «толық», «... туралы айтып бер») тегтен басым."""
    joined = " ".join(t for t in texts if t)
    if _BRIEF_RE.search(joined):
        return "narrow"
    if _BROAD_RE.search(joined) or intent == "TOPIC_EXPLORE" or evidence_mode == "BROAD":
        return "broad"
    return "narrow" if intent == "FACT_LOOKUP" else "default"
CHUNK_HEAD_CHARS = 160
DEPENDENTS_LIMIT = 8
MAX_KEYWORDS = 10
MIN_KEYWORD_CHARS = 3
ALIAS_PAGE_ROWS = 2000   # statement_timeout (15 с) баяу желіде де бір бетке жетеді


@dataclass(frozen=True)
class NodeInfo:
    node_id: int
    name: str
    entity_type: str
    description: str
    entity_ids: tuple[str, ...]
    grade: int | None
    paragraph_no: str | None
    topic_id: str | None
    order_key: int | None


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else (value if value is not None else [])


def node_from(row: Any) -> NodeInfo:
    return NodeInfo(
        node_id=int(row["node_id"]),
        name=row["canonical_name"],
        entity_type=row["entity_type"],
        description=row["description"] or "",
        entity_ids=tuple(row["lightrag_entity_ids"] or ()),
        grade=row["grade"],
        paragraph_no=row["paragraph_no"],
        topic_id=row["topic_id"],
        order_key=row["order_key"],
    )


def _time(value: Any) -> datetime:
    return datetime.fromisoformat(value) if isinstance(value, str) else value


def state_from(row: Any) -> NodeState:
    return NodeState(
        mastery=float(row["initial_mastery"]),
        bloom_level=row["bloom_level"],
        review_count=int(row["review_count"]),
        fail_streak=int(row["fail_streak"]),
        error_type=row["error_type"],
        last_interaction=_time(row["last_interaction"]),
    )


# ------------------------------------------------------------------ атаулар (aliases.py кэші)


async def alias_rows(
    conn: Any, *, page_rows: int = ALIAS_PAGE_ROWS, books: Sequence[str] = (),
) -> list[tuple[str, int, str | None]]:
    """Оқуға жарайтын түйіндердің атаулары мен кітабы, беттеп (keyset): бір үлкен сұрау баяу желіде statement_timeout-қа ұшырайды.
    `books` берілсе — тек сол пәннің кітаптарындағы түйіндер (Phase C); бос — бәрі (бұрынғыдай)."""
    out: list[tuple[str, int, str | None]] = []
    last: tuple[int, str] = (-1, "")
    scope = [list(books)] if books else []
    while True:
        rows = await conn.fetch(Q.ALIAS_PAGE_SCOPED if books else Q.ALIAS_PAGE, last[0], last[1], page_rows, *scope)
        out.extend((r["alias"], int(r["node_id"]), r.get("book")) for r in rows)
        if len(rows) < page_rows:
            return out
        last = (int(rows[-1]["node_id"]), rows[-1]["alias"])


# ------------------------------------------------------------------ 0-қадам: үміткерлер (бір сұрау)


@dataclass
class CandidateData:
    ranked: dict[int, list[int]] = field(default_factory=dict)  # вектордың реті (1-ден) → node_id-лер
    nodes: dict[int, NodeInfo] = field(default_factory=dict)
    prev_prereqs: list[int] = field(default_factory=list)
    chunks: list[tuple[str, str]] = field(default_factory=list)


async def candidates(
    db: Any,
    vectors: Sequence[Sequence[float]],
    *,
    chunk_vector: int,
    explicit_ids: Iterable[int],
    prev_focus: int | None,
    subject_id: str | None,
    rag: Any = None,
    books: Sequence[str] = (),
) -> CandidateData:
    """Векторларға жақын түйіндер (әр векторға ≤ 6), аталған id-лердің түйіндері, алдыңғы фокустың алғышарттары
    және `chunk_vector`-ші (1-ден) вектор бойынша чанктар. Векторлық бөлігі RAG базасында бір барып-қайтуда
    (векторлар бір-ақ рет жіберіледі, тек `subject_id` пәні), түйіндері Supabase-те бір барып-қайтуда.
    `db` пен `rag` — пул не қосылым."""
    ids = sorted({int(i) for i in explicit_ids if i is not None})
    data = CandidateData()
    if not vectors and not ids and prev_focus is None:
        return data
    ords: list[int] = []
    entities: list[str] = []
    distances: list[float] = []
    if vectors and subject_id:
        hits = await (rag or db).fetchrow(
            Q.VECTOR_HITS, [vector_literal(list(v)) for v in vectors], chunk_vector, VECTOR_CHUNK_LIMIT, subject_id,
        )
        for item in _json(hits["entities"]):
            ords.append(int(item["ord"]))
            entities.append(item["entity"])
            distances.append(float(item["distance"]))
        data.chunks = [(c["chunk_id"], c["content"]) for c in _json(hits["chunks"])]
    if not entities and not ids and prev_focus is None:
        return data
    # Phase C: пәннің кітаптары белгілі болса — түйіндер сол пәнмен шектеледі (бөтен пәннің аты аталса да кірмейді).
    if books:
        row = await db.fetchrow(Q.CANDIDATES_SCOPED, ords, entities, distances, ids, prev_focus, VECTOR_NODE_LIMIT,
                                list(books))
    else:
        row = await db.fetchrow(Q.CANDIDATES, ords, entities, distances, ids, prev_focus, VECTOR_NODE_LIMIT)
    for item in _json(row["ranked"]):
        data.ranked.setdefault(int(item["ord"]), []).append(int(item["node_id"]))
    data.nodes = {int(n["node_id"]): node_from(n) for n in _json(row["nodes"])}
    data.prev_prereqs = [int(i) for i in _json(row["prev_prereqs"])]
    return data


# ------------------------------------------------------------------ 2-қадам: граф және күй (бір сұрау)


@dataclass
class GraphData:
    prereqs: dict[int, list[int]] = field(default_factory=dict)
    deps: dict[int, list[int]] = field(default_factory=dict)
    nodes: dict[int, NodeInfo] = field(default_factory=dict)   # үміткерлерден тыс көршілер
    states: dict[int, NodeState] = field(default_factory=dict)
    errors: list[tuple[str, str]] = field(default_factory=list)  # соңғы қате түсініктер (ат, GAP/MISC)
    fanout: dict[int, int] = field(default_factory=dict)  # Red-team H4: алғышарт неше түйіннің алғышарты


async def graph(conn: Any, student_id: str, node_ids: Iterable[int]) -> GraphData:
    """Үміткерлердің алғышарттары мен тәуелділері (`1_hop_forward`, ≤ 8), көршілердің түйіні және оқушы күйі.
    Фокус әлі белгісіз (тег шақыруымен қатар жүреді), сондықтан барлық үміткер үшін алынады."""
    ids = sorted({int(i) for i in node_ids if i is not None})
    if not ids:
        return GraphData()
    row = await conn.fetchrow(Q.GRAPH, student_id, ids, DEPENDENTS_LIMIT)
    data = GraphData()
    for item in _json(row["prereqs"]):
        data.prereqs.setdefault(int(item["node_id"]), []).append(int(item["prereq"]))
        if item.get("fanout") is not None:
            data.fanout[int(item["prereq"])] = int(item["fanout"])
    for item in _json(row["deps"]):
        data.deps.setdefault(int(item["of"]), []).append(int(item["node_id"]))
    data.nodes = {int(n["node_id"]): node_from(n) for n in _json(row["nodes"])}
    data.states = {int(s["node_id"]): state_from(s) for s in _json(row["states"])}
    data.errors = [(e["name"], e["error"]) for e in _json(row["errors"])]
    return data


# ------------------------------------------------------------------ ағаш: баяу жол (compare-and-swap сәтсіз болса)


async def states(conn: Any, student_id: str, node_ids: Iterable[int], *, lock: bool = False) -> dict[int, NodeState]:
    ids = sorted({int(i) for i in node_ids if i is not None})
    if not ids:
        return {}
    rows = await conn.fetch(
        "/* tutor:states */ select node_id, initial_mastery, bloom_level, review_count, fail_streak, error_type, "
        "last_interaction from tutor.student_knowledge_tree where student_id = $1::uuid and node_id = any($2::bigint[]) "
        "order by node_id" + (" for update" if lock else ""),
        student_id, ids,
    )
    return {int(r["node_id"]): state_from(r) for r in rows}


async def save_state(conn: Any, student_id: str, node_id: int, state: NodeState) -> None:
    await conn.execute(
        """/* tutor:save_state */
        insert into tutor.student_knowledge_tree
          (student_id, node_id, initial_mastery, bloom_level, review_count, fail_streak, error_type, last_interaction)
        values ($1::uuid, $2, $3, $4, $5, $6, $7, $8)
        on conflict (student_id, node_id) do update set
          initial_mastery = excluded.initial_mastery, bloom_level = excluded.bloom_level,
          review_count = excluded.review_count, fail_streak = excluded.fail_streak,
          error_type = excluded.error_type, last_interaction = excluded.last_interaction
        """,
        student_id, node_id, state.mastery, state.bloom_level, state.review_count, state.fail_streak,
        state.error_type, state.last_interaction,
    )


# ------------------------------------------------------------------ кілт сөз (3-қадам, D87)


_RANGE_RE = re.compile(r"\d+\s*[-–—]\s*\d+")
_NUMBER_RE = re.compile(r"\d{2,4}")


def _expand_term(term: str) -> list[str]:
    """Жыл не сан аралығы («1465-1466», «1465–1466 жылдар») мәтінде бөлек жазылады: сандарды бөлек іздейміз.
    Таза аралық («1465—1466») тек сандарға ауысады, сөзі бар аралықтың өзі де қалады."""
    if not _RANGE_RE.search(term):
        return [term]
    numbers = [n for span in _RANGE_RE.findall(term) for n in _NUMBER_RE.findall(span)]
    keep = [term] if any(ch.isalpha() for ch in term) else []
    return keep + numbers


def keyword_terms(
    hl_keywords: Sequence[str], ll_keywords: Sequence[str], *, expand: Callable[[str], list[str]] | None = None,
) -> list[tuple[str, int]]:
    """1-қадамның hl/ll кілт сөздері (personarag §7) → (кіші әріппен, салмақ). Көп сөзді мен санды — 2.
    `expand` — пәннің ережесі (Phase C: `pack.expand_term`); әдепкі — тарихтың жыл аралығы."""
    expand = expand or _expand_term
    out: dict[str, int] = {}
    for raw in [*ll_keywords, *hl_keywords]:
        for term in expand(" ".join((raw or "").lower().split())):
            if len(term) < MIN_KEYWORD_CHARS and not term.isdigit() or term in out or term in GENERIC_WORDS:
                continue
            out[term] = 2 if (" " in term or any(ch.isdigit() for ch in term)) else 1
            if len(out) >= MAX_KEYWORDS:
                return list(out.items())
    return list(out.items())


def keyword_score(content: str, terms: Sequence[tuple[str, int]]) -> int:
    """Мәтінде кездескен кілт сөздің салмағы; чанктың тақырып жолында («[Оқулық: … | Тақырып: …]») да болса —
    тағы бір рет: бөлімнің өз аты кілт сөзді атаса, чанк сол тақырып туралы. node_chunks SQL-і де дәл осылай санайды."""
    text = " ".join((content or "").lower().split())
    head = text.split("]", 1)[0] if text.startswith("[") else ""
    return sum(weight * ((term in text) + (term in head)) for term, weight in terms)


async def node_chunks(
    rag: Any,
    entity_ids: Sequence[str],
    terms: Sequence[tuple[str, int]] = (),
    *,
    subject_id: str | None,
    extra_entity_ids: Sequence[str] = (),
    focal_entity_ids: Sequence[str] = (),
    limit: int = NODE_CHUNK_LIMIT,
) -> list[tuple[str, str, int, int]]:
    """Түйін entity-лері кездесетін чанктар: кілт сөзі көп сәйкескені алдымен, тең болса — негізгі түйіндікі
    (фокус / аталық / көпір), содан кейін оқулық реті бойынша.

    `extra_entity_ids` — мәтінде аты аталған ұғымдар мен алдыңғы фокус (D87): тег моделі фокус етіп таңдаған
    оқиға түйінінің чанкі аз не бөтен тарауда болса да, дұрыс чанк кілт сөз арқылы табылады.
    Кілт сөз сүзгі емес, басымдық: ұпайы 0 чанк та қайтады, бірақ compose_chunks оны векторлық чанктардан кейін қояды.
    Тек corpus оқиды: `rag` — RAG базасының пулы не қосылымы. Байланыстар тек `subject_id` пәнінен
    (entity атаулары пәндер арасында қайталанады).
    """
    primary = list(dict.fromkeys(entity_ids))
    pool = list(dict.fromkeys([*primary, *extra_entity_ids]))
    if not pool or not subject_id:
        return []
    focal = list(dict.fromkeys(focal_entity_ids)) or primary
    near = [e for e in primary if e not in focal]
    # D105: граф қашықтығы бойынша ранкинг (TIER_WEIGHT): 0 — фокустың өз чанкы, 1 — көрші (аталық/көпір),
    # 2 — мәтінде аталған басқа ұғым не алдыңғы фокус. Реті: қашықтық салмағы + кілт сөз ұпайы.
    # materialized: мәтін бір рет қалыпқа келтіріледі, әр кілт сөз үшін қайта есептелмейді (86 чанк: 186 → 26 мс).
    rows = await rag.fetch(
        """/* tutor:node_chunks */
        with c as materialized (
          select t.chunk_id, t.content, t.topic_id, t.order_in_paragraph, l.tier,
                 regexp_replace(lower(t.content), '\\s+', ' ', 'g') as body
          from (select l.chunk_id,
                       case when bool_or(l.entity = any($5::text[])) then 0
                            when bool_or(l.entity = any($7::text[])) then 1 else 2 end as tier
                from corpus.entity_chunk_links_all l
                where l.entity = any($1::text[]) and l.subject_id = $6::uuid group by l.chunk_id) l
          join corpus.chunk_text t on t.chunk_id = l.chunk_id
        )
        select c.chunk_id, c.content, s.score, c.tier
        from c
        cross join lateral (
          select coalesce(sum(k.weight * ((strpos(c.body, k.term) > 0)::int
                 + (left(c.body, 1) = '[' and strpos(split_part(c.body, ']', 1), k.term) > 0)::int)), 0)::int as score
          from unnest($2::text[], $3::int[]) as k(term, weight)
        ) s
        order by (case c.tier when 0 then 6 when 1 then 3 else 1 end) + s.score desc, c.topic_id, c.order_in_paragraph
        limit $4
        """,
        pool, [t for t, _ in terms], [w for _, w in terms], max(limit, 1), focal, subject_id, near,
    )
    return [(r["chunk_id"], r["content"], int(r["score"] or 0),
             int(r["tier"]) if r.get("tier") is not None else 1) for r in rows]


_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+")


def excerpt(content: str, terms: Sequence[tuple[str, int]], limit: int = CHUNK_EXCERPT_CHARS) -> str:
    """Ұзын чанктан кілт сөзі бар сөйлемдер мен олардың көршілері (D88: 1–2 дәл үзінді, артық мәтінсіз).
    Тақырып жолы («[Оқулық: … ]») қысқартылып сақталады; кілт сөз түспесе — басынан."""
    text = " ".join((content or "").split())
    if len(text) <= limit:
        return text
    head, body = "", text
    if text.startswith("[") and "]" in text[:600]:
        end = text.index("]") + 1
        head, body = text[:end], text[end:].strip()
        if len(head) > CHUNK_HEAD_CHARS:
            head = head[: CHUNK_HEAD_CHARS - 2] + "…]"
    budget = max(200, limit - len(head) - 1)
    sentences = _SENTENCE_RE.split(body)
    # Сөйлемнің ұпайы — ішіндегі кілт сөз/дерек салмағының қосындысы: деректі көп сөйлем бірінші алынады (D105).
    scores = [sum(w for term, w in terms if term in s.lower()) for s in sentences]
    hits = [i for i, score in enumerate(scores) if score > 0]
    if not hits:
        return (head + " " + body[:budget]).strip()
    picked: set[int] = set()
    used = 0

    def take(group: Sequence[int]) -> bool:
        nonlocal used
        new = [j for j in group if 0 <= j < len(sentences) and j not in picked]
        need = sum(len(sentences[j]) + 1 for j in new)
        if used + need > budget:
            return False
        picked.update(new)
        used += need
        return True

    ranked = sorted(hits, key=lambda k: (-scores[k], k))   # алдымен ұпайы жоғары сөйлемдер
    # D109: кілт сөзі бар сөйлем келесі сөйлемімен бірге алынады: «Аңырақай шайқасы. Бұл шайқас 1730 жылы…» —
    # есімдікпен басталатын жалғасы (күн, орын, есім) кілт сөзсіз болғанымен үзілмеуі керек. Сыймаса — жалғыз өзі.
    for i in ranked:
        if not take((i, i + 1)):
            take((i,))
    for i in ranked:                                        # бюджет қалса — алдыңғы сөйлем де
        take((i - 1,))
    ordered = " ".join(sentences[j] for j in sorted(picked))
    return (head + " " + (ordered or body[:budget])).strip()


def compose_chunks(
    node_rows: Sequence[tuple],
    vector_rows: Sequence[tuple[str, str]],
    terms: Sequence[tuple[str, int]],
    *,
    limit: int = MAX_CHUNKS,
    max_chars: int | None = CHUNK_EXCERPT_CHARS,
    focal_names: Sequence[str] = (),
    focal_description: str = "",
) -> list[str]:
    """Жауап контексі (≤ limit), граф қашықтығы бойынша (compose_chunk_rows). `max_chars` берілсе, әр чанктан
    тек кілт сөзі бар бөлігі алынады."""
    return [text for _, text in compose_chunk_rows(
        node_rows, vector_rows, terms, limit=limit, max_chars=max_chars, focal_names=focal_names,
        focal_description=focal_description)]


# D105: граф қашықтығының салмағы. Фокустың өз ақпараты бірінші тұрады — жауап сол түйінді толық қамтиды
# (түйін «танысты» болу шарты: engine.COVERAGE_MIN). Кілт сөз ұпайы қосылады: қатты сәйкескен алыс чанк (мысалы,
# тег моделі фокусты қате таңдаса) әлі де алға шыға алады (D87).
TIER_WEIGHT = {0: 6, 1: 3, 2: 1}   # 0 — фокус, 1 — көрші (аталық/көпір), 2 — мәтінде аталған басқа ұғым
VECTOR_WEIGHT = 2                  # графқа байланбаған векторлық чанк (фокусты атаса — 0-деңгей)
INFO_WEIGHT = 6                    # фокус сипаттамасындағы ақпараттың чанкта бар үлесі × 6 (негізгі деректер)
NODE_CANDIDATES = 12               # SQL-ден алынатын түйін чанктары: ранг Python-да, бюджет кейін қиылады


def compose_chunk_rows(
    node_rows: Sequence[tuple],
    vector_rows: Sequence[tuple[str, str]],
    terms: Sequence[tuple[str, int]],
    *,
    limit: int = MAX_CHUNKS,
    max_chars: int | None = CHUNK_EXCERPT_CHARS,
    focal_names: Sequence[str] = (),
    focal_description: str = "",
    target_names: Sequence[Sequence[str]] = (),
) -> list[tuple[str, str]]:
    """(chunk_id, мәтін) тізімі: ранг = қашықтық салмағы + кілт сөз ұпайы + фокус ақпаратының үлесі × INFO_WEIGHT;
    тең болса — түйін чанктары, содан кейін векторлық реттілік. `node_rows` — (id, мәтін, ұпай[, қашықтық]);
    қашықтығы жоқ жол көрші саналады. Үзінді фокус сипаттамасының деректері бар сөйлемдерді де сақтайды.

    GAP-Core Phase A: `target_names` — ≥ 2 мақсаттың атаулары (primary, pair). Екеуін бірге атайтын чанкқа
    CO_MENTION_BONUS қосылады, ал әр мақсатты атайтын кемінде 1 чанк контекстке кіреді (бар болса)."""
    names = [n for n in focal_names if n and n.strip()]
    units = info_units((focal_description or "")[:DESCRIPTION_UNITS_CHARS])

    def info(content: str) -> int:
        return round(INFO_WEIGHT * len(units & info_units(content)) / len(units)) if units else 0

    ranked: list[tuple[int, int, str, str]] = []
    for order, row in enumerate(node_rows):
        tier = row[3] if len(row) > 3 and row[3] is not None else 1
        ranked.append((TIER_WEIGHT.get(tier, 1) + int(row[2] or 0) + info(row[1]), order, row[0], row[1]))
    for order, (chunk_id, content) in enumerate(vector_rows, start=len(node_rows)):
        weight = TIER_WEIGHT[0] if any(mentions(content or "", name) for name in names) else VECTOR_WEIGHT
        ranked.append((weight + keyword_score(content, terms) + info(content), order, chunk_id, content))
    targets = [tuple(n for n in names if n and n.strip()) for names in target_names]
    multi = sum(1 for names in targets if names) >= 2
    covers: dict[str, frozenset[int]] = {}
    if multi:
        for k, (score, order, chunk_id, content) in enumerate(ranked):
            covered = frozenset(t for t, names in enumerate(targets)
                                if any(mentions(content or "", name) for name in names))
            covers[chunk_id] = covers.get(chunk_id, frozenset()) | covered
            if len(covered) >= 2:
                ranked[k] = (score + CO_MENTION_BONUS, order, chunk_id, content)
    ranked.sort(key=lambda item: (-item[0], item[1]))
    excerpt_terms = [*terms, *((u, 1) for u in sorted(units) if all(u != t for t, _ in terms))]
    seen: set[str] = set()
    picked: list[tuple[str, str]] = []
    pool: list[tuple[str, str]] = []
    for _, _, chunk_id, content in ranked:
        if chunk_id in seen or not (content or "").strip():
            continue
        seen.add(chunk_id)
        (picked if len(picked) < limit else pool).append((chunk_id, content))
    if multi:
        picked = _cover_targets(picked, pool, covers, len(targets), limit)
    return [(chunk_id, excerpt(content, excerpt_terms, max_chars) if max_chars else content)
            for chunk_id, content in picked]


CO_MENTION_BONUS = 4   # Phase A: екі мақсатты бірге атайтын чанк (мысалы, «Абылай … Ресей» бір абзацта)


def _cover_targets(
    picked: list[tuple[str, str]], pool: list[tuple[str, str]], covers: dict[str, frozenset[int]], count: int,
    limit: int,
) -> list[tuple[str, str]]:
    """Әр мақсатқа кемінде 1 чанк: жоқ мақсатты атайтын ең жоғары рангтағы чанк, басқа мақсаттың жалғыз чанкы
    болмаған ең төменгі таңдалғанның орнына қойылады (не бос орын болса — қосылады). Рет рангпен сақталады."""
    rank = {chunk_id: i for i, (chunk_id, _) in enumerate([*picked, *pool])}
    out = list(picked)
    for target in range(count):
        if any(target in covers.get(c, frozenset()) for c, _ in out):
            continue
        extra = next((row for row in pool if target in covers.get(row[0], frozenset())), None)
        if extra is None:
            continue
        if len(out) < limit:
            out.append(extra)
        else:
            def sole(row: tuple[str, str]) -> bool:
                mine = covers.get(row[0], frozenset())
                others = frozenset().union(*(covers.get(c, frozenset()) for c, _ in out if c != row[0]))
                return bool(mine - others)
            victim = next((row for row in reversed(out) if not sole(row)), None)
            if victim is None:
                continue
            out.remove(victim)
            out.append(extra)
        pool = [row for row in pool if row[0] != extra[0]]
    return sorted(out, key=lambda row: rank[row[0]])


async def digest(conn: Any, student_id: str, now: datetime, limit: int = 8) -> str:
    """§6.1 жалпы дайджест (META_REFLECTION үшін): MASTERED / DECAYED / DEVELOPING / EXPOSED бұтақтары.

    Қатесі бар (GAP / MISC, F_streak ≥ 1) түйін бөлек «Қиындық туғызған» тобына түседі: ол оқушыға жаңа танысқан
    тақырып болып көрінбеуі керек (D87). Бос топ мүлде жазылмайды.
    """
    from .engine import DECAYED_EFF_MAX, DECAYED_SAVED_MIN, EXPOSED_MAX, MASTERED_MIN, effective_mastery

    rows = await conn.fetch(
        """/* tutor:digest */
        select n.canonical_name, k.initial_mastery, k.bloom_level, k.review_count, k.fail_streak, k.error_type,
               k.last_interaction
        from tutor.student_knowledge_tree k
        join tutor.tutor_nodes n on n.node_id = k.node_id
        where k.student_id = $1::uuid
        order by k.last_interaction desc
        limit 300
        """,
        student_id,
    )
    groups: dict[str, list[str]] = {"MASTERED": [], "DECAYED": [], "DEVELOPING": [], "STRUGGLING": [], "EXPOSED": []}
    for r in rows:
        st = state_from(r)
        m = effective_mastery(st, now)
        if st.mastery >= DECAYED_SAVED_MIN and m < DECAYED_EFF_MAX:
            key = "DECAYED"
        elif st.error_type in ("GAP", "MISC") and st.fail_streak > 0:
            key = "STRUGGLING"
        elif m >= MASTERED_MIN:
            key = "MASTERED"
        elif m <= EXPOSED_MAX:
            key = "EXPOSED"
        else:
            key = "DEVELOPING"
        if len(groups[key]) < limit:
            groups[key].append(r["canonical_name"])
    labels = {
        "MASTERED": "Меңгерілген",
        "DECAYED": "Ұмытыла бастаған",
        "DEVELOPING": "Бекіп келе жатқан",
        "STRUGGLING": "Қиындық туғызған",
        "EXPOSED": "Жаңа танысқан",
    }
    lines = [f"{labels[k]}: {', '.join(v)}" for k, v in groups.items() if v]
    # D105: қайталауға ұсынылатын тақырыпты бэкенд таңдайды (бұрын модель ұзын ережемен өзі іздейтін):
    # ұмытыла бастаған → қиындық туғызған → жаңа танысқан → бекіп келе жатқан.
    review = next((groups[k][0] for k in ("DECAYED", "STRUGGLING", "EXPOSED", "DEVELOPING") if groups[k]), None)
    if review is not None:
        lines.append(f"Қайталауға: {review}")
    return "\n".join(lines)
