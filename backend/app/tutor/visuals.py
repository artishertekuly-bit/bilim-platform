"""Tutor-дың мәтіндік сурет үміткерлері (D105): 0 vision token.

Модельге сурет (image_url / base64) ешқашан бармайды. Чанктар табылған соң RAG базасына бір сұрау:
`corpus.visual_assets` тек осы пәннен, алдымен `chunk_id = any(чанктар)`, табылмаса `entities && сұрау сөздері`;
осы диалогта көрсетілгендер шығарылады; ≤ 2 үміткер промптқа бір жолдан кіреді. Жауаптағы `[[VISUAL:<id>]]`
белгісі ағыннан алынып тасталады, id осы қадамның тізімімен тексеріледі (ойдан шыққаны үнсіз өшеді), ≤ 1 сурет.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from ..visual_assets import SUBJECT_BY_SLUG, asset_url, normalize

MAX_CANDIDATES = 2
REQUEST_POOL = 4         # оқушы сурет сұрағанда: 4 үміткер оқылып, нақты дерек беретіндері ғана қалады
MAX_SHOWN = 40
MAX_QUERY_TERMS = 24
MAX_TITLE_CHARS = 60
MAX_CONTEXT_CHARS = 50   # байланған чанктың тақырыбы: кім/қай кезең екенін ажыратуға (~10 токен)
MAX_LINE_ENTITIES = 4
CLARIFYING_TYPES = ("map", "diagram", "portrait", "artifact", "table")
INFORMATIVE_TYPES = frozenset({*CLARIFYING_TYPES, "chart"})
# Ырғақ (70/30, мәнерлердегідей): сурет шыққан соң келесі 2 жауапта үміткер берілмейді → әр 3 жауаптың ≤ 1-і.
VISUAL_GAP = 2

# Оқушы суретті өзі сұрады ма (kk/ru/en). «суреттеп бер» (сипатта) — сұрау емес.
_VISUAL_REQUEST_RE = re.compile(
    r"сурет(?!те[пуйгн])|карт[аыуе]|фото|портрет|схема|сызба|кесте|диаграмма|иллюстрац|картин|изображ"
    r"|\b(?:pictures?|images?|photos?|maps?|diagrams?|illustrations?|portraits?)\b",
    re.IGNORECASE,
)
REQUEST_NOTE = ("Оқушы сурет сұрады: төмендегі [VISUAL_CANDIDATE] тізімінен сұраққа нақты дерек беретінін "
                "[[VISUAL:<id>]] белгісімен қос.")
NO_VISUAL_NOTE = ("Оқушы сурет сұрады, бірақ дерекқорда бұл сұраққа нақты мәлімет беретін сурет жоқ: мұны қысқа "
                  "әрі ашық айт, суретті ойдан сипаттама.")

VISUAL_SUBJECTS = "/* tutor:visual_subjects */ select id::text as id, slug from corpus.subjects"

VISUAL_CANDIDATES = """/* tutor:visual_candidates */
with hits as (
  select v.*, array_position($2::text[], v.chunk_id) as rank, 0 as overlap
  from corpus.visual_assets v
  where v.subject = $1 and v.chunk_id = any($2::text[]) and not (v.id = any($4::text[]))
),
fallback as (
  select v.*, null::int as rank,
         cardinality(array(select unnest(v.entities) intersect select unnest($3::text[]))) as overlap
  from corpus.visual_assets v
  where not exists (select 1 from hits) and v.subject = $1 and v.entities && $3::text[]
    and not (v.id = any($4::text[]))
)
select x.id, x.asset_type, x.title, x.entities, coalesce(t.title, x.book) as book, x.page, x.webp_rel_path,
       x.width, x.height, x.chunk_id, x.pedagogical_value, coalesce(m.paragraph_title, x.chapter) as context
from (select * from hits union all select * from fallback) x
left join corpus.textbooks t on t.book = x.book
left join corpus.chunk_meta m on m.chunk_id = x.chunk_id
order by (x.pedagogical_value = 'essential') desc, x.rank nulls last, x.overlap desc,
         (x.asset_type = any($6::text[])) desc, x.id
