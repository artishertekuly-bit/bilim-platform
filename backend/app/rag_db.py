"""Векторлық корпус базасының ортақ connection pool-ы (`RAG_DATABASE_URL`).

`rag.*` кестелері мен бүкіл корпус (`corpus.match_chunks` / `match_entities` 3-аргументті, `topic_centroids`,
`chunk_text`, `chunk_meta`, `*_all` көріністері, `corpus.textbooks`, `corpus.paragraphs`) өз Postgres 17 +
pgvector базасында тұрады (Contabo, Dokploy; PHASE4.md). Мұнда барлық пән бар (`textbooks` = Қазақстан тарихы,
`world_history` = Дүниежүзі тарихы), сондықтан оқулар `subject_id` бойынша сүзіледі.
Негізгі схемалар (`public`, `auth`, `games`, `examiner`, `tutor`) Supabase-те, әр сервистің өз пулында қалады:
олармен JOIN екі сұрауға бөлінеді де, Python-да біріктіріледі. Supabase-тегі `corpus.textbooks` тек FK үшін
(`tutor_nodes.book`, `game_questions.book`) қалады: тьютор түйіндері құрылатын пәннің кітаптары оған миграциямен қосылады.

* Бір процеске бір пул (`get_pool`): Examiner, Tutor мен CLI-лер ортақ қолданады.
  Өлшемі `RAG_DB_MAX_CONNECTIONS` (әдепкіде 10), Supabase-тің шектеуіне тәуелсіз.
* `RAG_DATABASE_URL` берілмесе, `get_pool` None қайтарады: сервис вектор сұрауларын бұрынғыдай өз
  Supabase пулына жібереді (артық қосылым ашылмайды).
* SSL әдепкіде өшірулі (жеке желі не SSH туннель). URL-де `sslmode` (не `ssl`) берілсе, соны ұстанады.
  Supabase-тің SSL баптаулары бұл пулға қолданылмайды.
* Вектор операторлары `extensions` схемасында, ол базаның `search_path`-інде бар: сұраулар
  `extensions.halfvec` / `operator(extensions.<=>)` деп толық жазылады.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any
from urllib.parse import parse_qs, urlsplit

import asyncpg

DATABASE_URL_ENV = "RAG_DATABASE_URL"
MAX_CONNECTIONS_ENV = "RAG_DB_MAX_CONNECTIONS"
STATEMENT_CACHE_ENV = "RAG_DB_STATEMENT_CACHE"
STATEMENT_TIMEOUT_ENV = "RAG_DB_STATEMENT_TIMEOUT_MS"
DEFAULT_MAX_CONNECTIONS = 10
DEFAULT_STATEMENT_CACHE = 100      # тікелей Postgres: prepared statement кэші қауіпсіз
DEFAULT_STATEMENT_TIMEOUT_MS = 30_000
MAX_INACTIVE_CONNECTION_S = 60.0
CONNECT_TIMEOUT_S = 10.0
HEALTH_TIMEOUT_S = 5.0
APPLICATION_NAME = "bilim-backend"

HEALTH_SQL = """/* rag_db:health */
select e.extversion as vector, n.nspname as vector_schema,
       (select count(*) from rag.lightrag_doc_chunks)::bigint as chunks
