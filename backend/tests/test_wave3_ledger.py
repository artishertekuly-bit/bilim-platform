"""D107, аудиттің 3-толқыны: дәлелдер журналы және тұйық оқу циклі.

Емтихандағы қате → журнал → тьютор өзі ұсынады → мұғалім аналитикасы; ойын тек журналға жазады, ресми P/F-ке тимейді.
Барлық тест — жадтағы жалған база, LLM де, нақты база да жоқ.
"""

from __future__ import annotations

import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest import mock

import asyncpg

from app import evidence as ev
from app import mastery_scale as ms
from app.examiner.session import analytics, practice
from app.examiner.session.analytics import ClassScope
from app.examiner.session.practice import PracticeEntry
from app.services import learning_analysis_context as lac

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "supabase" / "migrations" / "20261207100000_student_evidence_events.sql"
STUDENT, OTHER = "00000000-0000-0000-0000-0000000000a1", "00000000-0000-0000-0000-0000000000a2"
NODE, NODE2 = "kazakh6.md#§10", "kazakh6.md#§11"
NOW = datetime(2026, 12, 7, tzinfo=timezone.utc)


class LedgerConn:
    """Журналдың жадтағы нұсқасы: INSERT_SQL (unnest) жолдарын сақтайды, REMEDIATION/HEATMAP-ты Python-да есептейді."""

    def __init__(self, *, missing: bool = False) -> None:
        self.rows: list[dict[str, Any]] = []
        self.missing = missing
        self.sql: list[str] = []

    @asynccontextmanager
    async def transaction(self):
        yield

    async def execute(self, sql: str, *args: Any) -> None:
        self.sql.append(sql)
        if self.missing:
            raise asyncpg.UndefinedTableError("relation public.student_evidence_events does not exist")
        if "student_evidence_events" in sql and "unnest" in sql:
            keys = ("student_id", "node_id", "textbook_id", "source", "is_correct", "weight", "error_type",
                    "item_id", "session_id")
            for values in zip(*args):
                row = dict(zip(keys, values), created_at=NOW)
                once = (row["source"], row["session_id"], row["item_id"])
                if row["item_id"] and row["session_id"] and any(
                        (r["source"], r["session_id"], r["item_id"]) == once for r in self.rows):
                    continue   # бірегей индекс: on conflict do nothing
                self.rows.append(row)

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.sql.append(sql)
        if self.missing:
            raise asyncpg.UndefinedTableError("relation public.student_evidence_events does not exist")
        if sql.lstrip().startswith("/*") or "source in ('exam', 'game')" in sql:
            return self._remediation(*args)
        if "correct_rate" in sql:
            return self._heatmap(*args)
        raise AssertionError(f"unexpected fetch: {sql[:80]}")

    def _remediation(self, student_id: str, limit: int) -> list[dict[str, Any]]:
        by_node: dict[str, list[dict[str, Any]]] = {}
        for r in self.rows:
            if r["student_id"] == student_id and r["source"] in ("exam", "game"):
                by_node.setdefault(r["node_id"], []).append(r)
        out = []
        for node, rows in by_node.items():
            def net(source: str) -> float:
                return sum(-r["weight"] if r["is_correct"] else r["weight"] for r in rows if r["source"] == source)
            score = net("exam") + max(net("game"), -ev.GAME_CLEAR_CAP)   # REMEDIATION_SCORE
            if score > 0:
                wrong = [r for r in rows if not r["is_correct"]]
                out.append(dict(node_id=node, score=score, failures=len(wrong),
                                sources=sorted({r["source"] for r in wrong})))
        return sorted(out, key=lambda r: -r["score"])[:limit]

    def _heatmap(self, students: list[str], limit: int) -> list[dict[str, Any]]:
        by_node: dict[str, list[dict[str, Any]]] = {}
        for r in self.rows:
            if r["student_id"] in students:
                by_node.setdefault(r["node_id"], []).append(r)
        out = []
        for node, rows in by_node.items():
            total = sum(r["weight"] for r in rows)
            out.append(dict(node_id=node, textbook_id=node.split("#")[0], students=len({r["student_id"] for r in rows}),
                            events=len(rows), failures=sum(not r["is_correct"] for r in rows),
                            correct_rate=sum(r["weight"] for r in rows if r["is_correct"]) / total if total else None))
        return sorted(out, key=lambda r: (r["correct_rate"], -r["failures"]))[:limit]


def run(coro):
    return asyncio.run(coro)


