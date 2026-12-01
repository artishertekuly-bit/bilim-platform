"""D102: «Пәндер» — ойынның біріңғай сұрақ көзі (бұрын D98: пән банкі, параграфтар, еркін тақырып).

Дерекқор да, LLM де жоқ: ойынның жадтағы FakeDB-сі көпір функцияларымен, емтихан сервисі — FakeExaminer-мен.
Тексерілетіні: банк бірінші ($0), генерация тек ойынның ең аз қажетіне дейін және тек оқулығы бар пәнге, күндік шек
емтиханмен ортақ, журнал таңдалған нұсқаны сақтайды, ойын емтихан кестелеріне жазбайды.
"""

from __future__ import annotations

import json
import random
import re
import unittest
import uuid
from pathlib import Path

from pydantic import ValidationError

from app.games import provider as P
from app.games.dto import ActionRequest, CreateRoomRequest, PreviewRequest
from app.games.engines import MIN_BANK
from app.games.errors import GamesError
from app.games.service import GamesService
from tests.test_games_service import (
    HOST,
    SUBJECT,
    T0,
    FakeDB,
    FakeExaminer,
    FakeGateway,
    FakePool,
    exam_rows,
    examiner_factory,
    run,
)

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "supabase" / "migrations"
BRIDGE = MIGRATIONS / "20261128090000_games_unified_bank.sql"
OPTION = MIGRATIONS / "20261130100000_games_answer_option.sql"
WORLD = str(uuid.uuid4())


class SubjectCase(unittest.TestCase):
    def setUp(self) -> None:
        self.now = T0
        self.db = FakeDB(lambda: self.now)
        self.db.bank.append({"subject_id": WORLD, "title": "Дүниежүзі тарихы"})
        self.db.textbooks[WORLD] = "Дүниежүзі тарихы"
        self.gateway = FakeGateway()
        self.examiner = FakeExaminer(self.db)
        self.service = GamesService(FakePool(self.db), gateway=self.gateway, clock=lambda: self.now,
                                    rng=random.Random(3), examiner=examiner_factory(self.examiner))

    def create(self, game="baige", mode="solo", subject=SUBJECT, topic=None):
        req = CreateRoomRequest(game_type=game, mode=mode, subject_id=subject, topic_query=topic)
        return run(self.service.create_room(HOST, "student", req))

    def preview(self, game="conquest", subject=SUBJECT, topic=None):
        return run(self.service.preview(HOST, PreviewRequest(game_type=game, subject_id=subject, topic_query=topic)))

    def scope(self, view) -> dict:
        return json.loads(self.db.rooms[view["room"]["room_id"]]["scope"])


