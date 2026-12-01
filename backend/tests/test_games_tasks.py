"""D104: ойындағы емтихан форматтары — сәйкестендіру, реттілік, қате қадам, дұрыс/бұрыс, басымдық.

Тексерілетіні: кілт клиентке бармайды, жауапты емтиханның код тексерушісі бағалайды, пішіні қате — 422, нәтиже
ашылғанда шешімі көрсетіледі, тест үшін бұрынғы жол өзгермейді, ойындардың ережесі (50/50, екінші мүмкіндік,
«Сенемін — Сенбеймін» теңгерімі) жаңа форматта да дұрыс.
"""

from __future__ import annotations

import json
import unittest
import uuid

from app.games.dto import ActionRequest
from app.games.engines import auction, conquest, escape_room, fact_check, task_formats
from app.games.engines.base import GameRuleError, Question, ask, public_question, take_answer
from app.games.provider import DeckItem, task_question
from app.games.tasks import grade_task, solution
from tests.test_games_engines import NOW, assert_no_secrets, ctx, players, run

MATCHING = ({"stem": "Сәйкестендір", "left": [{"id": "l1", "text": "Абылай"}, {"id": "l2", "text": "Кенесары"}],
             "right": [{"id": "r1", "text": "1771"}, {"id": "r2", "text": "1847"}]},
            {"pairs": [{"left_id": "l1", "right_id": "r1"}, {"left_id": "l2", "right_id": "r2"}]})
SEQUENCE = ({"stem": "Ретімен орналастыр", "steps": [{"id": "s1", "text": "Б"}, {"id": "s2", "text": "А"},
                                                     {"id": "s3", "text": "В"}]},
            {"order": ["s2", "s1", "s3"]})
ERROR = ({"stem": "Қате қадамды тап", "steps": [{"id": "e1", "text": "1"}, {"id": "e2", "text": "2"}]},
         {"step_id": "e2", "correction": "дұрысы"})
TRUE_FALSE = ({"stem": "Тұжырымды тексер", "statement": "Абылай 1711 жылы туған."},
              {"is_true": True, "correction": ""})
FALSE_STATEMENT = ({"stem": "Тұжырымды тексер", "statement": "Абылай 1811 жылы туған."},
                   {"is_true": False, "correction": "1711 жылы"})
PRIORITY = ({"stem": "Басымдық", "scenario": "Жағдай", "options": [{"id": "p1", "text": "а"}, {"id": "p2", "text": "б"},
                                                                    {"id": "p3", "text": "в"}]},
            {"accepted_rankings": [["p2", "p1", "p3"]], "reference_justification": "себебі"})


def task(fmt: str, pair, qid: str | None = None, level: int = 2) -> Question:
    content, key = pair
    return Question(qid or str(uuid.uuid4()), "t1", "§1", 2, content["stem"], (), "", fmt,
                    truth=key.get("is_true") if fmt == "true_false_fix" else None, content=content, key=key,
                    level=level)


class TaskSource:
    """Колода: алдымен берілген тапсырмалар, сосын тест."""

    def __init__(self, items: list[Question]) -> None:
        options = ({"id": "a", "text": "A"}, {"id": "b", "text": "B"})
        self.items = list(items) + [Question(f"mcq{i}", "t1", "§1", 1, f"Сұрақ {i}?", options, "a")
                                    for i in range(20)]

    async def take(self, *, topic_ids, difficulty, viewers, exclude):
        for item in self.items:
            if item.question_id not in exclude:
                return item
        return None


class GradingTests(unittest.TestCase):
    def test_every_code_format_is_graded_by_the_exam_checker(self) -> None:
        cases = [("matching", MATCHING, {"pairs": MATCHING[1]["pairs"]},
                  {"pairs": [{"left_id": "l1", "right_id": "r2"}, {"left_id": "l2", "right_id": "r1"}]}),
                 ("sequence", SEQUENCE, {"order": ["s2", "s1", "s3"]}, {"order": ["s1", "s2", "s3"]}),
                 ("error_step", ERROR, {"step_id": "e2"}, {"step_id": "e1"}),
                 ("true_false_fix", TRUE_FALSE, {"verdict": True}, {"verdict": False}),
                 ("priority", PRIORITY, {"ranking": ["p2", "p1", "p3"]}, {"ranking": ["p1", "p2", "p3"]})]
        for fmt, (content, key), right, wrong in cases:
            self.assertTrue(grade_task(fmt, content, key, right), fmt)
            self.assertFalse(grade_task(fmt, content, key, wrong), fmt)
            self.assertIsNotNone(solution(fmt, key))

    def test_bad_shape_is_422(self) -> None:
        question = ask(task("sequence", SEQUENCE), to=["u0"], now=NOW, seconds=20, rng=ctx().rng)
        for action in ({"type": "answer"}, {"type": "answer", "answer": {"order": ["s1"]}},
                       {"type": "answer", "answer": {"pairs": []}}, {"type": "answer", "option": "a"}):
            with self.assertRaises(GameRuleError) as err:
                take_answer(question, action)
            self.assertEqual(err.exception.status, 422)

    def test_dto_accepts_only_known_answer_fields(self) -> None:
        req = ActionRequest(client_request_id=uuid.uuid4(), type="answer",
                            answer={"pairs": [{"left_id": "l1", "right_id": "r1"}]})
        self.assertEqual(req.payload(), {"type": "answer", "answer": {"pairs": [{"left_id": "l1", "right_id": "r1"}]}})
        with self.assertRaises(ValueError):
            ActionRequest(client_request_id=uuid.uuid4(), type="answer", answer={"order": ["s1"], "hack": 1})


