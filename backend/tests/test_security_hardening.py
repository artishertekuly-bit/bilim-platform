"""Security audit (2026-12-01) guards: request limits, the daily LLM spend cap, the role lookup.
Іске қосу: python -m unittest discover -s backend/tests -t backend"""

from __future__ import annotations

import re
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import HTTPException

from app import ai_engine, rate_limit
from app.dependencies import auth
from app.llm_gateway import ConfigError, LLMGateway, LLMUnavailableError, Task, parse_config
from app.llm_gateway.budget import DailyBudget, LLMBudgetExceeded, direct_cost, shared_budget
from app.llm_gateway.config import Pricing
from app.llm_gateway.contracts import Usage
from app.llm_gateway.providers import FakeProvider
from app.llm_gateway.telemetry import MemorySink

from tests.test_llm_gateway import ENV, MESSAGES, PROMPT, FakeClock, base_config


class FakeRequest:
    def __init__(self, forwarded: str | None = None, peer: str = "10.0.0.5") -> None:
        self.headers = {"x-forwarded-for": forwarded} if forwarded else {}
        self.client = SimpleNamespace(host=peer)


class RateLimiterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 0.0
        self.limiter = rate_limit.RateLimiter(clock=lambda: self.now)

    def test_window_blocks_then_frees(self) -> None:
        rules = (rate_limit.Rule(2, 60),)
        self.limiter.check("b", "user:1", rules)
        self.limiter.check("b", "user:1", rules)
        with self.assertRaises(rate_limit.RateLimited) as err:
            self.limiter.check("b", "user:1", rules)
        self.assertEqual(err.exception.retry_after, 60)
        self.limiter.check("b", "user:2", rules)  # another user has their own window
        self.now = 61
        self.limiter.check("b", "user:1", rules)

    def test_refused_request_is_not_counted(self) -> None:
        rules = (rate_limit.Rule(5, 60), rate_limit.Rule(1, 86_400))
        self.limiter.check("b", "k", rules)
        for _ in range(3):
            with self.assertRaises(rate_limit.RateLimited):
                self.limiter.check("b", "k", rules)
        self.now = 86_401
        self.limiter.check("b", "k", rules)

    def test_client_ip_uses_the_hop_traefik_appended(self) -> None:
        self.assertEqual(rate_limit.client_ip(FakeRequest("6.6.6.6, 203.0.113.9")), "203.0.113.9")
        self.assertEqual(rate_limit.client_ip(FakeRequest()), "10.0.0.5")

    def test_enforce_raises_429_with_retry_after(self) -> None:
        rate_limit.limiter.reset()
        policy = rate_limit.Policy(per_user=(rate_limit.Rule(1, 60),))
        rate_limit.enforce("test.enforce", policy, user_id="u1", request=FakeRequest())
        with self.assertRaises(HTTPException) as err:
            rate_limit.enforce("test.enforce", policy, user_id="u1", request=FakeRequest())
        self.assertEqual(err.exception.status_code, 429)
        self.assertIn("Retry-After", err.exception.headers)
        rate_limit.limiter.reset()

    def test_shared_ip_limit_is_looser_than_user_limit(self) -> None:
        for policy in (rate_limit.AI_SUBMIT, rate_limit.LEARNING_ANALYSIS):
            self.assertGreater(policy.per_ip[0].limit, policy.per_user[0].limit)


class DailyBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        self.budget = DailyBudget(1.0, now=lambda: self.now)

    def test_reservations_and_spend_share_the_cap(self) -> None:
        held = self.budget.reserve(0.6)
        with self.assertRaises(LLMBudgetExceeded) as err:
            self.budget.reserve(0.5)
        self.assertIsInstance(err.exception, LLMUnavailableError)  # callers already handle this type
        self.assertGreater(err.exception.retry_after, 0)
        self.budget.release(held)
        self.budget.spend(0.2)
        self.budget.reserve(0.7)
        with self.assertRaises(LLMBudgetExceeded):
            self.budget.reserve(0.2)

    def test_new_utc_day_resets(self) -> None:
        self.budget.spend(1.0)
        with self.assertRaises(LLMBudgetExceeded):
            self.budget.reserve(0.01)
        self.now += timedelta(days=1)
        self.budget.reserve(0.5)

    def test_no_limit_never_refuses(self) -> None:
        budget = DailyBudget(None)
        budget.reserve(1_000.0)
        budget.spend(1_000.0)

    def test_direct_cost_reads_both_usage_shapes(self) -> None:
        responses = SimpleNamespace(usage=SimpleNamespace(input_tokens=1_000_000, output_tokens=0))
        chat = {"usage": {"prompt_tokens": 0, "completion_tokens": 1_000_000}}
        self.assertAlmostEqual(direct_cost(responses, 9.0), 0.75)
        self.assertAlmostEqual(direct_cost(chat, 9.0), 4.5)
        self.assertEqual(direct_cost(SimpleNamespace(), 9.0), 9.0)  # no usage: count the reservation