from (select 1) one
left join pg_extension e on e.extname = 'vector'
left join pg_namespace n on n.oid = e.extnamespace
"""

# subject_id берілмеген оқулардың әдепкі пәні: Қазақстан тарихы (бұрынғы жалғыз 'textbooks' workspace).
DEFAULT_SUBJECT_SLUG = "history"

logger = logging.getLogger("bilim.rag_db")

_pool: asyncpg.Pool | None = None
_lock: asyncio.Lock | None = None
_subject_ids: dict[str, str] = {}


async def subject_id_for(db: Any, slug: str = DEFAULT_SUBJECT_SLUG) -> str | None:
    """Пәннің id-і slug бойынша (процесс бойы кэште: id-лер өзгермейді). `db` — пул не қосылым."""
    cached = _subject_ids.get(slug)
    if cached is not None:
        return cached
    value = await db.fetchval("/* rag_db:subject_id */ select id::text from corpus.subjects where slug = $1", slug)
    if value is not None:
        _subject_ids[slug] = str(value)
    return value


def configured_dsn() -> str:
    return os.getenv(DATABASE_URL_ENV, "").strip()


def is_configured() -> bool:
    return bool(configured_dsn())


def _int_env(name: str, default: int, minimum: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        logger.warning("%s is not an integer, using %d", name, default)
        return default


def max_connections() -> int:
    return _int_env(MAX_CONNECTIONS_ENV, DEFAULT_MAX_CONNECTIONS, 1)


def statement_cache_size() -> int:
    return _int_env(STATEMENT_CACHE_ENV, DEFAULT_STATEMENT_CACHE, 0)


def statement_timeout_ms() -> int:
    return _int_env(STATEMENT_TIMEOUT_ENV, DEFAULT_STATEMENT_TIMEOUT_MS, 0)


def ssl_setting(dsn: str) -> bool | None:
    """False — TLS-сіз (әдепкі). None — asyncpg URL-дегі `sslmode`-ты өзі оқиды (URL нақты талап еткенде)."""
    try:
        query = parse_qs(urlsplit(dsn).query)
    except ValueError:
        query = {}
    return None if ("sslmode" in query or "ssl" in query) else False


def describe(dsn: str) -> str:
    """Логқа арналған мекенжай: host:port/db, логин мен құпиясөзсіз."""
    try:
        parts = urlsplit(dsn)
        return f"{parts.hostname or '?'}:{parts.port or 5432}{parts.path or ''}"
    except ValueError:
        return "<unparseable RAG_DATABASE_URL>"


async def create_pool(dsn: str | None = None, *, min_size: int = 1, max_size: int | None = None) -> asyncpg.Pool:
    dsn = dsn or configured_dsn()
    if not dsn:
        raise RuntimeError(f"{DATABASE_URL_ENV} берілмеген (векторлық корпус базасы)")
    size = max_size or max_connections()
    settings = {"application_name": APPLICATION_NAME}
    timeout = statement_timeout_ms()
    if timeout:
        settings["statement_timeout"] = str(timeout)
    return await asyncpg.create_pool(
        dsn, min_size=min(min_size, size), max_size=size, ssl=ssl_setting(dsn), timeout=CONNECT_TIMEOUT_S,
        statement_cache_size=statement_cache_size(), max_inactive_connection_lifetime=MAX_INACTIVE_CONNECTION_S,
        server_settings=settings,
    )


async def get_pool() -> asyncpg.Pool | None:
    """Процестің ортақ пулы; `RAG_DATABASE_URL` жоқ болса — None (шақырушы өз Supabase пулын қолданады).
    Ашылмаса, қате шақырушыға өтеді, ал келесі шақыру қайта тырысады."""
    global _pool, _lock
    if not is_configured():
        return None
    if _pool is not None:
        return _pool
    if _lock is None:
        _lock = asyncio.Lock()
    async with _lock:
        if _pool is None:
            dsn = configured_dsn()
            _pool = await create_pool(dsn)
            logger.info("rag_db pool opened: %s (max %d, ssl=%s)", describe(dsn), max_connections(),
                        "url" if ssl_setting(dsn) is None else "off")
    return _pool


async def close_pool() -> None:
    global _pool, _lock
    pool, _pool, _lock = _pool, None, None
    if pool is not None:
        await pool.close()


async def health() -> dict[str, Any]:
    """`/health` көрсеткіші: `vector` кеңейтімі бар ма және чанк саны. Қате HTTP жауабын бұзбайды."""
    if not is_configured():
        return {"configured": False, "mode": "fallback to service databases"}
    try:
        pool = await asyncio.wait_for(get_pool(), HEALTH_TIMEOUT_S)
        assert pool is not None
        row = await asyncio.wait_for(pool.fetchrow(HEALTH_SQL), HEALTH_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 — health тексеру ешқашан құламайды
        return {"configured": True, "ok": False, "error": type(exc).__name__}
    return {
        "configured": True,
        "ok": True,
        "vector": row["vector"] is not None,
        "vector_version": row["vector"],
        "vector_schema": row["vector_schema"],
        "chunks": int(row["chunks"]),
    }


async def log_startup() -> None:
    """Іске қосылғанда фонда: rag_db күйі логқа жазылады (қате іске қосылуды бөгемейді)."""
    if not is_configured():
        logger.info("rag_db: %s is not set, vector reads use the service databases", DATABASE_URL_ENV)
        return
    state = await health()
    target = describe(configured_dsn())
    if state.get("ok"):
        logger.info("rag_db connected: %s, vector=%s (%s), chunks=%s", target, state["vector_version"],
                    state["vector_schema"], state["chunks"])
    else:
        logger.error("rag_db unavailable: %s (%s)", target, state.get("error"))