class ProjectionTests(unittest.TestCase):
    def test_task_view_has_content_but_no_key(self) -> None:
        question = ask(task("matching", MATCHING), to=["u0"], now=NOW, seconds=20, rng=ctx().rng)
        view = public_question(question)
        self.assertEqual((view["format"], view["options"]), ("matching", []))
        self.assertEqual(view["content"]["left"][0]["text"], "Абылай")
        text = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("pairs", text)
        self.assertNotIn("answer_key", text)
        assert_no_secrets(self, {"question": view})
        self.assertGreater(question["deadline"], ask(task("true_false_fix", TRUE_FALSE), to=["u0"], now=NOW,
                                                     seconds=20, rng=ctx().rng)["deadline"])   # ұзағырақ уақыт

    def test_mcq_path_is_unchanged(self) -> None:
        mcq = Question("q", "t1", "§1", 1, "Сұрақ?", ({"id": "a", "text": "A"}, {"id": "b", "text": "B"}), "a")
        question = ask(mcq, to=["u0"], now=NOW, seconds=20, rng=ctx().rng)
        self.assertEqual((question["format"], question["correct"]), ("mcq", "a"))
        self.assertEqual(take_answer(question, {"option": "a"}), ({"option_id": "a"}, True))
        self.assertEqual(take_answer(question, {"answer": {"option_id": "b"}}), ({"option_id": "b"}, False))


class EngineTests(unittest.TestCase):
    def test_auction_scores_a_matching_task_and_reveals_the_solution(self) -> None:
        source = TaskSource([task("matching", MATCHING, "m1")])
        state = run(auction.start(players(1), ["t1"], ["§1"], auction.settings({}), ctx(source))).state
        state = run(auction.act(state, "u0", {"type": "bet", "amount": 200}, ctx(source))).state
        self.assertEqual(auction.public_view(state)["question"]["format"], "matching")
        out = run(auction.act(state, "u0", {"type": "answer", "answer": {"pairs": MATCHING[1]["pairs"]}},
                              ctx(source)))
        last = out.state["last"]
        self.assertEqual((last["players"][0]["ok"], last["players"][0]["delta"]), (True, 200))
        self.assertEqual((last["right_option"], last["format"]), (None, "matching"))
        self.assertEqual(last["solution"], {"pairs": MATCHING[1]["pairs"]})
        logged = next(e for e in out.log if e.correct is not None)
        self.assertEqual((logged.option, logged.answer), (None, {"pairs": MATCHING[1]["pairs"]}))

    def test_conquest_fifty_is_mcq_only_and_second_chance_retries_a_task(self) -> None:
        source = TaskSource([task("sequence", SEQUENCE, "s1")])
        c = ctx(source)
        state = run(conquest.start(players(3), ["t1"], ["§1"], conquest.settings({"size": 5}), c)).state
        uid = state["players"][state["turn"]]["id"]
        cell = sorted(conquest.allowed_cells(state, uid))[0]
        state = run(conquest.act(state, uid, {"type": "pick", "cell": cell}, c)).state
        state["stats"][uid]["cards"] = ["fifty", "second"]
        with self.assertRaises(GameRuleError) as err:
            run(conquest.act(state, uid, {"type": "card", "card": "fifty"}, c))
        self.assertEqual(err.exception.code, "CARD_UNAVAILABLE")
        state = run(conquest.act(state, uid, {"type": "card", "card": "second"}, c)).state
        state = run(conquest.act(state, uid, {"type": "answer", "answer": {"order": ["s1", "s2", "s3"]}}, c)).state
        self.assertTrue(state["last"]["second_chance"])
        state = run(conquest.act(state, uid, {"type": "answer", "answer": {"order": ["s2", "s1", "s3"]}}, c)).state
        self.assertEqual((state["last"]["ok"], state["cells"][cell]["owner"]), (True, uid))

    def test_escape_room_opens_a_lock_with_an_error_step_task(self) -> None:
        source = TaskSource([task("error_step", ERROR, "e1")])
        c = ctx(source)
        state = run(escape_room.start(players(1), ["t1"], ["§1"], escape_room.settings({}), c)).state
        challenge = escape_room.private_view(state, "u0")["challenge"]
        self.assertEqual((challenge["format"], challenge["content"]["steps"][0]["id"]), ("error_step", "e1"))
        state = run(escape_room.act(state, "u0", {"type": "answer", "answer": {"step_id": "e2"}}, c)).state
        self.assertEqual(state["runs"]["u0"]["solved"], 1)

    def test_fact_check_uses_bank_true_false_without_fix_options(self) -> None:
        source = TaskSource([task("true_false_fix", FALSE_STATEMENT, "f1")])
        c = ctx(source)
        state = run(fact_check.start(players(1), ["t1"], ["§1"], fact_check.settings({"rounds": 6}), c)).state
        statement = fact_check.public_view(state)["statement"]
        self.assertEqual((statement["claim"], statement["options"]), ("Абылай 1811 жылы туған.", []))
        self.assertFalse(state["secret"]["truths"][0])                     # жоспар тапсырманың шындығына ауысты
        self.assertEqual(sum(state["secret"]["truths"]), 3)                # теңгерім сақталды
        out = run(fact_check.act(state, "u0", {"type": "verdict", "choice": "false"}, c))
        last = out.state["last"]
        self.assertEqual((last["players"][0]["points"], last["truth"], last["fix_text"]), (100, False, "1711 жылы"))
        logged = next(e for e in out.log if e.correct is not None)
        self.assertEqual((logged.correct, logged.answer), (True, {"verdict": False}))

    def test_fact_check_deck_takes_only_statement_formats(self) -> None:
        self.assertEqual(task_formats("fact_check"), ("mcq", "true_false_fix"))
        self.assertIn("priority", task_formats("auction"))
        self.assertNotIn("socratic", task_formats("conquest"))


