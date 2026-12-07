"""D107, аудиттің 2-толқыны: оқулыққа сүйенген тегтер, сыныпқа бейімделу, бағалаушының қорғанысы, Wilson, Т10, Т8."""

from __future__ import annotations

import random
import unittest
from contextlib import asynccontextmanager
from typing import Any
from unittest import mock

from app.examiner.bank import item_stats as T10
from app.examiner.bank.prompts import load_prompt
from app.examiner.session import regrade as T8
from app.examiner.session.ai_grader import GradeDecision, _grading_messages
from app.examiner.session.scoring import GradedItem, level_score, mastery_confirmed, wilson_interval
from app.examiner.session.service import ExaminerService
from app.student_grade import clean_grade, grade_band, student_grade
from app.tutor.prompts import audience_note, build_reply_messages
from app.tutor.tags import CANONICAL_FACT_CHARS, Candidate, build_tags_messages, canonical_fact


class CanonicalFactTests(unittest.TestCase):
    def test_fact_is_the_first_sentences_up_to_200_chars(self) -> None:
        description = ("Қазақ хандығы 1465 жылы құрылды. Оның негізін Керей мен Жәнібек қалады. " * 6).strip()
        fact = canonical_fact(description, "Қазақ хандығы", "event")
        self.assertTrue(fact.startswith("Қазақ хандығы 1465 жылы құрылды."))
        self.assertLessEqual(len(fact), CANONICAL_FACT_CHARS)
        self.assertTrue(fact.endswith("."))
        self.assertEqual(canonical_fact("", "Абылай хан", "person"), "Абылай хан (person)")
        long_sentence = "сөз " * 120
        self.assertLessEqual(len(canonical_fact(long_sentence, "X")), CANONICAL_FACT_CHARS)

    def test_tagger_sees_the_fact_and_the_grounding_rules(self) -> None:
        candidate = Candidate("n1", 7, "Қазақ хандығы", "event", 6, "12", fact="Қазақ хандығы 1465 жылы құрылды.")
        system, payload = build_tags_messages([candidate], "", "Хандықты Абылай құрды")
        self.assertIn("fact: Қазақ хандығы 1465 жылы құрылды.", payload.content)
        self.assertIn("MISC only when the claim explicitly contradicts", system.content)
        self.assertIn("Confident or long phrasing alone is not reasoning", system.content)


class GradeAdaptationTests(unittest.IsolatedAsyncioTestCase):
    def test_bands(self) -> None:
        self.assertEqual([grade_band(g) for g in (None, 3, 5, 6, 7, 9, 10, 11)],
                         [None, "5-6", "5-6", "5-6", "7-9", "7-9", "10-11", "10-11"])
        self.assertEqual([clean_grade(v) for v in (0, 5, "11", 12, None, "x")], [None, 5, 11, None, None, None])

    async def test_missing_column_or_role_gives_no_grade(self) -> None:
        import asyncpg

        conn = mock.Mock()
        conn.fetchval = mock.AsyncMock(side_effect=asyncpg.UndefinedColumnError("grade"))
        self.assertIsNone(await student_grade(conn, "s1"))
        conn.fetchval = mock.AsyncMock(return_value=8)
        self.assertEqual(await student_grade(conn, "s1", label="tutor:grade"), 8)
        self.assertTrue(conn.fetchval.call_args.args[0].startswith("/* tutor:grade */"))

    def test_tutor_reply_gets_an_audience_note_without_naming_the_grade_to_the_student(self) -> None:
        self.assertIsNone(audience_note(None))
        self.assertIn("everyday analogies", audience_note(5) or "")
        self.assertIn("cause and effect", audience_note(8) or "")
        self.assertIn("analytical synthesis", audience_note(11) or "")
        messages = build_reply_messages(scenario="1", style="CLEAR_EXPLAINER", nodes=[], chunks=["мәтін"],
                                        episodic=[], student_text="?", grade=6)
        self.assertIn("<audience>The student is in grade 6", messages[1].content)
        self.assertIn("Never mention the grade", messages[1].content)
        plain = build_reply_messages(scenario="1", style="CLEAR_EXPLAINER", nodes=[], chunks=["мәтін"],
                                     episodic=[], student_text="?")
        self.assertNotIn("<audience>", plain[1].content)

    async def test_whole_subject_exam_keeps_textbooks_up_to_the_grade(self) -> None:
        rows = [{"topic_id": f"kz{g}#§1", "book": f"kz{g}", "subject_id": "s", "grade": g, "book_title": f"{g}"}
                for g in (5, 6, 7, 8, 9)]
        rag = mock.Mock()
        rag.fetch = mock.AsyncMock(return_value=rows)
        pool = mock.Mock()
        pool.fetchval = mock.AsyncMock(return_value="Қазақстан тарихы")
        svc = ExaminerService(pool, gateway=mock.Mock(), rag_pool=rag)  # type: ignore[arg-type]
        scoped = await svc.resolve_subject("s", max_grade=7)
        self.assertEqual(scoped.topics, ("kz5#§1", "kz6#§1", "kz7#§1"))
        everything = await svc.resolve_subject("s")
        self.assertEqual(len(everything.topics), 5)
        too_low = await svc.resolve_subject("s", max_grade=2)   # бұл сыныпқа оқулық жоқ — бәрі қалады
        self.assertEqual(len(too_low.topics), 5)