limit $5
"""

_TAG_PREFIX = "[[VISUAL:"
_TAG_RE = re.compile(r"\[\[VISUAL:([A-Za-z0-9_.\-]{1,100})\]\]", re.IGNORECASE)
_TAG_TAIL_RE = re.compile(r"[A-Za-z0-9_.\-]{0,100}\]?")
_UNSAFE = re.compile(r'["\[\]\r\n]+')
_PARA_MARK = re.compile(r"§\s*\d+(?:\s*[-–—]\s*\d+)?\.?\s*")   # context-те § нөмірі болмайды (10-ереже)


def _sentence_case(text: str) -> str:
    words = [w if re.fullmatch(r"[IVXLCDM]+[–-]?[IVXLCDM]*", w) else w.lower() for w in text.split()]
    out = " ".join(words)
    return out[:1].upper() + out[1:]


def _clean(text: Any, limit: int) -> str:
    return " ".join(_UNSAFE.sub(" ", str(text or "")).split())[:limit]


@dataclass(frozen=True)
class VisualCandidate:
    id: str
    asset_type: str
    title: str
    entities: tuple[str, ...]
    book: str | None
    page: int | None
    webp_rel_path: str
    width: int | None = None
    height: int | None = None
    chunk_id: str | None = None
    pedagogical_value: str = "essential"
    context: str | None = None

    @classmethod
    def from_row(cls, row: Any) -> VisualCandidate:
        return cls(
            id=str(row["id"]), asset_type=str(row["asset_type"]), title=str(row["title"]),
            entities=tuple(row["entities"] or ()), book=row["book"], page=row["page"],
            webp_rel_path=str(row["webp_rel_path"]), width=row["width"], height=row["height"],
            chunk_id=row.get("chunk_id"), pedagogical_value=str(row.get("pedagogical_value") or "essential"),
            context=row.get("context"),
        )

    def prompt_line(self) -> str:
        entities = ", ".join(_clean(e, 40) for e in self.entities[:MAX_LINE_ENTITIES])
        context = _clean(_PARA_MARK.sub("", self.context or ""), MAX_CONTEXT_CHARS)
        if context.isupper():
            context = _sentence_case(context)   # «БІРТҰТАС ХАЛЫҚ ЖАСАҒЫ…» → қалыпты жазу (XVIII қалады)
        return (f'[VISUAL_CANDIDATE id={self.id} type={self.asset_type} '
                f'title="{_clean(self.title, MAX_TITLE_CHARS)}" entities="{entities}"'
                + (f' context="{context}"' if context else "") + "]")

    def meta(self) -> dict[str, Any]:
        """Хабарламаның meta-сына (URL оқу кезінде құрылады: base URL ауысса да ескірмейді)."""
        return {"id": self.id, "rel": self.webp_rel_path, "title": self.title, "asset_type": self.asset_type,
                "book": self.book, "page": self.page, "width": self.width, "height": self.height}


def payload(meta: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(meta, dict) or not meta.get("id") or not meta.get("rel"):
        return None
    return {"id": meta["id"], "url": asset_url(str(meta["rel"])), "title": meta.get("title") or "",
            "asset_type": meta.get("asset_type") or "", "book": meta.get("book"), "page": meta.get("page"),
            "width": meta.get("width"), "height": meta.get("height")}


def visuals_from_meta(value: Any) -> list[dict[str, Any]]:
    """meta.visuals (jsonb: asyncpg-ден жол болып келуі мүмкін) → клиенттің `visuals` тізімі."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return [p for p in (payload(m) for m in (value or []) if isinstance(value, list)) if p is not None]


def query_terms(keywords: Iterable[str], text: str) -> list[str]:
    """Тег кілт сөздері (тіркес күйінде) + сұраудың ≥ 4 әріпті сөздері; entities-пен бірдей қалыпта."""
    out: list[str] = []
    for term in [*(normalize(k) for k in keywords), *normalize(text).split()]:
        if len(term) >= 4 and term not in out:
            out.append(term)
    return out[:MAX_QUERY_TERMS]


def wants_visual(*texts: str) -> bool:
    return any(_VISUAL_REQUEST_RE.search(t or "") for t in texts)


def since_visual(state: dict[str, Any]) -> int | None:
    """Соңғы суреттен бері өткен жауап саны; сурет әлі болмаса — None."""
    value = state.get("since_visual")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def pace_allows(since: int | None) -> bool:
    return since is None or since >= VISUAL_GAP


def next_since(since: int | None, shown: bool) -> int | None:
    if shown:
        return 0
    return None if since is None else min(since + 1, 99)


def informative(candidate: VisualCandidate, prompt_chunk_ids: Iterable[str], terms: Sequence[str]) -> bool:
    """Оқушы сурет сұрағандағы алғашқы тексеріс ($0): сурет сұраққа нақты дерек бере ме.
    Түрі мазмұнды (карта, сызба, кесте, диаграмма, портрет, жәдігер) және не оқушы атаған нәрсенің суреті
    (entity/title сұрауда бар), не промптағы чанкқа байланған `essential` сурет. Сахна мен фото — безендіру."""
    if candidate.asset_type not in INFORMATIVE_TYPES:
        return False
    words = set(terms)
    named = normalize(candidate.title) in words or any(e in words for e in candidate.entities)
    linked = candidate.chunk_id is not None and candidate.chunk_id in set(prompt_chunk_ids)
    return named or (linked and candidate.pedagogical_value == "essential")


def shown_ids(state: dict[str, Any]) -> list[str]:
    return [str(i) for i in (state.get("shown_visuals") or []) if isinstance(i, str)][-MAX_SHOWN:]