class SubjectDeckTests(SubjectCase):
    def test_bank_hit_is_zero_cost_and_one_bank(self) -> None:
        self.db.exam_pool = exam_rows(SUBJECT, 80) + exam_rows(WORLD, 200, eras=("Ежелгі", "Орта", "Жаңа", "Қазіргі"))
        for subject in (SUBJECT, WORLD):
            view = self.create(subject=subject)
            scope = self.scope(view)
            self.assertEqual((scope["source"], scope["subject_id"]), ("subject", subject))
            self.assertEqual({d["src"] for d in scope["deck"]}, {"examiner"})
            self.assertEqual(len(scope["deck"]), P.deck_size(MIN_BANK["baige"]))
            self.assertLessEqual(len(scope["topic_ids"]), P.MAX_TOPICS)
            self.assertEqual((scope["generated"], scope["from_bank"]), (0, len(scope["deck"])))
            self.assertTrue(view["public"]["question"]["stem"].startswith("Емтихан сұрағы"))
        self.assertEqual((self.examiner.generated, self.gateway.calls), ([], []))   # $0: генерация жоқ
        public = json.dumps([b["public"] for b in self.db.broadcasts], ensure_ascii=False)
        self.assertNotIn('"correct"', public)                                       # кілт клиентке бармайды

    def test_empty_topic_takes_the_whole_subject_by_era(self) -> None:
        self.db.exam_pool = exam_rows(WORLD, 120, eras=("Ежелгі", "Орта", "Жаңа", "Қазіргі"))
        view = self.create(subject=WORLD, topic="   ")
        self.assertIsNone(self.examiner.calls[-1]["query"])
        self.assertEqual(sorted(view["room"]["scope"]["labels"]), sorted(["Ежелгі", "Орта", "Жаңа", "Қазіргі"]))
        self.assertIn("examiner", self.db.sources)              # сұрақты көрді — журналда көзі бар

    def test_short_bank_generates_only_up_to_the_room_cap(self) -> None:
        """D104: аралас колодаға жетпегені генерацияланады, бірақ бір бөлмеге GEN_CAP-тан (12) көп емес."""
        self.db.exam_pool = exam_rows(SUBJECT, 4, eras=("Түрік қағанаты",))
        view = self.create(topic="Түрік қағанаты")
        scope = self.scope(view)
        self.assertEqual(self.examiner.generated, [P.GEN_CAP])
        self.assertEqual((self.examiner.calls[-1]["cap"], self.examiner.calls[-1]["generate"]), (P.GEN_CAP, True))
        self.assertEqual((scope["from_bank"], scope["generated"]), (4, P.GEN_CAP))
        self.assertIn("§5 Абылай хан", scope["labels"])          # дәуірі жоқ жаңа сұрақтың аймағы — оның §-і
        self.assertEqual({d["src"] for d in scope["deck"]}, {"examiner"})   # генерацияланғаны да бір банкте

    def test_generated_questions_are_reused_from_the_bank_next_time(self) -> None:
        self.db.exam_pool = exam_rows(SUBJECT, 4, eras=("Түрік қағанаты",))
        first = self.scope(self.create(topic="Түрік қағанаты"))
        for row in self.db.exam_pool:      # жаңа сұрақ банкке түсті; келесі іздеу оны метадерекпен де табады
            row["era"] = row["era"] or "Түрік қағанаты"
        second = self.scope(self.create(topic="Түрік қағанаты"))
        self.assertEqual(second["from_bank"], 4 + first["generated"])          # бұрын құрылғаны банктен алынды
        made = {d["id"] for d in first["deck"]}
        self.assertTrue(made <= {d["id"] for d in second["deck"]})

    def test_subject_without_textbook_never_generates(self) -> None:
        self.db.textbooks.pop(SUBJECT)
        self.db.exam_pool = exam_rows(SUBJECT, 4, eras=("Түрік қағанаты",))
        with self.assertRaises(GamesError) as ctx:
            self.create(topic="Түрік қағанаты")
        self.assertEqual(ctx.exception.code, "BANK_EMPTY")
        self.assertIn("4 / 10", ctx.exception.message)
        self.assertEqual((self.examiner.calls[-1]["generate"], self.examiner.generated), (False, []))

    def test_daily_limit_is_shared_with_the_exam(self) -> None:
        self.db.exam_pool = exam_rows(SUBJECT, 4, eras=("Түрік қағанаты",))
        self.examiner.used_today, self.db.rooms_generated_today = 3, 2       # 3 емтихан + 2 ойын = шек (5)
        with self.assertRaises(GamesError) as ctx:
            self.create(topic="Түрік қағанаты")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (429, "GENERATION_LIMIT"))
        self.assertEqual(self.examiner.generated, [])
        self.db.exam_pool += exam_rows(SUBJECT, 20)                           # банк жетсе — шек кедергі емес
        self.assertEqual(self.scope(self.create())["generated"], 0)

    def test_debate_is_closed_for_new_rooms(self) -> None:
        with self.assertRaises(GamesError) as ctx:
            self.create(game="debate", mode="multi")
        self.assertEqual(ctx.exception.code, "GAME_UNAVAILABLE")

    def test_answer_log_keeps_the_chosen_option(self) -> None:
        self.db.exam_pool = exam_rows(SUBJECT, 40)
        view = self.create()
        room_id, qid = view["room"]["room_id"], view["public"]["question"]["qid"]
        self.assertIn((HOST, qid, None), self.db.options)           # көрсетілді — нұсқа жоқ
        run(self.service.act(HOST, room_id, ActionRequest(client_request_id=uuid.uuid4(), type="answer", option="c")))
        self.assertIn((HOST, qid, "c"), self.db.options)            # жауап — қате нұсқаның өзі сақталды
        self.assertIn((HOST, qid, False), self.db.answers)

    def test_bank_answers_also_go_to_the_exam_side_as_practice(self) -> None:
        """D104: көрсетілгені — exposure, жауабы — practice_answers (емтихан сервисі арқылы, бағаға кірмейді)."""
        self.db.exam_pool = exam_rows(SUBJECT, 40)
        view = self.create()
        room_id, qid = view["room"]["room_id"], view["public"]["question"]["qid"]
        run(self.service.act(HOST, room_id, ActionRequest(client_request_id=uuid.uuid4(), type="answer", option="c")))
        run(self.service.drain())
        mine = [e for e in self.examiner.practice if e.question_id == qid]
        shown, answered = [e for e in mine if not e.answered], [e for e in mine if e.answered]
        self.assertEqual(len(shown), 1)
        self.assertEqual(len(answered), 1)
        self.assertEqual((answered[0].c, answered[0].answer), (0, {"option_id": "c"}))
        self.assertEqual((answered[0].student_id, answered[0].context_id, answered[0].context_kind, answered[0].lang),
                         (HOST, room_id, "baige", "kk"))

    def test_bank_sequence_task_plays_end_to_end(self) -> None:
        """D104: емтихан банкінің 2-деңгей тапсырмасы ойында: мазмұны көрінеді, кілті жоқ, жауабы емтихан пішінімен."""
        self.db.textbooks.pop(SUBJECT)          # генерация жоқ: колода тек банктің реттілік тапсырмаларынан
        self.db.exam_pool = [{"question_id": str(uuid.uuid4()), "topic_id": "hist8#§5", "era": "Жаңа заман",
                              "subtopic": f"Тақырыпша {i}", "tier": "X1", "subject": SUBJECT, "origin": "generated",
                              "format": "sequence", "level": 2,
                              "content": {"stem": "Ретімен орналастыр", "steps": [{"id": "s1", "text": "Б"},
                                                                                  {"id": "s2", "text": "А"}]},
                              "key": {"order": ["s2", "s1"]}} for i in range(12)]
        view = self.create()
        scope = self.scope(view)
        self.assertEqual({(d.get("f"), d.get("l")) for d in scope["deck"]}, {("sequence", 2)})
        question = view["public"]["question"]
        self.assertEqual((question["format"], question["content"]["steps"][1]["text"]), ("sequence", "А"))
        self.assertNotIn("order", json.dumps(view, ensure_ascii=False))           # кілт клиентке бармайды
        room_id, qid = view["room"]["room_id"], question["qid"]
        view = run(self.service.act(HOST, room_id, ActionRequest(client_request_id=uuid.uuid4(), type="answer",
                                                                  answer={"order": ["s2", "s1"]})))
        run(self.service.drain())
        answered = [e for e in self.examiner.practice if e.question_id == qid and e.answered]
        self.assertEqual((answered[0].c, answered[0].answer), (1, {"order": ["s2", "s1"]}))
        self.assertIn((HOST, qid, True), self.db.answers)

    def test_practice_failure_never_breaks_the_game(self) -> None:
        self.db.exam_pool = exam_rows(SUBJECT, 40)

        async def broken(entries):
            raise RuntimeError("examiner down")

        self.examiner.record_practice = broken
        view = self.create()
        run(self.service.drain())
        self.assertEqual(view["room"]["status"], "playing")


