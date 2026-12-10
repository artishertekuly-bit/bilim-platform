"""Оқулық суреттері (`corpus.visual_assets`, тек Contabo `RAG_DATABASE_URL`): $0 импорт, чанкқа байлау, беру.

Tutor суретті LLM-ге ешқашан жібермейді (0 vision token): модель тек 1 жолдық мәтін белгісін көреді
(`app/tutor/visuals.py`), ал `.webp` клиентке статикалық URL арқылы барады.

* Пәндер қатаң бөлек: `kz_history` (corpus slug `history`), `world_history`, `geography`, `informatics`.
* Байлау OpenAI-сыз: 1) `anchor_exact` — қалыпқа келтірілген `md_anchor` чанк мәтінінің ішінде (сол кітап,
  алдымен сол §); 2) `entity_overlap` — title + entities + md_anchor сөздерінің чанкпен қиылысуы
  (алдымен сол §, содан кейін сол кітап).
* Беру: `VISUAL_ASSETS_DIR` (ішінде `<subject>/<book>/<id>.webp`) → `VISUAL_ASSETS_BASE_URL`
  (әдепкіде `/static/visuals`; толық https URL берілсе, FastAPI mount жасалмайды — Nginx береді).
"""

from __future__ import annotations

import ast
import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence
from urllib.parse import quote

# Сурет пәнінің кілті → corpus slug. GAP-Core Phase C: география мен информатика (сурет қалтасы `<кілт>/<кітап>/`).
SUBJECT_SLUGS = {"kz_history": "history", "world_history": "world_history", "geography": "geography",
                 "informatics": "informatics"}
SUBJECT_BY_SLUG = {slug: key for key, slug in SUBJECT_SLUGS.items()}
ASSET_TYPES = frozenset({"map", "table", "diagram", "chart", "portrait", "artifact", "scene", "photo"})
PEDAGOGICAL_VALUES = frozenset({"essential", "supporting"})

DIR_ENV = "VISUAL_ASSETS_DIR"
BASE_URL_ENV = "VISUAL_ASSETS_BASE_URL"
DEFAULT_BASE_URL = "/static/visuals"
CACHE_CONTROL = "public, max-age=604800"

MAX_ENTITIES = 12
ANCHOR_MIN_CHARS = 12      # қысқа anchor көп чанкта кездеседі: дәл сәйкестікке жарамайды
PARA_MIN_SCORE = 3
BOOK_MIN_SCORE = 5
PHRASE_WEIGHT = 3
_STOPWORDS = frozenset({
    "және", "бірақ", "болды", "болған", "туралы", "арқылы", "кейін", "бойынша", "атты", "деген", "оның",
    "олар", "бізге", "мұнда", "сондай", "ретінде", "үшін", "арасында", "кезде", "кезінде",
})


# ------------------------------------------------------------------ беру (static)

def base_url() -> str:
    return (os.getenv(BASE_URL_ENV, "").strip() or DEFAULT_BASE_URL).rstrip("/")


def assets_configured() -> bool:
    """Суреттер шынымен беріле ме: толық https base URL (Nginx/CDN) не бар `VISUAL_ASSETS_DIR`.
    Берілмесе, Tutor сурет ұсынбайды (клиентте 404 карточка болмауы үшін)."""
    if re.match(r"https?://", base_url()):
        return True
    directory = os.getenv(DIR_ENV, "").strip()
    return bool(directory) and Path(directory).is_dir()


def asset_url(rel_path: str) -> str:
    return f"{base_url()}/{quote(rel_path.lstrip('/'))}"


def mount_static(app: Any) -> bool:
    """`VISUAL_ASSETS_DIR` бар және base URL жол болса (`/…`), `.webp` апталық кэшпен беріледі."""
    directory = os.getenv(DIR_ENV, "").strip()
    base = base_url()
    if not directory or not base.startswith("/") or not Path(directory).is_dir():
        return False
    import mimetypes

    from starlette.staticfiles import StaticFiles

    mimetypes.add_type("image/webp", ".webp")  # Windows тізілімі .webp-ті text/plain деп беруі мүмкін

    class _CachedStatic(StaticFiles):
        async def get_response(self, path: str, scope: Any) -> Any:
            response = await super().get_response(path, scope)
            if response.status_code in (200, 304):
                response.headers["Cache-Control"] = CACHE_CONTROL
            return response

    # follow_symlink: `<subject>/` әдетте junction/symlink (books/*_images); `..` бәрібір abspath бойынша тексеріледі.
    app.mount(base, _CachedStatic(directory=directory, follow_symlink=True), name="visual_assets")
    return True


