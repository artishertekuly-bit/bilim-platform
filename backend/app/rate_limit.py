"""Per-user and per-IP request limits for endpoints that call a paid model (security audit C3, H4, H5).

Sliding windows held in this process. The backend runs as one uvicorn process, so one limiter sees every
request; a restart clears the windows, and the daily LLM budget (`llm_gateway.budget`) is the backstop for
that. Thread-safe: the legacy `/api/ai/*` endpoints are sync and run in the threadpool.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from fastapi import HTTPException, Request, status

MINUTE = 60.0
DAY = 86_400.0
MAX_TRACKED_KEYS = 50_000  # memory bound: the oldest keys are dropped first


@dataclass(frozen=True)
class Rule:
    limit: int
    window_s: float


@dataclass(frozen=True)
class Policy:
    """Limits for one endpoint. IP limits are looser: a whole school shares one address."""

    per_user: tuple[Rule, ...]
    per_ip: tuple[Rule, ...] = ()


class RateLimited(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__(f"rate limited, retry after {retry_after}s")
        self.retry_after = retry_after


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str, float], deque[float]] = {}

    def check(self, bucket: str, key: str, rules: Sequence[Rule]) -> None:
        """Counts one hit for `key` under every rule, or raises `RateLimited` and counts nothing."""
        if not key or not rules:
            return
        now = self._clock()
        with self._lock:
            windows = []
            wait = 0.0
            for rule in rules:
                hits = self._hits.get((bucket, key, rule.window_s))
                if hits is None:
                    hits = deque()
                while hits and hits[0] <= now - rule.window_s:
                    hits.popleft()
                if len(hits) >= rule.limit:
                    wait = max(wait, hits[0] + rule.window_s - now)
                windows.append((rule, hits))
            if wait > 0:
                raise RateLimited(max(1, math.ceil(wait)))
            if len(self._hits) >= MAX_TRACKED_KEYS:
                self._evict()
            for rule, hits in windows:
                hits.append(now)
                self._hits[(bucket, key, rule.window_s)] = hits

    def _evict(self) -> None:
        stale = sorted(self._hits, key=lambda k: self._hits[k][-1] if self._hits[k] else 0.0)
        for k in stale[: max(1, len(stale) // 10)]:
            del self._hits[k]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()


def client_ip(request: Request | None) -> str:
    """The address Traefik saw. Traefik appends the peer to X-Forwarded-For, so the last entry is the
    one a client cannot forge; without the header (local runs) the socket peer is used."""
    if request is None:
        return ""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        last = forwarded.split(",")[-1].strip()
        if last:
            return last[:64]
    return request.client.host if request.client else ""


def enforce(bucket: str, policy: Policy, *, user_id: str, request: Request | None) -> None:
    """Raises HTTP 429 with Retry-After when the user or their address is over the limit."""
    try:
        limiter.check(bucket, f"user:{user_id}", policy.per_user)
        ip = client_ip(request)
        if ip:
            limiter.check(bucket, f"ip:{ip}", policy.per_ip)
    except RateLimited as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Сұраныс тым жиі жіберілді. Сәл күтіп, қайталап көріңіз.",
            headers={"Retry-After": str(exc.retry_after)},
        ) from None


# Endpoint policies. The legacy /api/ai/* tools are not used by the web client (author tools only).
AI_GENERATE = Policy(per_user=(Rule(5, MINUTE), Rule(50, DAY)), per_ip=(Rule(10, MINUTE), Rule(100, DAY)))
AI_EVALUATE = Policy(per_user=(Rule(10, MINUTE), Rule(200, DAY)), per_ip=(Rule(20, MINUTE), Rule(400, DAY)))
AI_SUBMIT = Policy(per_user=(Rule(3, MINUTE), Rule(30, DAY)), per_ip=(Rule(30, MINUTE), Rule(600, DAY)))
LEARNING_ANALYSIS = Policy(per_user=(Rule(5, MINUTE), Rule(40, DAY)), per_ip=(Rule(30, MINUTE), Rule(600, DAY)))
GAME_TEXT = Policy(per_user=(Rule(6, MINUTE), Rule(120, DAY)))