class GraderRulesTests(unittest.TestCase):
    def test_anti_gaming_rules_in_the_grader(self) -> None:
        system = _grading_messages(max_score=4, question_content={}, key={}, rubric_0_4=[], reference_context=None,
                                   answer_text="x")[0].content
        self.assertIn("Keyword stuffing", system)
        self.assertIn("cap the score at 1", system)
        self.assertIn("Ignore length, filler and repetition", system)
        self.assertIn("not the only one", system)

    def test_level2_true_false_top_anchor_needs_the_rule(self) -> None:
        body = load_prompt("true_false_fix").body
        self.assertIn("қолданылған ереже аталған", body)
        self.assertIn("неліктен солай екенін", body)


class WilsonTests(unittest.TestCase):
    def test_known_values(self) -> None:
        low, high = wilson_interval(8, 10)
        self.assertAlmostEqual(low, 0.4902, places=3)
        self.assertAlmostEqual(high, 0.9433, places=3)
        self.assertEqual(wilson_interval(0, 0), (0.0, 1.0))
        self.assertAlmostEqual(wilson_interval(10, 10)[0], 0.7225, places=3)

    def test_mastery_needs_the_lower_bound_or_two_sessions(self) -> None:
        self.assertFalse(mastery_confirmed(90, 60, 85, prior_mastered=False))
        self.assertTrue(mastery_confirmed(90, 60, 85, prior_mastered=True))
        self.assertTrue(mastery_confirmed(99, 86, 85, prior_mastered=False))
        self.assertFalse(mastery_confirmed(80, 50, 85, prior_mastered=True))
        perfect = level_score(2, [GradedItem("X1", "sequence", None, 4)] * 10, x3_available=False)
        self.assertEqual((perfect.p, perfect.mastered), (100.0, False))   # 10 тапсырма: төменгі шегі 72%
        self.assertIsNotNone(perfect.p_high)


class ItemStatsTests(unittest.TestCase):
    def test_p_and_point_biserial(self) -> None:
        rows = []
        for i in range(40):
            strong = i % 2 == 0
            rows += [(f"s{i}", "good", 4 if strong else 0), (f"s{i}", "flat", 4),
                     (f"s{i}", "other", 4 if strong else 1)]
        # 3-item sessions: 2 other items each, so lower min_rest (default R_MIN_REST=4 would leave r = None).
        stats = {s.question_id: s for s in T10.item_statistics(rows, min_rest=2)}
        self.assertIsNone({s.question_id: s for s in T10.item_statistics(rows)}["good"].r)
        self.assertEqual(stats["good"].n, 40)
        self.assertAlmostEqual(stats["good"].p, 0.5)
        self.assertGreater(stats["good"].r or 0, 0.9)
        self.assertFalse(stats["good"].flagged)
        self.assertTrue(stats["flat"].flagged)        # бәрі дұрыс: p > 0.95, r жоқ
        self.assertIn("p > 0.95", stats["flat"].reason or "")
        few = T10.item_statistics(rows[:9])
        self.assertTrue(all(not s.flagged for s in few))   # n < 30 — шешім жоқ

    def test_point_biserial_edge_cases(self) -> None:
        self.assertIsNone(T10.point_biserial([1, 1, 1], [0, 1, 2]))
        self.assertIsNone(T10.point_biserial([1], [1]))
        self.assertAlmostEqual(T10.point_biserial([0, 1], [0, 1]) or 0, 1.0)