class MasteryScaleTests(unittest.TestCase):
    def test_values_match_the_old_cutoffs(self) -> None:
        # 3.1: бір шкала, бірақ мәндер өзгермеді — бұрын әр модульде бөлек жазылған сандар.
        self.assertEqual(ms.LEVEL_THRESHOLDS, {1: 80, 2: 85, 3: 75, 4: 75})
        self.assertEqual((ms.TUTOR_EXPOSED_MAX, ms.TUTOR_MASTERED_MIN), (0.30, 0.75))
        self.assertEqual(ms.EVIDENCE_WEIGHTS, {"exam": 1.00, "tutor": 0.70, "game": 0.25})

    def test_bands_and_pass(self) -> None:
        cases = {None: "unknown", 0: "needs_immediate_review", 49.9: "needs_immediate_review", 50: "needs_review",
                 64.9: "needs_review", 65: "developing", 79.9: "developing", 80: "stable", 100: "stable"}
        for score, band in cases.items():
            self.assertEqual(ms.band_for(score), band, score)
        self.assertEqual([ms.passed(s) for s in (None, 69.9, 70, 95)], [False, False, True, True])

    def test_consumers_use_the_shared_scale(self) -> None:
        from app.examiner.session import composition
        from app.tutor import engine
        self.assertIs(composition.THRESHOLDS, ms.LEVEL_THRESHOLDS)
        self.assertEqual((engine.EXPOSED_MAX, engine.MASTERED_MIN), (ms.TUTOR_EXPOSED_MAX, ms.TUTOR_MASTERED_MIN))
        self.assertEqual(lac._score_band(64), "needs_review")


class EvidenceWriterTests(unittest.TestCase):
    def test_weights_and_textbook(self) -> None:
        e = ev.Evidence(STUDENT, NODE, "game", False)
        self.assertEqual((e.weight, e.textbook_id), (0.25, "kazakh6.md"))
        self.assertIsNone(ev.Evidence(STUDENT, "no-section", "exam", True).textbook_id)

    def test_record_and_dedupe_by_item(self) -> None:
        conn = LedgerConn()
        events = [ev.Evidence(STUDENT, NODE, "exam", False, "EXAM_WRONG", item_id="i1", session_id="s1"),
                  ev.Evidence(STUDENT, "", "exam", False)]   # § кілті жоқ — өткізіледі
        self.assertEqual(run(ev.record_evidence(conn, events)), 1)
        run(ev.record_evidence(conn, events))   # қайта жазу (retry) ештеңе қоспайды
        self.assertEqual(len(conn.rows), 1)
        self.assertEqual((conn.rows[0]["weight"], conn.rows[0]["error_type"]), (1.0, "EXAM_WRONG"))

    def test_missing_table_is_silent(self) -> None:
        # Көші-қон әлі қолданылмаған: бағалау да, тьютор да құламайды.
        conn = LedgerConn(missing=True)
        self.assertEqual(run(ev.record_evidence(conn, [ev.Evidence(STUDENT, NODE, "tutor", True)])), 0)
        self.assertFalse(run(ev.record_exam_session(conn, "s1")))
        self.assertEqual(run(ev.remediation_topics(conn, STUDENT)), [])

    def test_tutor_evidence_rules(self) -> None:
        kw = dict(student_id=STUDENT, node_id=NODE, item_id="m1", session_id="c1")
        wrong = ev.tutor_evidence(evidence_mode="PASSIVE_ASK", arg_depth="NONE", error_type="MISC", **kw)
        self.assertEqual((wrong.is_correct, wrong.error_type, wrong.weight), (False, "MISC", 0.7))
        claim = ev.tutor_evidence(evidence_mode="ACTIVE_CLAIM", arg_depth="FULL", error_type="NONE", **kw)
        self.assertTrue(claim.is_correct)
        self.assertIsNone(ev.tutor_evidence(evidence_mode="PASSIVE_ASK", arg_depth="NONE", error_type="NONE", **kw))
        self.assertIsNone(ev.tutor_evidence(evidence_mode="ACTIVE_CLAIM", arg_depth="NONE", error_type="NONE", **kw))
        self.assertIsNone(ev.tutor_evidence(**{**kw, "node_id": None}, evidence_mode="PASSIVE_ASK", arg_depth="NONE",
                                            error_type="GAP"))

    def test_exam_session_sql(self) -> None:
        sql = ev.EXAM_SESSION_SQL
        self.assertIn("i.tier <> 'X3'", sql)             # X3 — шығармашылық, § дәлелі емес
        self.assertIn("g.s >= 3", sql)
        self.assertIn("'exam'", sql)
        self.assertIn("1.0", sql)
        self.assertIn("'EXAM_WRONG'", sql)
        self.assertIn("examiner.effective_grades", sql)   # мұғалім түзеткен баға
        self.assertIn("on conflict do nothing", sql)

    def test_remediation_sql_window_and_sources(self) -> None:
        sql = ev.REMEDIATION_SQL
        self.assertIn("interval '14 days'", sql)
        self.assertIn("source in ('exam', 'game')", sql)   # тьютордың өз дәлелі өзіне қайта ұсынылмайды
        self.assertIn(f"having {ev.REMEDIATION_SCORE} > 0", sql)
        # games alone clear at most GAME_CLEAR_CAP (< 1.0 exam weight): a game never erases an exam failure
        self.assertIn(f"-{ev.GAME_CLEAR_CAP})", ev.REMEDIATION_SCORE)
        self.assertLess(ev.GAME_CLEAR_CAP, 1.0)