class GatewayBudgetTests(unittest.IsolatedAsyncioTestCase):
    def make(self, limit: float) -> tuple[LLMGateway, FakeProvider, DailyBudget]:
        data = base_config()
        data["models"]["small"]["pricing"] = {"input_per_mtok": 1.0, "output_per_mtok": 10.0}
        clock = FakeClock()
        provider = FakeProvider("primary")
        budget = DailyBudget(limit)
        gateway = LLMGateway(parse_config(data, ENV), providers={"primary": provider, "reserve": FakeProvider("r")},
                             sink=MemorySink(), clock=clock, sleep=clock.sleep, budget=budget)
        return gateway, provider, budget

    async def test_call_over_the_cap_never_reaches_the_provider(self) -> None:
        gateway, provider, _ = self.make(limit=0.0001)  # below one worst-case reservation
        with self.assertRaises(LLMBudgetExceeded):
            await gateway.complete(Task.MODERATION, PROMPT, MESSAGES)
        self.assertEqual(provider.calls, [])

    async def test_real_cost_is_spent_and_reservation_released(self) -> None:
        gateway, provider, budget = self.make(limit=1.0)
        await gateway.complete(Task.MODERATION, PROMPT, MESSAGES)
        snap = budget.snapshot()
        expected = Pricing(1.0, 10.0).cost(Usage(input_tokens=10, output_tokens=5))  # FakeProvider usage
        self.assertAlmostEqual(snap["spent_usd"], expected, places=6)
        self.assertEqual(snap["reserved_usd"], 0)
        self.assertEqual(len(provider.calls), 1)

    async def test_stream_counts_too(self) -> None:
        gateway, _, budget = self.make(limit=1.0)
        provider = gateway._providers["primary"]
        provider.push("сәлем")
        chunks = [c async for c in gateway.stream(Task.EXAMINER_DIALOG, PROMPT, MESSAGES)]
        self.assertTrue(chunks)
        self.assertGreater(budget.snapshot()["spent_usd"], 0)
        self.assertEqual(budget.snapshot()["reserved_usd"], 0)


class BudgetConfigTests(unittest.TestCase):
    def test_config_value_and_env_override(self) -> None:
        data = base_config()
        data["daily_budget_usd"] = 2.5
        self.assertEqual(parse_config(data, ENV).daily_budget_usd, 2.5)
        self.assertEqual(parse_config(data, {**ENV, "LLM_DAILY_BUDGET_USD": "0.75"}).daily_budget_usd, 0.75)
        self.assertIsNone(parse_config(base_config(), ENV).daily_budget_usd)
        for bad in (0, -1, "many"):
            data["daily_budget_usd"] = bad
            with self.assertRaises(ConfigError):
                parse_config(data, ENV)

    def test_shipped_config_has_a_cap(self) -> None:
        from app.llm_gateway import load_config

        self.assertIsNotNone(load_config(env={**ENV}).daily_budget_usd)


class LegacyEngineBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.budget = shared_budget()
        self.saved = self.budget.limit
        self.addCleanup(self.budget.configure, self.saved)

    def test_refused_call_is_never_sent(self) -> None:
        self.budget.configure(0.000001)
        sent: list[int] = []
        with self.assertRaises(LLMBudgetExceeded):
            ai_engine._budgeted(lambda: sent.append(1), "prompt")
        self.assertEqual(sent, [])

    def test_allowed_call_is_counted(self) -> None:
        self.budget.configure(1_000.0)
        before = self.budget.snapshot()["spent_usd"]
        response = SimpleNamespace(usage=SimpleNamespace(input_tokens=100, output_tokens=100))
        self.assertIs(ai_engine._budgeted(lambda: response, "prompt"), response)
        self.assertGreater(self.budget.snapshot()["spent_usd"], before)


class LegacyEngineIsolationTests(unittest.TestCase):
    """2026-12-08: ai_engine is deprecated; only the admin /api/ai/* bridge (ai_adapter) may import it."""

    def test_no_v2_module_imports_the_legacy_engine(self) -> None:
        app_dir = Path(__file__).resolve().parents[1] / "app"
        allowed = {app_dir / "ai_adapter.py", app_dir / "ai_engine.py"}
        offenders = [
            str(path.relative_to(app_dir))
            for path in app_dir.rglob("*.py")
            if path not in allowed
            and re.search(r"^\s*(from|import)\s.*\bai_engine\b", path.read_text(encoding="utf-8"), re.MULTILINE)
        ]
        self.assertEqual(offenders, [])

    def test_learning_analysis_has_no_direct_openai_client(self) -> None:
        source = (Path(__file__).resolve().parents[1] / "app" / "services" / "learning_analysis_llm.py").read_text(
            encoding="utf-8")
        self.assertIsNone(re.search(r"^\s*(from|import)\s+openai\b", source, re.MULTILINE))
        self.assertIn("Task.LEARNING_ANALYSIS", source)