class PreparingTests(SubjectCase):
    """D104: генерация керек болса, бөлме «preparing» күйінде бірден ашылып, колода фонда құрылады."""

    def test_solo_room_prepares_then_starts(self) -> None:
        self.db.exam_pool = exam_rows(SUBJECT, 4, eras=("Түрік қағанаты",))
        view = self.create(topic="Түрік қағанаты")
        self.assertEqual((view["room"]["status"], view["public"]), ("preparing", None))
        run(self.service.drain())
        room = self.db.rooms[view["room"]["room_id"]]
        scope = json.loads(room["scope"])
        self.assertEqual(room["status"], "playing")
        self.assertEqual((scope["generated"], len(scope["deck"]) >= MIN_BANK["baige"]), (P.GEN_CAP, True))
        self.assertIn("playing", [b["public"]["status"] for b in self.db.broadcasts])

    def test_class_room_prepares_into_lobby(self) -> None:
        self.db.exam_pool = exam_rows(SUBJECT, 4, eras=("Түрік қағанаты",))
        view = self.create(mode="multi", topic="Түрік қағанаты")
        self.assertEqual(view["room"]["status"], "preparing")
        self.assertIsNotNone(view["room"]["join_code"])                     # код бірден беріледі
        run(self.service.drain())
        self.assertEqual(self.db.rooms[view["room"]["room_id"]]["status"], "lobby")

    def test_classmates_can_join_while_tasks_are_prepared(self) -> None:
        from tests.test_games_service import CLASS, MATE

        self.db.exam_pool = exam_rows(SUBJECT, 4, eras=("Түрік қағанаты",))
        self.db.members.add((CLASS, MATE))
        self.examiner.assemble_tasks = self._never_finishes(self.examiner.assemble_tasks)
        view = self.create(mode="multi", topic="Түрік қағанаты")
        room_id = view["room"]["room_id"]
        joined = run(self.service.join(MATE, "student", self.db.rooms[room_id]["join_code"]))
        self.assertEqual(joined["room"]["status"], "preparing")
        self.assertEqual({p["user_id"] for p in self.db.players[room_id]}, {HOST, MATE})
        with self.assertRaises(GamesError) as err:                          # дайын болмай бастауға болмайды
            run(self.service.start(HOST, room_id))
        self.assertEqual(err.exception.code, "ROOM_STARTED")

    def test_failed_preparation_closes_the_room_with_a_reason(self) -> None:
        self.db.exam_pool = exam_rows(SUBJECT, 4, eras=("Түрік қағанаты",))
        real = self.examiner.assemble_tasks

        async def broken(*args, **kwargs):
            if kwargs.get("bank_only"):
                return await real(*args, **kwargs)
            raise RuntimeError("llm down")

        self.examiner.assemble_tasks = broken
        view = self.create(topic="Түрік қағанаты")
        run(self.service.drain())
        room_view = run(self.service.room(HOST, view["room"]["room_id"]))
        self.assertEqual(room_view["room"]["status"], "abandoned")
        self.assertEqual(room_view["room"]["error"]["code"], "PREPARE_FAILED")

    def test_full_bank_opens_at_once_without_preparing(self) -> None:
        self.db.exam_pool = exam_rows(SUBJECT, 80)
        self.db.textbooks.pop(SUBJECT)                       # генерация мүмкін емес — бірден ашылады
        self.assertEqual(self.create()["room"]["status"], "playing")

    def test_stale_preparing_rooms_are_closed(self) -> None:
        self.db.exam_pool = exam_rows(SUBJECT, 4, eras=("Түрік қағанаты",))
        self.examiner.assemble_tasks = self._never_finishes(self.examiner.assemble_tasks)
        view = self.create(topic="Түрік қағанаты")
        room_id = view["room"]["room_id"]
        self.assertEqual(self.db.rooms[room_id]["status"], "preparing")
        from datetime import timedelta

        self.now = self.now + timedelta(minutes=30)
        run(self.service._abandon_stale_preparing())
        self.assertEqual(self.db.rooms[room_id]["status"], "abandoned")

    @staticmethod
    def _never_finishes(real):
        async def hang(*args, **kwargs):
            if kwargs.get("bank_only"):
                return await real(*args, **kwargs)
            import asyncio

            await asyncio.sleep(3600)
        return hang


