"""D107 (аудиттің 1-толқыны): емтихан нәтижесін жасанды көтеруге қарсы ережелер және оқулыққа дұрыс жазу.

- деңгейлік емтиханда түсіндірме тек сессия жабылғанда;
- тасталған сессия (кемінде бір жауап) нәтижемен жабылады: жауапсыз тапсырма — 0;
- сессияның оқулығы — тапсырмаларының көпшілігінікі;
- Фейнман жауабының `min_words` шегін код тексереді (ЖИ шақырылмайды);
- X3 ойын колодасында 15%.
"""

from __future__ import annotations

import random
import unittest
import uuid
from contextlib import asynccontextmanager
from typing import Any
from unittest import mock

from app.examiner.session import service as S
from app.examiner.session import tasks as T
from app.examiner.session.dto import AnswerRequest, ExamSession
from app.examiner.session.errors import ExaminerError
from app.examiner.session.grading import feynman_too_short, word_count
from app.examiner.session.review import recompute_session_result
from app.examiner.session.scoring import ABANDONED_REASON, GradedItem, abandoned_level_score
from app.examiner.session.service import ExaminerService, explanation_visible

STUDENT = str(uuid.uuid4())
SESSION = str(uuid.uuid4())
ITEM = str(uuid.uuid4())


class FakeConn:
    """fetchrow/fetch нәтижесі SQL-дағы кілт сөз бойынша; execute жазылады."""

    def __init__(self, rows: list[dict] | None = None, row: dict | None = None) -> None:
        self.rows = rows or []
        self.row = row
        self.executed: list[tuple[str, tuple]] = []

    @asynccontextmanager
    async def transaction(self):
        yield

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        return self.row

    async def fetch(self, sql: str, *args: Any) -> list[dict]:
        return self.rows

    async def fetchval(self, sql: str, *args: Any) -> Any:
        return None

    async def execute(self, sql: str, *args: Any) -> str:
        self.executed.append((sql, args))
        return "UPDATE 1"


def pool_of(conn: FakeConn) -> Any:
    class Pool:
        @asynccontextmanager
        async def acquire(self):
            yield conn

    return Pool()


def level2_rows(answered: int, *, pending: int = 0) -> list[dict]:
    """10 тапсырма: алғашқы `answered`-і 4 балл, келесі `pending`-і жауап берілген, бағасы әлі жоқ."""
    rows = []
    for index in range(10):
        if index < answered:
            rows.append({"tier": "X1", "format": "sequence", "block": None, "s": 4, "grade_status": "final",
                         "answered": True})
        elif index < answered + pending:
            rows.append({"tier": "X2", "format": "true_false_fix", "block": None, "s": None, "grade_status": "pending",
                         "answered": True})
        else:
            rows.append({"tier": "X2", "format": "error_step", "block": None, "s": None, "grade_status": None,
                         "answered": False})
    return rows


class ExplanationVisibilityTests(unittest.IsolatedAsyncioTestCase):
    def test_level_exam_hides_explanations_until_it_closes(self) -> None:
        self.assertFalse(explanation_visible({"status": "active", "composition": {}}))
        self.assertTrue(explanation_visible({"status": "completed", "composition": {}}))
        self.assertTrue(explanation_visible({"status": "abandoned", "composition": {}}))
        self.assertTrue(explanation_visible({"status": "active", "composition": {"mode": "mixed"}}))  # D97: жаттығу

    async def test_endpoint_rejects_an_active_level_session(self) -> None:
        conn = FakeConn(row={"status": "ready", "text": "Түсіндірме."})
        svc = ExaminerService(pool_of(conn), gateway=mock.Mock())  # type: ignore[arg-type]
        svc._session_row = mock.AsyncMock(return_value={"status": "active", "composition": {}})  # type: ignore
        with self.assertRaises(ExaminerError) as err:
            await svc.explanation(STUDENT, SESSION, ITEM)
        self.assertEqual((err.exception.status, err.exception.code), (403, "EXPLANATION_AFTER_EXAM"))
        svc._session_row = mock.AsyncMock(return_value={"status": "completed", "composition": {}})  # type: ignore
        status, body = await svc.explanation(STUDENT, SESSION, ITEM)
        self.assertEqual((status, body.text), (200, "Түсіндірме."))