def remember(shown: Sequence[str], visual_id: str) -> list[str]:
    return [*(i for i in shown if i != visual_id), visual_id][-MAX_SHOWN:]


def pick(tag_ids: Sequence[str], candidates: Sequence[VisualCandidate]) -> VisualCandidate | None:
    """Жауаптағы алғашқы жарамды белгі ғана (≤ 1 сурет); тізімде жоқ id — ойдан шыққан, еленбейді."""
    allowed = {c.id: c for c in candidates}
    return next((allowed[i] for i in tag_ids if i in allowed), None)


class VisualTagFilter:
    """Ағыннан `[[VISUAL:…]]` белгілерін алады: клиентке белгісіз мәтін барады, id-лер `ids`-те жиналады.
    Белгінің басы болуы мүмкін бөлік келесі бөлік келгенше ұсталады."""

    def __init__(self) -> None:
        self.ids: list[str] = []
        self._buf = ""
        self._out: list[str] = []
        self._strip = ""      # белгіден кейін алынатын бос таңбалар (келесі бөлікте келуі мүмкін)

    @property
    def text(self) -> str:
        return "".join(self._out)

    def _emit(self, text: str) -> str:
        if text:
            self._out.append(text)
        return text

    def _ends_with_space(self) -> bool:
        tail = self._out[-1] if self._out else ""
        return not tail or tail[-1].isspace()

    def _ends_with_newline(self) -> bool:
        tail = self._out[-1] if self._out else ""
        return not tail or tail[-1] == "\n"

    @staticmethod
    def _maybe_tag(s: str) -> bool:
        upper = s.upper()
        if len(s) <= len(_TAG_PREFIX):
            return _TAG_PREFIX.startswith(upper)
        return upper.startswith(_TAG_PREFIX) and _TAG_TAIL_RE.fullmatch(s[len(_TAG_PREFIX):]) is not None

    def feed(self, piece: str) -> str:
        self._buf += piece
        emitted: list[str] = []
        while self._buf:
            if self._strip:
                self._buf = self._buf.lstrip(self._strip)
                if not self._buf:
                    break
                self._strip = ""
            i = self._buf.find("[")
            if i < 0:
                emitted.append(self._emit(self._buf))
                self._buf = ""
                break
            emitted.append(self._emit(self._buf[:i]))
            rest = self._buf[i:]
            match = _TAG_RE.match(rest)
            if match:
                self.ids.append(match.group(1))
                self._buf = rest[match.end():]
                # Белгі өз жолында тұрса — жолымен бірге алынады (артық бос жол қалмайды); сөз арасында — бір бос орын.
                self._strip = " \t\r\n" if self._ends_with_newline() else (" \t" if self._ends_with_space() else "")
                continue
            if self._maybe_tag(rest):
                self._buf = rest
                break
            emitted.append(self._emit(rest[0]))
            self._buf = rest[1:]
        return "".join(emitted)

    def finish(self) -> str:
        """Ағын бітті: аяқталмаған белгі тасталады, басқа қалдық шығады."""
        rest, self._buf = self._buf, ""
        return "" if self._maybe_tag(rest) else self._emit(rest)


class VisualFinder:
    """RAG пулында (Contabo) бір сұрау; пән кілті (`kz_history` / `world_history`) corpus slug-ынан, кэште."""

    def __init__(self, rag: Any, *, limit: int = MAX_CANDIDATES) -> None:
        self._rag = rag
        self._limit = max(0, min(limit, MAX_CANDIDATES))
        self._keys: dict[str, str] | None = None

    async def subject_key(self, subject_id: str | None) -> str | None:
        if not subject_id:
            return None
        if self._keys is None:
            rows = await self._rag.fetch(VISUAL_SUBJECTS)
            self._keys = {str(r["id"]): SUBJECT_BY_SLUG[r["slug"]] for r in rows if r["slug"] in SUBJECT_BY_SLUG}
        return self._keys.get(str(subject_id))

    async def find(
        self, subject_id: str | None, chunk_ids: Sequence[str], terms: Sequence[str], shown: Sequence[str],
        *, pool: int | None = None,
    ) -> list[VisualCandidate]:
        """`pool` — сүзгіге дейін оқылатын үміткер (≤ REQUEST_POOL); әдепкіде ≤ 2, шақырушы соңында 2-ге қысқартады."""
        limit = self._limit if pool is None else max(self._limit, min(pool, REQUEST_POOL))
        if not limit or not (chunk_ids or terms):
            return []
        key = await self.subject_key(subject_id)
        if key is None:
            return []
        rows = await self._rag.fetch(
            VISUAL_CANDIDATES, key, list(chunk_ids), list(terms)[:MAX_QUERY_TERMS], list(shown), limit,
            list(CLARIFYING_TYPES),
        )
        return [VisualCandidate.from_row(r) for r in rows][:limit]