# ------------------------------------------------------------------ қалыпқа келтіру

_HYPHEN_BREAK = re.compile(r"(\w)[-­]\s*\n\s*(\w)")
_NON_WORD = re.compile(r"[\W_]+")
_PARA_RE = re.compile(r"§\s*(\d+)(?:\s*[-–—]\s*(\d+))?")


def normalize(text: str | None) -> str:
    """Кіші әріп, NFC, тасымал мен тыныс белгісіз, бір бос орынмен."""
    value = unicodedata.normalize("NFC", text or "")
    value = _HYPHEN_BREAK.sub(r"\1\2", value).replace("­", "")
    return " ".join(_NON_WORD.sub(" ", value.lower()).split())


def paragraph_no(raw: str | None) -> str | None:
    """'§53. Тақырып' → '53', '§12-13' → '12–13' (corpus.chunk_meta.paragraph_no пішімі)."""
    match = _PARA_RE.search(raw or "")
    if not match:
        return None
    return f"{match[1]}–{match[2]}" if match[2] else match[1]


def book_stem(book: str | None) -> str:
    return re.sub(r"\.(pdf|md|txt)$", "", Path(str(book or "")).name, flags=re.IGNORECASE)


_DIGITS = re.compile(r"\d+")


def _within_one_edit(a: str, b: str) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = next((k for k in range(len(a)) if a[k] != b[k]), len(a))
    return a[i + (len(a) == len(b)):] == b[i + 1:]


def resolve_book(stem: str, books: Iterable[str]) -> str | None:
    """Манифест кітабының corpus-тағы аты: дәл сол stem; болмаса — сандары бірдей, әріптері ≤ 1 түзетумен
    ерекшеленетін ЖАЛҒЫЗ кітап (corpus-тағы 'kazakn5.md' қатесі). Екіұшты болса — None."""
    by_stem = {book_stem(b): b for b in books}
    if stem in by_stem:
        return by_stem[stem]
    numbers, letters = _DIGITS.findall(stem), _DIGITS.sub("", stem).lower()
    matches = [b for s, b in by_stem.items()
               if _DIGITS.findall(s) == numbers and _within_one_edit(_DIGITS.sub("", s).lower(), letters)]
    return matches[0] if len(matches) == 1 else None


def _as_list(value: Any) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        try:
            value = ast.literal_eval(text) if text.startswith("[") else ([text] if text else [])
        except (ValueError, SyntaxError):
            value = []
    out: list[str] = []
    for item in value if isinstance(value, (list, tuple)) else []:
        term = normalize(str(item))
        if term and term not in out:
            out.append(term)
    return out[:MAX_ENTITIES]


def _int(value: Any) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _para_range(value: str) -> tuple[int, int]:
    first, _, last = value.partition("–")
    return int(first), int(last or first)


def para_match(visual: str | None, chunk: str | None) -> bool:
    if not visual or not chunk:
        return False
    if visual == chunk:
        return True
    try:
        (va, vb), (ca, cb) = _para_range(visual), _para_range(chunk)
    except ValueError:
        return False
    return ca <= va <= cb or va <= ca <= vb


# ------------------------------------------------------------------ манифест

@dataclass
class Asset:
    id: str
    subject: str
    book: str
    page: int | None
    chapter: str | None
    paragraph: str | None
    asset_type: str
    pedagogical_value: str
    title: str
    md_anchor: str | None
    entities: list[str]
    webp_rel_path: str
    width: int | None
    height: int | None
    chunk_id: str | None = None
    match_method: str | None = None

    def row(self) -> tuple[Any, ...]:
        return (self.id, self.subject, self.book, self.page, self.chapter, self.paragraph, self.asset_type,
                self.pedagogical_value, self.title, self.md_anchor, self.entities, self.chunk_id, self.match_method,
                self.webp_rel_path, self.width, self.height)


def load_manifest(path: str | Path) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("images") or data.get("assets") or data.get("items") or []
    return [r for r in data if isinstance(r, dict)]


