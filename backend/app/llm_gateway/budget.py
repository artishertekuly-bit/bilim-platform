"""Daily spend cap for every paid model call in this process — the kill switch (security audit H5).

Each call reserves its worst case before it starts (input estimate plus `max_output_tokens`, priced at the
model's dearer rate) and releases it when the attempt ends; the real cost from the usage report is then
counted as spent. When spent + reserved + the new reservation would pass the cap, the call is refused with
`LLMBudgetExceeded` until the next UTC day. The cap is per process and resets on restart.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .errors import LLMUnavailableError

logger = logging.getLogger("bilim.llm.budget")

BUDGET_ENV = "LLM_DAILY_BUDGET_USD"


class LLMBudgetExceeded(LLMUnavailableError):
    """The day's total model spend is used up: no paid call runs until the next UTC day."""


def parse_budget(value: object, where: str = "daily_budget_usd") -> float | None:
    """`None` or an empty value means no cap. Anything else must be a positive number of US dollars."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        amount = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValueError(f"{where}: сан болуы керек") from None
    if not amount > 0:
        raise ValueError(f"{where}: оң сан болуы керек")
    return amount


class DailyBudget:
    def __init__(self, limit_usd: float | None, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._limit = limit_usd
        self._now = now
        self._lock = threading.Lock()
        self._day = now().date()
        self._spent = 0.0
        self._reserved = 0.0

    @property
    def limit(self) -> float | None:
        return self._limit

    def configure(self, limit_usd: float | None) -> None:
        with self._lock:
            self._limit = limit_usd

    def snapshot(self) -> dict[str, float | None]:
        with self._lock:
            self._roll()
            return {"limit_usd": self._limit, "spent_usd": round(self._spent, 6), "reserved_usd": round(self._reserved, 6)}

    def reserve(self, amount_usd: float) -> float:
        """Holds `amount_usd` for one attempt. Returns what was held, to give back to `release`."""
        amount = max(0.0, float(amount_usd))
        with self._lock:
            self._roll()
            if self._limit is not None and self._spent + self._reserved + amount > self._limit:
                logger.error("LLM daily budget exhausted: spent=%.4f reserved=%.4f asked=%.4f limit=%.2f",
                             self._spent, self._reserved, amount, self._limit)
                raise LLMBudgetExceeded("Бүгінгі ЖИ шығын шегі бітті. Ертең қайталап көріңіз.",
                                        retry_after=self._seconds_to_midnight())
            self._reserved += amount
            return amount

    def release(self, amount_usd: float) -> None:
        with self._lock:
            self._reserved = max(0.0, self._reserved - max(0.0, float(amount_usd)))

    def spend(self, amount_usd: float | None) -> None:
        if not amount_usd or amount_usd <= 0:
            return
        with self._lock:
            self._roll()
            self._spent += float(amount_usd)

    def _roll(self) -> None:
        today = self._now().date()
        if today != self._day:
            # A new day: yesterday's spend no longer counts. In-flight reservations are dropped too, so a
            # reservation that was never released (a crashed call) cannot block the cap for longer than a day.
            self._day, self._spent, self._reserved = today, 0.0, 0.0

    def _seconds_to_midnight(self) -> float:
        now = self._now()
        midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
        return max(60.0, (midnight - now).total_seconds())


# The direct OpenAI client outside the gateway (legacy `ai_engine`) counts against the same cap.
# (Learning analysis moved into the gateway on 2026-12-08: route `learning_analysis`.)
# They are priced like the gateway's "small" model, which is not cheaper than their default models.
DIRECT_INPUT_PER_MTOK = 0.75
DIRECT_OUTPUT_PER_MTOK = 4.5
DIRECT_CHARS_PER_TOKEN = 2.5


def direct_reservation(payload: object, *, max_output_tokens: int, retries: int) -> float:
    """Worst case in USD of one direct call: the prompt plus the output cap, once per SDK try."""
    chars = len(payload) if isinstance(payload, str) else len(json.dumps(payload, ensure_ascii=False, default=str))
    per_try = (math.ceil(chars / DIRECT_CHARS_PER_TOKEN) * DIRECT_INPUT_PER_MTOK
               + max(0, max_output_tokens) * DIRECT_OUTPUT_PER_MTOK) / 1_000_000
    return per_try * (1 + max(0, retries))


def direct_cost(response: object, reserved: float) -> float:
    """Cost of a direct call from its usage report (Responses or Chat API); the reservation when absent."""
    usage = response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
    if usage is None:
        return reserved

    def read(name: str) -> int:
        value = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
        return int(value) if isinstance(value, (int, float)) else 0

    input_tokens = read("input_tokens") or read("prompt_tokens")
    output_tokens = read("output_tokens") or read("completion_tokens")
    return (input_tokens * DIRECT_INPUT_PER_MTOK + output_tokens * DIRECT_OUTPUT_PER_MTOK) / 1_000_000


_shared: DailyBudget | None = None
_shared_lock = threading.Lock()


def _default_limit() -> float | None:
    """`LLM_DAILY_BUDGET_USD` wins; otherwise `daily_budget_usd` from the gateway config file."""
    from .config import DEFAULT_CONFIG_PATH  # local import: config imports this module

    env_value = os.getenv(BUDGET_ENV)
    if env_value is not None and env_value.strip():
        return parse_budget(env_value, BUDGET_ENV)
    path = Path(os.getenv("LLM_GATEWAY_CONFIG") or DEFAULT_CONFIG_PATH)
    try:
        return parse_budget(json.loads(path.read_text(encoding="utf-8")).get("daily_budget_usd"))
    except (OSError, ValueError, AttributeError):
        logger.exception("LLM daily budget could not be read from %s", path)
        return None


def shared_budget() -> DailyBudget:
    """The one budget every gateway and the legacy engine in this process count against."""
    global _shared
    if _shared is None:
        with _shared_lock:
            if _shared is None:
                _shared = DailyBudget(_default_limit())
    return _shared