class GamePracticeTests(unittest.TestCase):
    class Pool:
        def __init__(self, conn) -> None:
            self.conn = conn

        @asynccontextmanager
        async def acquire(self):
            yield self.conn

    class Conn(LedgerConn):
        async def fetch(self, sql: str, *args: Any):
            self.sql.append(sql)
            return [{"question_id": "q1", "topic_id": NODE}]

        async def execute(self, sql: str, *args: Any) -> None:
            if "student_evidence_events" in sql:
                await super().execute(sql, *args)
            else:
                self.sql.append(sql)

    def test_game_answers_go_to_the_ledger_only(self) -> None:
        conn = self.Conn()
        run(practice.record_practice(self.Pool(conn), [PracticeEntry(STUDENT, "q1", 0, {"option_id": "b"}, "kk",
                                                                     "room1", "auction")]))
        [row] = conn.rows
        self.assertEqual((row["source"], row["weight"], row["is_correct"], row["error_type"], row["session_id"]),
                         ("game", 0.25, False, "GAME_WRONG", "room1"))
        # D3: ойын ресми бағаға (answer_log, session_results) ешқашан жазбайды.
        self.assertFalse(any("answer_log" in s or "session_results" in s for s in conn.sql))

    def test_shown_only_items_are_not_evidence(self) -> None:
        conn = self.Conn()
        run(practice.record_practice(self.Pool(conn), [PracticeEntry(STUDENT, "q1")]))
        self.assertEqual(conn.rows, [])


class TeacherAnalyticsTests(unittest.TestCase):
    def scope(self) -> ClassScope:
        return ClassScope(class_id="c1", subject_id="sub", subject_title="Тарих", students=[STUDENT, OTHER], books=[])

    def test_heatmap_weakest_first(self) -> None:
        conn = LedgerConn()
        run(ev.record_evidence(conn, [
            ev.Evidence(STUDENT, NODE, "exam", False, "EXAM_WRONG", "i1", "s1"),
            ev.Evidence(OTHER, NODE, "exam", False, "EXAM_WRONG", "i2", "s2"),
            ev.Evidence(STUDENT, NODE2, "exam", True, None, "i3", "s1"),
        ]))
        with mock.patch.object(analytics, "load_class", mock.AsyncMock(return_value=self.scope())):
            res = run(analytics.class_topic_heatmap(conn, "t1", "c1"))
        self.assertEqual([(t.node_id, t.students, t.failures, t.correct_rate) for t in res.topics],
                         [(NODE, 2, 2, 0.0), (NODE2, 1, 0, 1.0)])

    def test_heatmap_without_ledger_is_empty(self) -> None:
        with mock.patch.object(analytics, "load_class", mock.AsyncMock(return_value=self.scope())):
            res = run(analytics.class_topic_heatmap(LedgerConn(missing=True), "t1", "c1"))
        self.assertEqual(res.topics, [])

    def test_misconceptions_and_distractors(self) -> None:
        class Conn:
            async def fetch(self, sql: str, *args: Any):
                if "error_type" in sql:
                    return [dict(node_id=NODE, error_type="EXAM_WRONG", students=2, events=3, last_at=NOW,
                                 examples=["Хандық қашан құрылды?", None])]
                content = json.dumps({"stem": "Хандық қашан құрылды?",
                                      "options": [{"id": "a", "text": "1465"}, {"id": "b", "text": "1731"}]})
                return [dict(question_id="q1", topic_id=NODE, question_content=content, option_id="b", picks=4,
                             students=3)]

        with mock.patch.object(analytics, "load_class", mock.AsyncMock(return_value=self.scope())):
            mis = run(analytics.class_misconceptions(Conn(), "t1", "c1"))
            dis = run(analytics.class_top_distractors(Conn(), "t1", "c1"))
        self.assertEqual(mis.clusters[0].examples, ["Хандық қашан құрылды?"])
        self.assertEqual((dis.distractors[0].option_text, dis.distractors[0].picks), ("1731", 4))

    def test_analytics_sql_is_bounded(self) -> None:
        for sql in (analytics.HEATMAP_SQL, analytics.MISCONCEPTIONS_SQL):
            self.assertIn("interval '60 days'", sql)
            self.assertIn("student_id = any($1::uuid[])", sql)
            self.assertIn("limit $2", sql)
        self.assertIn("al.c = 0", analytics.DISTRACTORS_SQL)

    def test_routes_are_registered(self) -> None:
        from app.examiner.session.api import router
        paths = {r.path for r in router.routes}
        for name in ("heatmap", "misconceptions", "distractors"):
            self.assertIn(f"/teacher/classes/{{class_id}}/{name}", {p.split("/v1")[-1] for p in paths} | paths)