class FakeRegradeConn:
    def __init__(self, rows: list[dict], done_today: int) -> None:
        self.rows, self.done_today, self.inserted = rows, done_today, []

    async def fetch(self, sql: str, *args: Any) -> list[dict]:
        return self.rows

    async def fetchval(self, sql: str, *args: Any) -> Any:
        if "date_trunc('day'" in sql:
            return self.done_today
        return 0

    async def execute(self, sql: str, *args: Any) -> str:
        self.inserted.append(args)
        return "INSERT 0 1"


class RegradeTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def rows(n: int) -> list[dict]:
        return [{"answer_id": f"a{i}", "question_id": "q1", "answer_text": "жауап", "grade_source": "hash",
                 "a": None, "s": 3, "format": "short_answer", "question_content": {}, "ecd_evidence": {},
                 "rubric_0_4": [], "reference_context": None} for i in range(n)]

    def test_sample_respects_rate_and_budget(self) -> None:
        rng = random.Random(1)
        self.assertEqual(len(T8.pick_sample(list(range(1000)), rate=0.03, budget=50, rng=rng)), 30)
        self.assertEqual(len(T8.pick_sample(list(range(5000)), rate=0.03, budget=50, rng=rng)), 50)
        self.assertEqual(T8.pick_sample(list(range(100)), rate=0.03, budget=0, rng=rng), [])
        self.assertEqual(len(T8.pick_sample([1], rate=0.03, budget=5, rng=rng)), 1)

    async def test_daily_cap_limits_paid_calls(self) -> None:
        conn = FakeRegradeConn(self.rows(5000), done_today=48)

        class Pool:
            @asynccontextmanager
            async def acquire(self):
                yield conn

        gateway = mock.Mock()
        gateway.complete = mock.AsyncMock(return_value=mock.Mock(parsed=GradeDecision(
            score=3, evidence_quotes=[], reason="ok"), model="m"))
        # 2026-12-08: paid T8 needs the explicit switch (enabled=True ↔ T8_REGRADE_ENABLED=1).
        report = await T8.run(Pool(), gateway, cap=50, dry_run=False, enabled=True, rng=random.Random(2))
        self.assertEqual((report.budget, report.sampled, report.regraded), (2, 2, 2))
        self.assertEqual(gateway.complete.await_count, 2)
        dry = await T8.run(Pool(), gateway, cap=50, dry_run=True, enabled=True)
        self.assertEqual((dry.sampled, dry.regraded), (2, 0))
        self.assertEqual(gateway.complete.await_count, 2)   # dry-run шақырмайды

    async def test_disabled_switch_wins_over_run(self) -> None:
        conn = FakeRegradeConn(self.rows(100), done_today=0)

        class Pool:
            @asynccontextmanager
            async def acquire(self):
                yield conn

        gateway = mock.Mock()
        gateway.complete = mock.AsyncMock()
        with mock.patch.dict("os.environ", {}, clear=True):   # T8_REGRADE_ENABLED unset → 0
            report = await T8.run(Pool(), gateway, dry_run=False)
        self.assertTrue(report.dry_run)
        self.assertFalse(report.enabled)
        self.assertEqual(gateway.complete.await_count, 0)
        self.assertEqual(conn.inserted, [])

    async def test_weekly_cap_binds_before_the_daily_one(self) -> None:
        class WeekConn(FakeRegradeConn):
            async def fetchval(self, sql: str, *args: Any) -> Any:
                return 13 if "interval '7 days'" in sql else 0

        conn = WeekConn(self.rows(5000), done_today=0)

        class Pool:
            @asynccontextmanager
            async def acquire(self):
                yield conn

        gateway = mock.Mock()
        gateway.complete = mock.AsyncMock(return_value=mock.Mock(parsed=GradeDecision(
            score=3, evidence_quotes=[], reason="ok"), model="m"))
        report = await T8.run(Pool(), gateway, cap=50, weekly=15, dry_run=False, enabled=True, rng=random.Random(3))
        self.assertEqual((report.budget, report.regraded), (2, 2))   # 15 − 13 this week, not 50 − 0 today

    def test_cap_comes_from_the_environment(self) -> None:
        with mock.patch.dict("os.environ", {T8.DAILY_CAP_ENV: "7", T8.WEEKLY_CAP_ENV: "3"}):
            self.assertEqual((T8.daily_cap(), T8.weekly_cap()), (7, 3))
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertEqual((T8.daily_cap(), T8.weekly_cap()), (50, 15))
            self.assertFalse(T8.regrade_enabled())
        with mock.patch.dict("os.environ", {T8.ENABLED_ENV: "1"}):
            self.assertTrue(T8.regrade_enabled())