class RoleLookupTests(unittest.TestCase):
    """H7: the role comes only from `user_roles`; a failed lookup is a 503, never `user_metadata`."""

    def setUp(self) -> None:
        auth._USER_ROLE_CACHE.clear()
        self.addCleanup(auth._USER_ROLE_CACHE.clear)

    @staticmethod
    def client(rows=None, error: Exception | None = None):
        query = mock.MagicMock()
        for name in ("select", "eq", "order", "limit"):
            getattr(query, name).return_value = query
        if error is not None:
            query.execute.side_effect = error
        else:
            query.execute.return_value = SimpleNamespace(data=rows or [])
        return SimpleNamespace(table=lambda _name: query)

    def test_role_from_table(self) -> None:
        with mock.patch.object(auth, "get_supabase_service_client", return_value=self.client([{"role": "teacher"}])):
            self.assertEqual(auth.get_user_role("u1"), "teacher")

    def test_failed_lookup_is_503_and_not_cached(self) -> None:
        with mock.patch.object(auth, "get_supabase_service_client", return_value=self.client(error=OSError("down"))):
            with self.assertRaises(HTTPException) as err:
                auth.get_user_role("u1", default_role="admin")
        self.assertEqual(err.exception.status_code, 503)
        self.assertNotIn("u1", auth._USER_ROLE_CACHE)

    def test_missing_service_client_is_503(self) -> None:
        with mock.patch.object(auth, "get_supabase_service_client", return_value=None):
            with self.assertRaises(HTTPException) as err:
                auth.get_user_role("u1")
        self.assertEqual(err.exception.status_code, 503)

    def test_token_role_ignores_user_metadata(self) -> None:
        user = SimpleNamespace(id="11111111-1111-1111-1111-111111111111", user_metadata={"role": "admin"})
        supabase = SimpleNamespace(auth=SimpleNamespace(get_user=lambda _t: SimpleNamespace(user=user)))
        with mock.patch.object(auth, "get_supabase_auth_client", return_value=supabase), \
                mock.patch.object(auth, "get_supabase_service_client", return_value=self.client([])):
            auth._TOKEN_CACHE.clear()
            _, role = auth.resolve_user_from_bearer_token("token-h7")
        auth._TOKEN_CACHE.clear()
        self.assertEqual(role, "student")


class PublicSurfaceTests(unittest.TestCase):
    """M1, M2, M5: in production there is no API map, the open health check says only "up", and every
    response carries the browser hardening headers."""

    def test_production_surface(self) -> None:
        import importlib
        import os

        from fastapi.testclient import TestClient

        import app.main as main_module

        try:
            with mock.patch.dict(os.environ, {"APP_ENV": "production"}):
                main = importlib.reload(main_module)
                client = TestClient(main.app)
                health = client.get("/health")
                self.assertEqual(health.json(), {"ok": True})
                self.assertIn("max-age=", health.headers.get("strict-transport-security", ""))
                self.assertEqual(health.headers.get("x-frame-options"), "DENY")
                for path in ("/docs", "/redoc", "/openapi.json"):
                    self.assertEqual(client.get(path).status_code, 404, path)
                self.assertEqual(client.get("/api/admin/health").status_code, 401)
        finally:
            importlib.reload(main_module)  # back to the developer environment for the other tests


class NativeAppCorsTests(unittest.TestCase):
    """The Android app (Capacitor) serves the frontend from https://localhost / capacitor://localhost: those
    origins pass CORS in production next to ALLOWED_ORIGINS; other origins still do not."""

    def test_native_origins_allowed_in_production(self) -> None:
        import importlib
        import os

        from fastapi.testclient import TestClient

        import app.main as main_module

        env = {"APP_ENV": "production", "ALLOWED_ORIGINS": "https://bilim.example"}
        try:
            with mock.patch.dict(os.environ, env):
                main = importlib.reload(main_module)
                client = TestClient(main.app)
                for origin in ("https://localhost", "capacitor://localhost", "https://bilim.example"):
                    for path in ("/api/tutor/v1/chat", "/api/examiner/v1/sessions", "/api/games/v1/rooms",
                                 "/api/learning-analysis"):
                        preflight = client.options(
                            path,
                            headers={
                                "Origin": origin,
                                "Access-Control-Request-Method": "POST",
                                "Access-Control-Request-Headers": "authorization,content-type",
                            },
                        )
                        self.assertEqual(preflight.status_code, 200, (origin, path))
                        self.assertEqual(preflight.headers.get("access-control-allow-origin"), origin)
                denied = client.options(
                    "/api/tutor/v1/chat",
                    headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
                )
                self.assertNotEqual(denied.headers.get("access-control-allow-origin"), "https://evil.example")
                self.assertEqual(main._build_allowed_origins().count("https://localhost"), 1)
        finally:
            importlib.reload(main_module)


if __name__ == "__main__":
    unittest.main()