class AbandonedScoringTests(unittest.IsolatedAsyncioTestCase):
    def test_unanswered_items_count_as_zero(self) -> None:
        items = [GradedItem(r["tier"], r["format"], r["block"], r["s"]) for r in level2_rows(4)]
        score = abandoned_level_score(2, items + [GradedItem("X3", "sequence", None, None)])
        self.assertEqual((score.score, score.max, score.p), (16, 40, 40.0))   # X3 есептелмейді
        self.assertFalse(score.mastered)
        self.assertEqual((score.x3_status, score.x3_reason), ("not_eligible", ABANDONED_REASON))

    def test_good_start_then_abandon_cannot_beat_finishing(self) -> None:
        """Нашар басталған сессияны тастау енді пайдасыз: 3 дұрыс + тастау = 30%, бұрын мүлде есептелмейтін."""
        items = [GradedItem(r["tier"], r["format"], r["block"], r["s"]) for r in level2_rows(3)]
        self.assertEqual(abandoned_level_score(2, items).p, 30.0)

    async def test_abandon_writes_a_result_when_something_was_answered(self) -> None:
        conn = FakeConn(rows=level2_rows(4, pending=1), row={"level": 2, "composition": {}})
        await ExaminerService._score_abandoned(conn, SESSION)
        [(sql, args)] = [e for e in conn.executed if "session_results" in e[0]]
        self.assertIn("on conflict (session_id) do nothing", sql)
        self.assertEqual(args[1], 40.0)            # p: 16 / 40
        self.assertFalse(args[5])                  # is_final: бағасы күтілетін тапсырма бар

    async def test_no_answer_or_mixed_session_writes_nothing(self) -> None:
        empty = FakeConn(rows=level2_rows(0), row={"level": 2, "composition": {}})
        await ExaminerService._score_abandoned(empty, SESSION)
        self.assertEqual(empty.executed, [])
        mixed = FakeConn(rows=level2_rows(5), row={"level": 1, "composition": {"mode": "mixed"}})
        await ExaminerService._score_abandoned(mixed, SESSION)
        self.assertEqual(mixed.executed, [])

    async def test_teacher_override_recomputes_an_abandoned_session(self) -> None:
        rows = [{k: v for k, v in r.items() if k in ("tier", "format", "block", "s")} | {"is_final": True}
                for r in level2_rows(5)]
        conn = FakeConn(rows=rows, row={"status": "abandoned", "level": 2})
        await recompute_session_result(conn, SESSION)
        [(sql, args)] = [e for e in conn.executed if "update examiner.session_results" in e[0]]
        self.assertEqual(args[1], 50.0)

    def test_profiles_and_view_count_abandoned_results(self) -> None:
        self.assertEqual(S.SCORED_STATUSES, "('completed', 'abandoned')")
        with open("../supabase/migrations/20261202200000_examiner_abandoned_results.sql", encoding="utf-8") as fh:
            migration = fh.read()
        self.assertIn("where s.status in ('completed', 'abandoned')", migration)


class ModalTextbookTests(unittest.IsolatedAsyncioTestCase):
    async def test_initial_items_set_the_modal_textbook(self) -> None:
        conn = FakeConn()
        svc = ExaminerService(pool_of(conn), gateway=mock.Mock())  # type: ignore[arg-type]
        await svc._add_items(conn, STUDENT, SESSION, [("X1", None, str(uuid.uuid4()))], 1)
        self.assertTrue(any(sql is S.MODAL_BOOK for sql, _ in conn.executed))
        x3 = FakeConn()
        await svc._add_items(x3, STUDENT, SESSION, [("X3", None, str(uuid.uuid4()))], 11)
        self.assertFalse(any(sql is S.MODAL_BOOK for sql, _ in x3.executed))   # X3 оқулықты өзгертпейді

    def test_modal_query_takes_the_majority_book_of_x1_x2(self) -> None:
        sql = S.MODAL_BOOK
        self.assertIn("split_part(q.topic_id, '#', 1)", sql)
        self.assertIn("i.tier <> 'X3'", sql)
        self.assertIn("order by n desc", sql)


class FeynmanLengthTests(unittest.IsolatedAsyncioTestCase):
    def test_word_count_gate(self) -> None:
        content = {"min_words": 40}
        self.assertEqual(word_count("Жеке меншік — бір адамға тиесілі зат."), 6)
        self.assertTrue(feynman_too_short(content, "сөз " * 33))
        self.assertFalse(feynman_too_short(content, "сөз " * 40))
        self.assertFalse(feynman_too_short({}, "қысқа"))

    async def test_short_answer_is_rejected_before_any_llm_call(self) -> None:
        conn = FakeConn()
        svc = ExaminerService(pool_of(conn), gateway=mock.Mock())  # type: ignore[arg-type]
        item = dict(item_id=ITEM, state="open", tier="X2", block="D", position=10, served_at=None, deadline_at=None,
                    question_id="q1", format="feynman", question_content={"stem": "?", "min_words": 40},
                    ecd_evidence={"code_check_target": {}}, rubric_0_4=[], socratic_checkpoints=None,
                    reference_context=None, explanation=None)
        svc._replay = mock.AsyncMock(return_value=None)  # type: ignore[method-assign]
        svc._session_row = mock.AsyncMock(return_value={"status": "active", "composition": {}})  # type: ignore
        svc._fetch_open_current_item = mock.AsyncMock(return_value=item)  # type: ignore[method-assign]
        with mock.patch.object(S, "grade_text_answer", new=mock.AsyncMock()) as grader, \
                mock.patch.object(S, "moderate_text", new=mock.AsyncMock()) as moderation:
            with self.assertRaises(ExaminerError) as err:
                await svc.answer(STUDENT, SESSION, ITEM, AnswerRequest(client_request_id=uuid.uuid4(),
                                                                         answer={"text": "сөз " * 33}))
        self.assertEqual(err.exception.status, 400)
        self.assertEqual(err.exception.message, S.FEYNMAN_TOO_SHORT)
        grader.assert_not_called()
        moderation.assert_not_called()


class GameX3QuotaTests(unittest.TestCase):
    def test_game_decks_keep_a_15_percent_x3_share(self) -> None:
        self.assertEqual(T.DEFAULT_TIER_WEIGHTS["X3"], 0.15)
        for count in (20, 40):
            plan = T.plan_mix(count, list(T.GAME_FORMATS), random.Random(count))
            x3 = sum(n for (_, _, tier), n in plan.items() if tier == "X3")
            self.assertAlmostEqual(x3 / count, 0.15, delta=0.05)


if __name__ == "__main__":
    unittest.main()