class ClosedLoopTests(unittest.TestCase):
    def test_exam_failure_reaches_tutor_and_teacher(self) -> None:
        conn = LedgerConn()
        # 1) Емтихан: § 10-дан екі тапсырма құлады, § 11-ден біреуі өтті.
        run(ev.record_evidence(conn, [
            ev.Evidence(STUDENT, NODE, "exam", False, "EXAM_WRONG", "i1", "s1"),
            ev.Evidence(STUDENT, NODE, "exam", False, "EXAM_WRONG", "i2", "s1"),
            ev.Evidence(STUDENT, NODE2, "exam", True, None, "i3", "s1"),
        ]))
        # 2) Тьютор журналдан әлсіз §-ты өзі табады.
        topics = run(ev.remediation_topics(conn, STUDENT))
        self.assertEqual([(t.node_id, t.failures, t.sources) for t in topics], [(NODE, 2, ("exam",))])
        # 3) Ойындағы дұрыс жауаптар (0.25) екі емтихан қатесін (2.00) жаппайды: тақырып әлі ұсынылады.
        run(ev.record_evidence(conn, [ev.Evidence(STUDENT, NODE, "game", True, session_id="r1")] * 4))
        self.assertEqual([t.node_id for t in run(ev.remediation_topics(conn, STUDENT))], [NODE])
        # 4) Тьютордың өз дәлелі (0.70) ұсынысты өзгертпейді — ол тек емтихан мен ойынды оқиды.
        run(ev.record_evidence(conn, [ev.Evidence(STUDENT, NODE, "tutor", True, item_id="m1", session_id="c1")]))
        self.assertEqual([t.node_id for t in run(ev.remediation_topics(conn, STUDENT))], [NODE])
        # 5) Мұғалімнің жылу картасында § 10 ең әлсіз.
        scope = ClassScope(class_id="c1", subject_id="sub", subject_title="", students=[STUDENT], books=[])
        with mock.patch.object(analytics, "load_class", mock.AsyncMock(return_value=scope)):
            heat = run(analytics.class_topic_heatmap(conn, "t1", "c1"))
        self.assertEqual(heat.topics[0].node_id, NODE)
        # 6) Ойын ресми P/F-ке ешқашан тимейді.
        for sql in (practice.INSERT_PRACTICE, practice.UPSERT_EXPOSURE, ev.INSERT_SQL):
            self.assertNotIn("session_results", sql)
            self.assertNotIn("answer_log", sql)


class MigrationTests(unittest.TestCase):
    def test_ledger_table(self) -> None:
        sql = MIGRATION.read_text(encoding="utf-8")
        self.assertIn("create table if not exists public.student_evidence_events", sql)
        self.assertIn("check (source in ('tutor', 'exam', 'game'))", sql)
        self.assertIn("(source, session_id, item_id)", sql)
        self.assertIn("enable row level security", sql)
        self.assertIn("revoke all on public.student_evidence_events from public, anon, authenticated", sql)
        self.assertIn("array['tutor_svc', 'examiner_svc']", sql)
        self.assertNotIn("games_svc", sql)
        self.assertNotIn("drop ", sql.lower())


if __name__ == "__main__":
    unittest.main()