class PlayerLanguageTests(SubjectCase):
    """D104: бір бөлмеде әр ойыншы тапсырманы өз тілінде көреді; ортақ арна (проектор) — бөлменің тілінде."""

    def test_each_player_sees_the_same_task_in_their_own_language(self) -> None:
        from tests.test_games_service import CLASS, MATE

        self.db.textbooks.pop(SUBJECT)                       # банк жетеді, генерация жоқ — бөлме бірден ашылады
        self.db.exam_pool = exam_rows(SUBJECT, 80)
        self.db.members.add((CLASS, MATE))
        view = self.create(game="baige", mode="multi")
        room_id = view["room"]["room_id"]
        run(self.service.join(MATE, "student", self.db.rooms[room_id]["join_code"], "ru"))
        run(self.service.drain())                            # колода орыс тіліне фонда аударылды
        self.assertTrue(any(lang == "ru" for _, lang in self.examiner.translated))
        run(self.service.start(HOST, room_id))

        mate = run(self.service.room(MATE, room_id, "ru"))
        host = run(self.service.room(HOST, room_id, "kk"))
        self.assertEqual(mate["public"]["question"]["qid"], host["public"]["question"]["qid"])   # бір тапсырма
        self.assertTrue(mate["public"]["question"]["stem"].startswith("RU"))
        self.assertTrue(host["public"]["question"]["stem"].startswith("Емтихан сұрағы"))
        self.assertEqual([o["id"] for o in mate["public"]["question"]["options"]],
                         [o["id"] for o in host["public"]["question"]["options"]])                 # кілт бірдей

        last = self.db.broadcasts[-1]
        self.assertTrue(last["public"]["public"]["question"]["stem"].startswith("Емтихан сұрағы"))  # проектор — kk
        self.assertTrue(last["private"][MATE]["public"]["question"]["stem"].startswith("RU"))
        self.assertNotIn("public", last["private"][HOST])                                        # тілі бірдей

    def test_changing_the_language_setting_switches_the_next_view(self) -> None:
        self.db.textbooks.pop(SUBJECT)
        self.db.exam_pool = exam_rows(SUBJECT, 80)
        view = self.create()
        room_id = view["room"]["room_id"]
        run(self.service.room(HOST, room_id, "en"))
        run(self.service.drain())
        self.assertEqual(self.db.players[room_id][0]["lang"], "en")
        again = run(self.service.room(HOST, room_id, "en"))
        self.assertTrue(again["public"]["question"]["stem"].startswith("EN"))

    def test_localize_keeps_ids_and_only_swaps_texts(self) -> None:
        from app.games.localize import localize, qids

        qid = str(uuid.uuid4())
        view = {"statement": {"qid": qid, "stem": "kk?", "claim": "A", "claim_id": "a",
                              "options": [{"id": "a", "text": "A"}, {"id": "b", "text": "B"}]},
                "last": {"qid": qid, "fix": "b", "fix_text": "B", "explanation": "kk"}}
        rows = {qid: {"content": {"stem": "ru?", "options": [{"id": "a", "text": "А-ru"}, {"id": "b", "text": "Б-ru"}]},
                      "explanation": "ru"}}
        out = localize(view, rows)
        self.assertEqual(qids(view), {qid})
        self.assertEqual((out["statement"]["stem"], out["statement"]["claim"]), ("ru?", "А-ru"))
        self.assertEqual([o["id"] for o in out["statement"]["options"]], ["a", "b"])
        self.assertEqual((out["last"]["fix_text"], out["last"]["explanation"]), ("Б-ru", "ru"))
        self.assertEqual(view["statement"]["stem"], "kk?")                                     # түпнұсқа өзгермейді


