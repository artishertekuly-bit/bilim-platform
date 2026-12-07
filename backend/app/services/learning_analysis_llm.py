"""AI Tracker / AI Assistant LLM call, through the shared LLM gateway (task `learning_analysis`).

Before, this module had its own raw `AsyncOpenAI` client (Responses API, `OPENAI_MODEL`, a direct budget wrapper).
Now the gateway owns the model choice (`config/llm_gateway.json` → `routes.learning_analysis`), rate limits, retries,
the shared `$` daily budget, telemetry and the prompt-cache key, the same as every other LLM path.
"""

from __future__ import annotations

import logging
import re

from app.llm_gateway import (
    ConfigError,
    LLMGatewayError,
    LLMRequestError,
    LLMUnavailableError,
    Message,
    PromptRef,
    Task,
    get_gateway,
)
from app.llm_gateway.budget import LLMBudgetExceeded
from app.schemas.learning_analysis import LearningAiRequest
from app.services.learning_analysis_prompt import (
    PROMPT_VERSION,
    build_learning_analysis_input,
    build_learning_analysis_instructions,
    mode_label,
)

logger = logging.getLogger("bilimcorp.learning_analysis.llm")

MAX_ANSWER_LENGTH = 12000


class LearningAnalysisLlmError(RuntimeError):
    pass


def _clean_answer_text(value: object, limit: int | None = None) -> str:
    text = str(value or "").replace("\x00", " ").strip()
    if limit:
        text = text[:limit]
    normalized = "\n".join(line.rstrip() for line in text.splitlines()).strip()
    # Keep markdown readable, but collapse excessive empty space.
    return re.sub(r"\n{3,}", "\n\n", normalized)


def is_learning_analysis_llm_configured() -> bool:
    """True when the gateway can serve `learning_analysis`: its model name resolves and its provider has a key/url."""
    try:
        config = get_gateway().config
        route = config.route(Task.LEARNING_ANALYSIS)
        model = config.models[route.model]
        return model.model is not None and config.providers[model.provider].configured
    except (ConfigError, KeyError):
        return False


def prompt_ref(payload: LearningAiRequest) -> PromptRef:
    """One prompt id per mode: each mode's system text is static, so each gets its own provider cache key."""
    return PromptRef(f"learning_analysis.{mode_label(payload.mode)}", PROMPT_VERSION)


def learning_analysis_messages(payload: LearningAiRequest, context: dict) -> list[Message]:
    return [
        Message("system", build_learning_analysis_instructions(payload)),
        Message("user", build_learning_analysis_input(payload=payload, context=context)),
    ]


def _public_error(exc: Exception) -> str:
    if isinstance(exc, LLMBudgetExceeded):
        return "ЖИ-дің бүгінгі шығын шегі бітті. Ертең қайталап көріңіз."
    if isinstance(exc, ConfigError):
        return "ЖИ моделі бапталмаған (LLM gateway конфигурациясы)."
    if isinstance(exc, LLMUnavailableError):
        return "ЖИ моделі уақытша жауап бермеді. Біраздан кейін қайталап көріңіз."
    if isinstance(exc, LLMRequestError):
        return "ЖИ моделі сұранысты қабылдамады."
    return "AI model сұранысын орындау мүмкін болмады."


async def generate_learning_analysis_with_llm(*, payload: LearningAiRequest, context: dict) -> str:
    if not is_learning_analysis_llm_configured():
        raise LearningAnalysisLlmError("OpenAI API key configured емес.")
    try:
        result = await get_gateway().complete(
            Task.LEARNING_ANALYSIS, prompt_ref(payload), learning_analysis_messages(payload, context)
        )
    except LLMGatewayError as exc:
        logger.warning("learning analysis gateway call failed: %s", type(exc).__name__)
        raise LearningAnalysisLlmError(_public_error(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — the caller falls back to the deterministic answer
        logger.exception("Unexpected learning analysis LLM failure")
        raise LearningAnalysisLlmError(_public_error(exc)) from exc

    answer = _clean_answer_text(result.text, MAX_ANSWER_LENGTH)
    if not answer:
        raise LearningAnalysisLlmError("AI model бос жауап қайтарды.")
    return answer
