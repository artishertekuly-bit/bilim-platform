"""D104: ойындағы банк тапсырмасы емтихан жағына — exposure мен practice_answers (бағаға кірмейді)."""

from __future__ import annotations

import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

from app.examiner.session import practice
from app.examiner.session.practice import PracticeEntry

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / "supabase" / "migrations" / "20261201160000_examiner_practice_answers.sql"


class FakeConn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.evidence: list[tuple] = []
        self.topics = {"q1": "kz7.md#§3", "q2": "kz7.md#§4"}

    async def execute(self, sql, *args):
        if "student_evidence_events" in sql:   # D107: дәлелдер журналы бөлек тексеріледі
            self.evidence.append(args)
            return
        self.calls.append((sql, args))

    async def fetch(self, sql, *args):
        return [{"question_id": q, "topic_id": self.topics[q]} for q in args[0] if q in self.topics]

    @asynccontextmanager
    async def transaction(self):
        yield


class FakePool:
    def __init__(self) -> None:
        self.conn = FakeConn()

    @asynccontextmanager
    async def acquire(self):
        yield self.conn


class RecordPracticeTests(unittest.TestCase):
    def test_shown_goes_to_exposure_and_answers_to_practice(self) -> None:
        pool = FakePool()
        entries = [PracticeEntry("u1", "q1"),
                   PracticeEntry("u1", "q1", 1, {"option_id": "b"}, "ru", "room", "auction"),
                   PracticeEntry("u2", "q2", 0, {"order": ["s2", "s1"]}, "xx", None, "x" * 60)]
        self.assertEqual(asyncio.run(practice.record_practice(pool, entries)), (2, 1))
        (insert_sql, insert), (exposure_sql, exposure) = pool.conn.calls
        self.assertIn("examiner.practice_answers", insert_sql)
        self.assertEqual(insert[0], ["q1", "q2"])
        self.assertEqual(insert[4], ["ru", "kk"])                 # белгісіз тіл — kk
        self.assertEqual(insert[3], ["auction", "x" * practice.CONTEXT_KIND_CHARS])
        self.assertEqual([json.loads(a) for a in insert[5]], [{"option_id": "b"}, {"order": ["s2", "s1"]}])
        self.assertEqual(insert[6], [1, 0])
        self.assertIn("student_item_exposure", exposure_sql)
        self.assertEqual(exposure, (["u1"], ["q1"]))
        # D107: жауаптар дәлелдер журналына — source = game, салмағы 0.25, ресми бағаға жазылмайды.
        [args] = pool.conn.evidence
        self.assertEqual(args[1], ["kz7.md#§3", "kz7.md#§4"])
        self.assertEqual(args[3], ["game", "game"])
        self.assertEqual(args[4], [True, False])
        self.assertEqual(args[5], [0.25, 0.25])

    def test_nothing_to_write(self) -> None:
        pool = FakePool()
        self.assertEqual(asyncio.run(practice.record_practice(pool, [])), (0, 0))
        self.assertEqual(pool.conn.calls, [])

    def test_sql_never_touches_exam_grades(self) -> None:
        for sql in (practice.INSERT_PRACTICE, practice.UPSERT_EXPOSURE):
            self.assertNotIn("answer_log", sql)
            self.assertNotIn("session_results", sql)
            self.assertIn("where exists (select 1 from examiner.questions", sql)   # ескі ойын сұрағы өтпейді


class MigrationTests(unittest.TestCase):
    def test_table_and_grants(self) -> None:
        sql = MIGRATION.read_text(encoding="utf-8")
        self.assertIn("create table examiner.practice_answers", sql)
        self.assertIn("references examiner.questions (question_id)", sql)
        self.assertIn("grant select, insert on examiner.practice_answers to examiner_svc", sql)
        self.assertIn("revoke all on examiner.practice_answers from public, anon, authenticated", sql)
        self.assertNotIn("games_svc", sql.split("--")[0])


if __name__ == "__main__":
    unittest.main()