class PreviewTests(SubjectCase):
    def test_preview_reports_the_gap_without_llm_or_vector(self) -> None:
        self.db.exam_pool = exam_rows(SUBJECT, 4, eras=("Түрік қағанаты",))
        data = self.preview(topic="Түрік қағанаты")
        # D104: аралас колодаға ЖИ құратыны (ең көбі GEN_CAP), тек ойынның ең азына дейінгі тапшылық емес.
        self.assertEqual((data["available"], data["needed"], data["deficit"], data["generate"], data["ready"]),
                         (4, MIN_BANK["conquest"], P.GEN_CAP, True, True))
        self.assertTrue(self.examiner.calls[-1]["bank_only"])                 # тек метадерек
        self.assertEqual((self.examiner.generated, self.gateway.calls), ([], []))

    def test_preview_without_textbook_is_not_ready(self) -> None:
        self.db.textbooks.pop(SUBJECT)
        self.db.exam_pool = exam_rows(SUBJECT, 4)
        data = self.preview()
        self.assertEqual((data["deficit"], data["generate"], data["ready"], data["can_generate"]), (0, False, False, False))

    def test_card_games_count_concepts_from_the_bank(self) -> None:
        self.db.exam_pool = exam_rows(WORLD, 60, eras=("Ежелгі", "Орта", "Жаңа"))
        data = self.preview(game="spyfall", subject=WORLD)
        self.assertEqual((data["unit"], data["generate"]), ("cards", False))
        self.assertGreater(data["available"], 0)
        self.assertEqual(self.examiner.calls, [])                              # карта іздеуі тек көпірден, $0


class RequestTests(unittest.TestCase):
    def test_only_subject_and_optional_topic(self) -> None:
        CreateRoomRequest(game_type="baige", subject_id=SUBJECT)
        CreateRoomRequest(game_type="baige", subject_id=SUBJECT, source="bank", topic_query="Абылай")   # D98 клиенті
        for bad in (dict(), dict(subject_id=SUBJECT, source="topic"), dict(subject_id=SUBJECT, source="paragraphs"),
                    dict(subject_id=SUBJECT, book="hist8"), dict(subject_id=SUBJECT, subject_text="Информатика")):
            with self.assertRaises(ValidationError):
                CreateRoomRequest(game_type="baige", **bad)