def resolve_webp(record: dict[str, Any], assets_root: Path) -> Path | None:
    """Манифесттегі `webp_path` ('hybrid_images/<book>/<id>.webp') дискіде `<root>/<book>/<id>.webp` болуы мүмкін."""
    raw = str(record.get("webp_path") or "").replace("\\", "/").strip("/")
    parts = [p for p in raw.split("/") if p]
    stem = book_stem(record.get("book"))
    options = [raw] if raw else []
    if len(parts) > 1:
        options.append("/".join(parts[1:]))
    if parts:
        options.append(f"{stem}/{parts[-1]}")
    if record.get("id"):
        options.append(f"{stem}/{record['id']}.webp")
    for rel in dict.fromkeys(options):
        if ".." in Path(rel).parts or not rel.lower().endswith(".webp"):
            continue
        path = assets_root / rel
        if path.is_file():
            return path
    return None


def build_asset(record: dict[str, Any], subject: str, assets_root: Path) -> tuple[Asset | None, str]:
    """(Asset, 'ok') не (None, себебі): subject_mismatch | invalid | missing_webp."""
    if str(record.get("subject") or "") != subject:
        return None, "subject_mismatch"
    asset_type = str(record.get("type") or "").strip().lower()
    title = " ".join(str(record.get("title") or "").split())[:200]
    anchor = " ".join(str(record.get("md_anchor") or "").split()) or None
    if not record.get("id") or asset_type not in ASSET_TYPES or not (title or anchor):
        return None, "invalid"
    path = resolve_webp(record, assets_root)
    if path is None:
        return None, "missing_webp"
    value = str(record.get("pedagogical_value") or "").strip().lower()
    raw_para = str(record.get("paragraph") or "").strip()
    return Asset(
        id=str(record["id"]), subject=subject, book=book_stem(record.get("book")), page=_int(record.get("page")),
        chapter=" ".join(str(record.get("chapter") or "").split()) or None,
        paragraph=paragraph_no(raw_para) or (raw_para or None), asset_type=asset_type,
        pedagogical_value=value if value in PEDAGOGICAL_VALUES else "essential",
        title=title or (anchor or "")[:80], md_anchor=anchor, entities=_as_list(record.get("entities")),
        webp_rel_path=f"{subject}/{path.relative_to(assets_root).as_posix()}",
        width=_int(record.get("width")), height=_int(record.get("height")),
    ), "ok"


# ------------------------------------------------------------------ чанкқа байлау ($0)

def _stem(word: str) -> str:
    return word[:5] if len(word) >= 5 else word[:4]


def _stems(words: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for word in words:
        if len(word) >= 4:
            out.add(word[:4])
            if len(word) >= 5:
                out.add(word[:5])
    return out


@dataclass
class Chunk:
    chunk_id: str
    book: str
    paragraph: str | None
    order: int
    text: str
    stems: set[str] = field(default_factory=set)
    chapter: str | None = None


def make_chunk(
    chunk_id: str, book: str, paragraph: str | None, order: int, content: str, chapter: str | None = None
) -> Chunk:
    text = normalize(content)
    return Chunk(chunk_id, book, paragraph, order, text, _stems(text.split()), chapter)


def overlap_terms(asset: Asset) -> tuple[list[str], set[str]]:
    phrases = [p for p in dict.fromkeys([normalize(asset.title), *asset.entities]) if len(p) >= 4]
    words = " ".join([normalize(asset.title), *asset.entities, normalize(asset.md_anchor)]).split()
    stems = {_stem(w) for w in words if len(w) >= 4 and w not in _STOPWORDS}
    return phrases, stems


def overlap_score(chunk: Chunk, phrases: Sequence[str], stems: set[str]) -> int:
    return PHRASE_WEIGHT * sum(p in chunk.text for p in phrases) + len(stems & chunk.stems)


def link(asset: Asset, book_chunks: Sequence[Chunk]) -> tuple[str | None, str | None]:
    """Тек сол (subject, book) чанктары беріледі (реті бойынша). Қайтарады: (chunk_id, match_method)."""
    if not book_chunks:
        return None, None
    same_para = [c for c in book_chunks if para_match(asset.paragraph, c.paragraph)]
    anchor = normalize(asset.md_anchor)
    if len(anchor) >= ANCHOR_MIN_CHARS:
        for scope in (same_para, book_chunks):
            hit = next((c for c in scope if anchor in c.text), None)
            if hit is not None:
                return hit.chunk_id, "anchor_exact"
    phrases, stems = overlap_terms(asset)
    for scope, minimum in ((same_para, PARA_MIN_SCORE), (book_chunks, BOOK_MIN_SCORE)):
        best: tuple[int, Chunk] | None = None
        for chunk in scope:
            score = overlap_score(chunk, phrases, stems)
            if score >= minimum and (best is None or score > best[0]):
                best = (score, chunk)
        if best is not None:
            return best[1].chunk_id, "entity_overlap"
    return None, None
