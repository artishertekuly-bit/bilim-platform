"""Аудиттің математикалық түзетулері (2026-12-07): ойынның тазарту шегі, Т10-дағы 4-деңгейдің `r`-і, PRIOR_MASTERY масштабы.

Remediation өрнегі мен PRIOR_MASTERY сұрауы жадтағы SQLite-та орындалады (Postgres-тің `greatest` → `max`,
`$N::type` → `?N`): бұл Python-дағы көшірме емес, өндірістегі SQL-дің өзі. LLM де, нақты база да жоқ.
"""

from __future__ import annotations

import asyncio
import re
import sqlite3
import unittest

from app import evidence as ev
from app.examiner.bank import item_stats as T10
from app.examiner.session import review
from app.examiner.session.scoring import GradedItem, level_score

NODE, NODE2 = "kazakh6.md#§10", "kazakh6.md#§11"


def remediation_scores(events: list[tuple[str, str, bool]]) -> dict[str, float]:
    """events: (node_id, source, is_correct) → {node_id: score} тек score > 0 (HAVING) үшін."""
    db = sqlite3.connect(":memory:")
    db.execute("create table e (node_id text, source text, is_correct integer, weight real)")
    db.executemany("insert into e values (?, ?, ?, ?)",
                   [(node, source, int(ok), ev.EVIDENCE_WEIGHTS[source]) for node, source, ok in events])
    expr = ev.REMEDIATION_SCORE.replace("greatest(", "max(")
    return dict(db.execute(f"select node_id, {expr} from e group by node_id having {expr} > 0"))


class GameClearingCapTests(unittest.TestCase):
    def test_games_never_erase_an_exam_error(self) -> None:
        for correct_games in (4, 8, 12):   # шикі ойын үлесі −1.0 … −3.0
            events = [(NODE, "exam", False)] + [(NODE, "game", True)] * correct_games
            self.assertEqual(remediation_scores(events), {NODE: 0.25}, correct_games)

    def test_without_cap_four_games_would_have_cleared_it(self) -> None:
        raw = 1.0 - 4 * ev.EVIDENCE_WEIGHTS["game"]
        self.assertEqual(raw, 0.0)   # бұрынғы формула: тақырып тізімнен түсетін

    def test_game_errors_stay_uncapped(self) -> None:
        events = [(NODE, "game", False)] * 6 + [(NODE2, "game", False), (NODE2, "game", True)]
        self.assertEqual(remediation_scores(events), {NODE: 1.5})   # 6 × 0.25; § 11: 0 — ұсынылмайды

    def test_exam_only_and_game_only_have_no_null(self) -> None:
        self.assertEqual(remediation_scores([(NODE, "exam", False)]), {NODE: 1.0})
        self.assertEqual(remediation_scores([(NODE, "game", False)] * 2), {NODE: 0.5})
        self.assertEqual(remediation_scores([(NODE, "game", True)] * 3), {})

    def test_exam_correct_answers_still_clear_exam_errors(self) -> None:
        self.assertEqual(remediation_scores([(NODE, "exam", False), (NODE, "exam", True)]), {})

    def test_sql_keeps_the_flat_14_day_window(self) -> None:
        sql = ev.REMEDIATION_SQL
        self.assertIn("interval '14 days'", sql)
        self.assertIn(f"having {ev.REMEDIATION_SCORE} > 0", sql)
        self.assertIn("coalesce(sum(", ev.REMEDIATION_SCORE)
        self.assertNotIn("exp(", sql)


class Level4ItemStatsTests(unittest.TestCase):
    def level4_rows(self) -> list[tuple[str, str, int]]:
        # 40 сессия × 3 тапсырма (4-деңгей: кейс + 2 басымдық). «case» қалған екеуімен мүлде байланыссыз.
        rows = []
        for i in range(40):
            rows += [(f"s{i}", "case", 4 if i % 3 else 0), (f"s{i}", "prio1", 4 if i % 2 else 1),
                     (f"s{i}", "prio2", 3 if i % 2 else 0)]
        return rows

    def test_level4_computes_p_but_skips_r_and_flags_nothing(self) -> None:
        stats = {s.question_id: s for s in T10.item_statistics(self.level4_rows())}
        case = stats["case"]
        self.assertEqual((case.n, case.n_r), (40, 0))
        self.assertAlmostEqual(case.p, round(26 / 40, 4))
        self.assertIsNone(case.r)
        self.assertFalse(case.flagged)
        self.assertIsNone(case.reason)
        self.assertTrue(all(s.r is None and not s.flagged for s in stats.values()))

    def test_same_item_with_a_lower_rest_minimum_would_be_flagged(self) -> None:
        # Бұрынғы ереже (қалған ≥ 1): шулы r < 0.15 → жалған «ажыратпайды» белгісі.
        case = {s.question_id: s for s in T10.item_statistics(self.level4_rows(), min_rest=1)}["case"]
        self.assertIsNotNone(case.r)
        self.assertLess(case.r or 0, T10.R_MIN)
        self.assertTrue(case.flagged)

    def test_r_none_is_not_poor_discrimination(self) -> None:
        self.assertIsNone(T10.flag_reason(40, 0.5, None))
        self.assertIsNone(T10.flag_reason(40, 0.5, 0.05, n_r=10))       # r бар, бірақ жұп < MIN_N
        self.assertIn("r < 0.15", T10.flag_reason(40, 0.5, 0.05, n_r=30) or "")
        self.assertIn("p > 0.95", T10.flag_reason(40, 0.99, None) or "")  # p белгісі r-ге тәуелсіз

    def test_long_sessions_still_get_r(self) -> None:
        rows = []
        for i in range(40):
            strong = i % 2 == 0
            rows += [(f"s{i}", "good", 4 if strong else 0)]
            rows += [(f"s{i}", f"o{k}", 4 if strong else 1) for k in range(4)]   # қалған 4 тапсырма
        good = {s.question_id: s for s in T10.item_statistics(rows)}["good"]
        self.assertEqual(good.n_r, 40)
        self.assertGreater(good.r or 0, 0.9)
        self.assertFalse(good.flagged)


