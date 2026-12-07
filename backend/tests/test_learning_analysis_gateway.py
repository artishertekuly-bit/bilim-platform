"""Learning analysis goes through the LLM gateway (2026-12-08): route, priority, cache key, budget, errors.
FakeProvider only: no network, $0. Іске қосу: python -m unittest discover -s backend/tests -t backend"""

from __future__ import annotations

import unittest
from unittest import mock

from app.llm_gateway import LLMGateway, Task, load_config, parse_config
from app.llm_gateway.budget import DailyBudget
from app.llm_gateway.config import DEFAULT_CONFIG_PATH
from app.llm_gateway.contracts import TASK_PRIORITY, Priority
from app.llm_gateway.providers import FakeProvider, ProviderError
from app.llm_gateway.telemetry import MemorySink
from app.schemas.learning_analysis import LearningAiMode, LearningAiRequest, LearningAiRole
from app.services import learning_analysis_llm as LLM
from app.services.learning_analysis_prompt import PROMPT_VERSION, build_learning_analysis_instructions

from tests.test_llm_gateway import ENV, base_config


def request(mode: LearningAiMode = LearningAiMode.student_tracker, role: LearningAiRole | None = None) -> LearningAiRequest:
    role = role or (LearningAiRole.student if mode.value.startswith("student") else LearningAiRole.teacher)
    # The prompt builders read only the mode; scope validation (courseId, studentId) is the API's concern.
    return LearningAiRequest.model_construct(mode=mode, role=role, prompt="Енді не істеймін?",
                                             selected_suggestion_id=None, scope=None, conversation_history=[])


class RouteConfigTests(unittest.TestCase):
    def test_shipped_route(self) -> None:
        config = load_config(DEFAULT_CONFIG_PATH, {"OPENAI_API_KEY": "x"})
        route = config.route(Task.LEARNING_ANALYSIS)
        self.assertEqual((route.model, route.mode, route.max_output_tokens, route.timeout_s),
                         ("small", "sync", 1500, 30.0))
        self.assertTrue(route.prompt_cache)
        self.assertEqual(TASK_PRIORITY[Task.LEARNING_ANALYSIS], Priority.INTERACTIVE)

    def test_dead_game_variants_are_gone(self) -> None:
        variants = load_config(DEFAULT_CONFIG_PATH, {"OPENAI_API_KEY": "x"}).routes[Task.GENERATION_FAST].variants
        self.assertFalse({"game_mcq", "game_topic_mcq", "game_debate"} & set(variants))


class GatewayCallTests(unittest.IsolatedAsyncioTestCase):
    def gateway(self, *script: object, budget: DailyBudget | None = None) -> tuple[LLMGateway, FakeProvider]:
        data = base_config()
        data["routes"]["learning_analysis"] = dict(data["routes"]["learning_analysis"], prompt_cache=True)
        data["models"]["small"]["pricing"] = {"input_per_mtok": 0.75, "output_per_mtok": 4.5}
        provider = FakeProvider("primary", script)
        gw = LLMGateway(parse_config(data, ENV), providers={"primary": provider}, sink=MemorySink(),
                        budget=budget or DailyBudget(None))
        return gw, provider

    async def test_answer_comes_from_the_gateway(self) -> None:
        gw, provider = self.gateway("**Қысқаша жауап** — бәрі жақсы.\n\n\n\nКелесі қадам.")
        with mock.patch.object(LLM, "get_gateway", return_value=gw):
            answer = await LLM.generate_learning_analysis_with_llm(payload=request(), context={"x": 1})
        self.assertEqual(answer, "**Қысқаша жауап** — бәрі жақсы.\n\nКелесі қадам.")
        call = provider.calls[0]
        self.assertEqual(call.model, "small-model")
        self.assertEqual(call.prompt_cache_key, f"learning_analysis.student_ai_tracker:{PROMPT_VERSION}")
        self.assertEqual(call.messages[0].content, build_learning_analysis_instructions(request()))

    async def test_provider_failure_becomes_a_service_error(self) -> None:
        gw, _ = self.gateway(ProviderError("HTTP 400", retryable=False, status=400))
        with mock.patch.object(LLM, "get_gateway", return_value=gw), self.assertRaises(LLM.LearningAnalysisLlmError):
            await LLM.generate_learning_analysis_with_llm(payload=request(), context={})

    async def test_budget_cap_refuses_before_any_call(self) -> None:
        gw, provider = self.gateway(budget=DailyBudget(0.0000001))
        with mock.patch.object(LLM, "get_gateway", return_value=gw), self.assertRaises(LLM.LearningAnalysisLlmError):
            await LLM.generate_learning_analysis_with_llm(payload=request(), context={})
        self.assertEqual(provider.calls, [])

    async def test_unconfigured_gateway_is_reported_not_raised(self) -> None:
        gw = LLMGateway(parse_config(base_config(), {}), sink=MemorySink(), budget=DailyBudget(None))
        with mock.patch.object(LLM, "get_gateway", return_value=gw):
            self.assertFalse(LLM.is_learning_analysis_llm_configured())


class PromptTests(unittest.TestCase):
    def test_each_mode_prompt_is_static(self) -> None:
        for mode in LearningAiMode:
            self.assertEqual(build_learning_analysis_instructions(request(mode)),
                             build_learning_analysis_instructions(request(mode)))

    def test_reply_language_is_kazakh_and_shared_prefix_first(self) -> None:
        texts = [build_learning_analysis_instructions(request(mode)) for mode in LearningAiMode]
        self.assertTrue(all("literary Kazakh" in text for text in texts))
        prefix = texts[0][:2000]
        self.assertTrue(all(text.startswith(prefix) for text in texts))


if __name__ == "__main__":
    unittest.main()