class LoaderTests(unittest.TestCase):
    def test_bridge_row_becomes_a_task_or_is_skipped(self) -> None:
        item = DeckItem("examiner", "q1", "r1", 2, "sequence", 2)
        row = {"format": "sequence", "content": json.dumps(SEQUENCE[0]), "key": json.dumps(SEQUENCE[1]),
               "explanation": None, "level": 2}
        question = task_question(item, row, "§3 Абылай")
        self.assertEqual((question.format, question.level, question.key["order"]), ("sequence", 2, ["s2", "s1", "s3"]))
        self.assertIsNone(task_question(item, row | {"key": None}, ""))                   # кілтсіз — алынбайды
        self.assertIsNone(task_question(item, row | {"format": "socratic"}, ""))         # ойынға келмейтін формат
        mcq = task_question(DeckItem("examiner", "q2", "r1"),
                            {"format": "mcq", "content": {"stem": "?", "options": [{"id": "a", "text": "A"},
                                                                                  {"id": "b", "text": "B"}]},
                             "key": {"correct_option_id": "b"}}, "")
        self.assertEqual((mcq.format, mcq.correct), ("mcq", "b"))

    def test_deck_item_keeps_level_out_of_old_rooms(self) -> None:
        self.assertEqual(DeckItem("examiner", "q", "r1").to_json(), {"src": "examiner", "id": "q", "topic": "r1", "d": 2})
        item = DeckItem("examiner", "q", "r1", 3, "priority", 4)
        self.assertEqual(DeckItem.from_json(item.to_json()), item)


class BridgeMigrationTests(unittest.TestCase):
    def test_task_bridge_is_read_only_definer_for_games_svc(self) -> None:
        from pathlib import Path

        path = Path(__file__).resolve().parents[2] / "supabase" / "migrations" / "20261201160100_games_bridge_tasks.sql"
        sql = path.read_text(encoding="utf-8")
        body = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
        self.assertIn("security definer", body)
        self.assertIn("set search_path = ''", body)
        self.assertIn("revoke all on function games.examiner_task_items(uuid[], text) from public, anon, "
                      "authenticated, service_role", body)
        self.assertIn("grant execute on function games.examiner_task_items(uuid[], text) to games_svc", body)
        self.assertNotRegex(body.lower(), r"\b(insert|update|delete)\b")
        for fmt in ("socratic", "feynman", "teach_ai", "short_answer", "case_study"):
            self.assertNotIn(f"'{fmt}'", body)                       # ЖИ бағалайтын форматтар ойынға кірмейді


if __name__ == "__main__":
    unittest.main()