class SqliteConn:
    """PRIOR_MASTERY-ді өзгертпей орындайды: `examiner` схемасы — тіркелген жадтағы база."""

    def __init__(self) -> None:
        self.db = sqlite3.connect(":memory:")
        self.db.execute("attach ':memory:' as examiner")
        self.db.execute("create table examiner.sessions (session_id text, student_id text, subject_id text, "
                        "scope_type text not null, scope_id text not null, level integer, status text)")
        self.db.execute("create table examiner.session_results (session_id text, p real)")

    def add(self, session_id: str, scope_type: str, scope_id: str, *, p: float | None = None,
            status: str = "completed", level: int = 1, student: str = "st1", subject: str = "sub1") -> None:
        self.db.execute("insert into examiner.sessions values (?, ?, ?, ?, ?, ?, ?)",
                        (session_id, student, subject, scope_type, scope_id, level, status))
        if p is not None:
            self.db.execute("insert into examiner.session_results values (?, ?)", (session_id, p))

    async def fetchval(self, sql: str, *args):
        return bool(self.db.execute(re.sub(r"\$(\d+)::\w+", r"?\1", sql), args).fetchone()[0])


def prior(conn: SqliteConn, session_id: str, *, level: int = 1) -> bool:
    return asyncio.run(review.prior_mastery(conn, "st1", "sub1", level, session_id))


class PriorMasteryScopeTests(unittest.TestCase):
    def test_topic_pass_does_not_confirm_a_subject_exam(self) -> None:
        conn = SqliteConn()
        conn.add("t1", "topic", "kazakh6.md#§10", p=100)
        conn.add("cur", "subject", "sub1", status="active")
        self.assertFalse(prior(conn, "cur"))

    def test_chapter_pass_does_not_confirm_a_subject_exam(self) -> None:
        conn = SqliteConn()
        conn.add("c1", "chapter", "kazakh6.md#ch2", p=95)
        conn.add("cur", "subject", "sub1", status="active")
        self.assertFalse(prior(conn, "cur"))

    def test_same_scope_pass_confirms(self) -> None:
        conn = SqliteConn()
        conn.add("s1", "subject", "sub1", p=86)
        conn.add("cur", "subject", "sub1", status="active")
        self.assertTrue(prior(conn, "cur"))
        conn.add("a1", "topic", "kazakh6.md#§10", p=90, status="abandoned")
        conn.add("cur2", "topic", "kazakh6.md#§10", status="active")
        self.assertTrue(prior(conn, "cur2"))   # тасталған сессия да (D107) — сол §

    def test_other_topic_level_or_low_score_does_not_confirm(self) -> None:
        conn = SqliteConn()
        conn.add("t1", "topic", "kazakh6.md#§11", p=100)
        conn.add("t2", "topic", "kazakh6.md#§10", p=79)                 # шектен төмен
        conn.add("t3", "topic", "kazakh6.md#§10", p=100, level=2)       # басқа деңгей
        conn.add("cur", "topic", "kazakh6.md#§10", status="active")
        self.assertFalse(prior(conn, "cur"))

    def test_current_session_never_confirms_itself(self) -> None:
        conn = SqliteConn()
        conn.add("cur", "subject", "sub1", p=100)
        self.assertFalse(prior(conn, "cur"))

    def test_first_attempt_at_100_percent_waits_for_confirmation(self) -> None:
        # Формула өзгермеді: 15 тапсырма 100% → p_low 79.6 < 80, «меңгерілді» тек екінші сессиямен.
        first = level_score(1, [GradedItem("X1", "mcq", None, 4)] * 15, x3_available=False)
        self.assertEqual((first.p, first.mastered), (100.0, False))
        self.assertAlmostEqual(first.p_low or 0, 79.61, places=2)
        second = level_score(1, [GradedItem("X1", "mcq", None, 4)] * 15, x3_available=False, prior_mastered=True)
        self.assertTrue(second.mastered)


if __name__ == "__main__":
    unittest.main()