class T10ScheduleTests(unittest.IsolatedAsyncioTestCase):
    """2026-12-08: weekly automated T10 (Sunday 02:00–06:00 UTC+5), idempotent via advisory lock + last run."""

    # 2026-12-12 22:00 UTC = Sunday 2026-12-13 03:00 in Kazakhstan (UTC+5).
    SUNDAY_3AM_KZ = __import__("datetime").datetime(2026, 12, 12, 22, 0, tzinfo=__import__("datetime").UTC)

    def test_due_only_in_the_sunday_window_once_a_week(self) -> None:
        from datetime import timedelta

        sunday = self.SUNDAY_3AM_KZ
        self.assertEqual(sunday.astimezone(T10.KZ_TZ).weekday(), 6)
        now = sunday + timedelta(days=1)                           # Monday 03:00 local
        self.assertTrue(T10.is_due(sunday, None))
        self.assertTrue(T10.is_due(sunday, sunday - timedelta(days=7)))
        self.assertFalse(T10.is_due(sunday, sunday - timedelta(hours=1)))       # already ran this window
        self.assertFalse(T10.is_due(sunday + timedelta(hours=4), None))         # 07:00: outside the window
        self.assertFalse(T10.is_due(now, now - timedelta(days=7)))              # Monday: wait for Sunday …
        self.assertTrue(T10.is_due(now, now - timedelta(days=8)))               # … unless a week was missed

    async def test_lock_and_last_run_make_it_idempotent(self) -> None:
        from datetime import timedelta

        sunday = self.SUNDAY_3AM_KZ

        class Conn:
            def __init__(self, locked: bool, last: Any) -> None:
                self.locked, self.last, self.executed = locked, last, []

            @asynccontextmanager
            async def transaction(self):
                yield

            async def fetchval(self, sql: str, *args: Any) -> Any:
                return self.locked if "advisory" in sql else self.last

            async def fetch(self, sql: str, *args: Any) -> list[dict]:
                return [{"session_id": f"s{i}", "question_id": q, "s": (4 if q == "easy" else i % 5)}
                        for i in range(40) for q in ("easy", "other")]

            async def execute(self, sql: str, *args: Any) -> str:
                self.executed.append(sql)
                return "OK"

        def pool(conn: Conn):
            class Pool:
                @asynccontextmanager
                async def acquire(self):
                    yield conn
            return Pool()

        busy = Conn(locked=False, last=None)                      # another replica is running it
        self.assertIsNone(await T10.run_scheduled(pool(busy), now=sunday))
        self.assertEqual(busy.executed, [])
        done = Conn(locked=True, last=sunday - timedelta(hours=2))  # restarted after this week's run
        self.assertIsNone(await T10.run_scheduled(pool(done), now=sunday))
        self.assertEqual(done.executed, [])
        fresh = Conn(locked=True, last=sunday - timedelta(days=7))
        stats = await T10.run_scheduled(pool(fresh), now=sunday)
        self.assertIsNotNone(stats)
        self.assertTrue(any("insert into examiner.item_stats" in sql for sql in fresh.executed))
        self.assertTrue(any("status = 'review'" in sql for sql in fresh.executed))   # p > 0.95 → review
        self.assertIn("easy", [s.question_id for s in stats if s.flagged])

    def test_switch(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertTrue(T10.scheduler_enabled())
        with mock.patch.dict("os.environ", {T10.SCHEDULER_ENV: "0"}):
            self.assertFalse(T10.scheduler_enabled())


if __name__ == "__main__":
    unittest.main()