class PureTests(unittest.TestCase):
    def test_patterns_and_deck_size(self) -> None:
        self.assertEqual(P.like_patterns("Түрік қағанаты туралы"), ["%түрік%", "%қаған%"])
        self.assertIsNone(P.like_patterns("  "))
        self.assertEqual(P.deck_size(10), 30)
        self.assertEqual(P.deck_size(40), P.DECK_MAX)         # емтихан іздеуінің бір жинағы (≤ 50)
        self.assertEqual(P.paragraph_label({"paragraph_no": "12", "paragraph_title": "Абылай хан"}), "§12 Абылай хан")

    def test_regions_cap_at_eight_with_mixed_rest(self) -> None:
        rows = [{"era": f"Дәуір {i % 11}", "subtopic": None} for i in range(110)]
        topic_ids, labels, keys = P.regions(rows)
        self.assertEqual(len(topic_ids), P.MAX_TOPICS)
        self.assertEqual(labels[-1], "Аралас")
        self.assertEqual(set(keys), set(topic_ids))

    def test_single_era_splits_by_subtopic(self) -> None:
        rows = [{"era": "Қазақ хандығы", "subtopic": f"Хан {i % 3}"} for i in range(9)]
        self.assertEqual(sorted(P.regions(rows)[1]), ["Хан 0", "Хан 1", "Хан 2"])

    def test_deck_items_round_trip(self) -> None:
        item = P.DeckItem("examiner", "x", "r1", 3, "escape_step")
        self.assertEqual(P.DeckItem.from_json(item.to_json()), item)


class ArchitectureTests(unittest.TestCase):
    """D68: ойын емтихан кестелеріне жазбайды; көпір — тек оқитын security definer функциялар (games_svc)."""

    def setUp(self) -> None:
        self.sql = BRIDGE.read_text(encoding="utf-8")
        self.all_sql = "\n".join(p.read_text(encoding="utf-8") for p in sorted(MIGRATIONS.glob("*.sql")))

    def test_games_code_never_writes_examiner_tables_or_its_old_cache(self) -> None:
        for path in (ROOT / "backend" / "app" / "games").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(insert into|update|delete from)\s+examiner\.", path.name)
            self.assertNotRegex(text, r"from\s+examiner\.(questions|question_state)", path.name)
            self.assertNotIn("games.generated_questions", text, path.name)    # D102: бөлек кэш жоқ
            self.assertNotIn("games.generation_runs", text, path.name)

    def test_bridge_functions_are_definer_with_empty_search_path_and_only_games_svc(self) -> None:
        names = re.findall(r"create function (games\.examiner_\w+)", self.sql)
        self.assertEqual(len(names), 4)
        for body in re.split(r"(?=create function )", self.sql)[1:]:
            if not body.startswith("create function games.examiner_"):
                continue
            head = body.split("$$", 1)[0]
            self.assertIn("security definer", head)
            self.assertIn("set search_path = ''", head)
            self.assertRegex(body.split("$$")[1], r"^\s*(with|select)")       # тек оқу
            self.assertNotRegex(body.split("$$")[1], r"\b(insert|update|delete)\b")
        for name in names:
            self.assertRegex(self.sql, rf"revoke all on function {re.escape(name)}\([^)]*\) from public, anon, authenticated")
            grants = re.findall(rf"grant execute on function {re.escape(name)}\([^)]*\) to (\w+);", self.sql)
            self.assertEqual(grants, ["games_svc"])

    def test_games_svc_has_no_examiner_table_grant(self) -> None:
        self.assertNotRegex(self.all_sql, r"grant [^;]*on [^;]*examiner\.[^;]* to [^;]*games_svc")
        self.assertNotRegex(self.all_sql, r"grant usage on schema examiner to [^;]*games_svc")

    def test_answer_log_option_column(self) -> None:
        sql = OPTION.read_text(encoding="utf-8")
        self.assertIn("alter table games.game_answer_log", sql)
        self.assertRegex(sql, r"add column option_id text check \(option_id is null or length\(option_id\) between 1 and 8\)")
        self.assertIn("option_id", P.INSERT_ANSWERS_SOURCED)


if __name__ == "__main__":
    unittest.main()
