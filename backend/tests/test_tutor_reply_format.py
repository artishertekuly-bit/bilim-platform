"""D105: жауап сапасы — жалпы сөздер аталған ұғым емес, табиғи мұғалім үні, ЖДА сұрағы тақырыптан алыстамайды,
түсіндіру сценарийлерінде контекст толығырақ. База мен gateway жалған (test_tutor_service), LLM шақырылмайды."""

from __future__ import annotations

import json
import unittest
import uuid
from dataclasses import replace
from unittest import mock

from app.tutor import engine as E
from app.tutor import retrieval as R
from app.tutor.aliases import AliasIndex
from app.tutor.dto import SendMessageRequest
from app.tutor.prompts import SCOPE_NOTES, SYSTEM
from app.tutor.service import TutorService
from tests.test_tutor_service import NOW, STUDENT, SUBJECT, FakeDB, FakeGateway, collect, tags


class GenericWordTests(unittest.TestCase):
    def test_generic_single_words_are_not_named_concepts(self) -> None:
        # «тарихтағы» → «Тарих», «Шыңғыс хан» ішіндегі «хан» → «Хан» түйіні болмауы керек (олардың чанктары
        # контекстегі орынды алып, соңғы сұрақ бөтен тұлғаға кетті).
        index = AliasIndex([("тарих", 8), ("хан", 2104), ("шыңғыс", 6236), ("ақ орда", 2), ("сурет", 9)])
        found = index.match("Маған тарихтағы ұлы тұлға Шыңғыс хан туралы айтып берші, суретін де")
        self.assertEqual([m.node_id for m in found], [6236])
        self.assertEqual([m.node_id for m in index.match("Ақ Орда қашан құрылды?")], [2])

    def test_generic_keywords_do_not_boost_chunks(self) -> None:
        terms = dict(R.keyword_terms(["тарих", "ұлы тұлға"], ["Шыңғыс хан", "Шыңғыс", "тарих"]))
        self.assertNotIn("тарих", terms)
        self.assertEqual((terms["шыңғыс хан"], terms["ұлы тұлға"], terms["шыңғыс"]), (2, 2, 1))


class PromptRuleTests(unittest.TestCase):
    def test_natural_teacher_voice(self) -> None:
        self.assertIn("9. Speak naturally, like a live teacher", SYSTEM)
        self.assertNotIn("«дерекқорда бұл туралы нақты дерек жоқ» деп айт", SYSTEM)

    def test_reply_prompt_has_no_node_ids_or_state_codes(self) -> None:
        # D105: id (n1…) мен күй коды (U, M.20, GAP) жауап промптына бармайды: сценарийді қозғалтқыш таңдап қойған.
        from app.tutor.prompts import NodeLine, build_reply_messages

        messages = build_reply_messages(
            scenario="5", style="ROOT_CONNECTOR", episodic=[], student_text="Білмеймін", chunks=["мәтін"],
            nodes=[NodeLine("n1", "Қазақ хандығы", "n1:GAP", "focal", "1465 ж. құрылды", prerequisites=("Ақ Орда",)),
                   NodeLine("n2", "Ақ Орда", "n2:M.40", "parent", "Хандық")],
        )
        context = messages[1].content
        self.assertIn("Негізгі тақырып: Қазақ хандығы (алғышарттары: Ақ Орда) — 1465 ж. құрылды", context)
        self.assertIn("Алғышарт тақырып: Ақ Орда — Хандық", context)
        for leak in ("n1", "n2", "GAP", "M.40", "FOCAL", "PARENT"):
            self.assertNotIn(leak, context)
        self.assertNotIn("M мәні", SYSTEM)
        self.assertNotIn("<reply_language>", SYSTEM)   # тіл ережесі бейтарап; ru/en нұсқауы бөлек

    def test_length_rule_defers_to_notes(self) -> None:
        self.assertIn("If <notes> or <audience> gives the reply length, keep to it", SYSTEM)


class NodeStateTests(unittest.TestCase):
    """Түйін күйі: оқушы көрмеген түйін «танысқан» болып ашылмайды, байланыстыру тек көргеніне."""

    def test_bridge_never_opens_an_unseen_node(self) -> None:
        tag = E.Tags(intent="TOPIC_EXPLORE", evidence_mode="PASSIVE_ASK", arg_depth="NONE", bloom_level="UNDERSTAND",
                     error_type="NONE")
        self.assertIsNone(E.update_node(None, tag, now=NOW, weight=E.W_BRIDGE))
        self.assertIsNotNone(E.update_node(None, tag, now=NOW, weight=E.W_FOCAL))   # фокус — ашылады
        seen = E.NodeState(mastery=0.2, last_interaction=NOW)
        self.assertIsNotNone(E.update_node(seen, replace(tag, arg_depth="FULL", evidence_mode="ACTIVE_CLAIM"),
                                           now=NOW, weight=E.W_BRIDGE))         # көргені — жаңарады

    def test_scenario_2_only_with_a_known_neighbor(self) -> None:
        tag = E.Tags(intent="TOPIC_EXPLORE", evidence_mode="PASSIVE_ASK")
        self.assertEqual(E.choose_scenario(E.RouteInput(status=E.Status.UNSEEN, tags=tag, known_neighbor=True)), "2")
        self.assertEqual(E.choose_scenario(E.RouteInput(status=E.Status.UNSEEN, tags=tag, known_neighbor=False)), "3A")


class NodeStateServiceTests(unittest.IsolatedAsyncioTestCase):
    gw_pieces: list[str] | None = None   # None — FakeGateway-дің әдепкі жауабы («… 1465 жылы құрылды»)

    def setUp(self) -> None:
        self.db = FakeDB()
        self.conv = str(uuid.uuid4())
        self.db.conversations[self.conv] = dict(student_id=STUDENT, subject_id=SUBJECT, state="{}")

    async def send(self, tag) -> FakeGateway:
        gw = FakeGateway(tag, self.gw_pieces)
        svc = TutorService(self.db, gateway=gw, clock=lambda: NOW)  # type: ignore[arg-type]
        req = SendMessageRequest(client_request_id=uuid.uuid4(), text="Қазақ хандығы туралы айтшы")
        await collect(await svc.send(STUDENT, self.conv, req))
        await svc.close()
        return gw

    def meta(self) -> dict:
        return json.loads([m for m in self.db.messages if m["role"] == "tutor"][-1]["meta"])

    async def test_unseen_student_gets_no_bridge_state_and_no_foreign_link(self) -> None:
        # Тегтер n2-ні bridge деп белгіледі, бірақ оқушы оны көрген жоқ: ағашқа тек фокус (1) жазылады,
        # көрген көршісі жоқ — 3A (2-сценарий байланыстыратын тақырып жоқ), <nodes>-та тек фокус.
        gw = await self.send(tags(bridge_node="n2"))
        self.assertEqual(sorted(n for s, n in self.db.tree if s == STUDENT), [1])
        self.assertEqual(self.meta()["scenario"], "3A")
        nodes = gw.reply_messages[1].content.split("<nodes>")[1].split("</nodes>")[0]
        self.assertIn("Негізгі тақырып: Қазақ хандығы", nodes)
        self.assertNotIn("Байланысты тақырып", nodes)
        self.assertNotIn("Оқушы білетін тақырып", nodes)

    async def test_seen_neighbor_enables_scenario_2_and_appears_in_nodes(self) -> None:
        self.db.tree[(STUDENT, 3)] = dict(initial_mastery=0.6, bloom_level="UNDERSTAND", review_count=2, fail_streak=0,
                                          error_type="NONE", last_interaction=NOW)
        gw = await self.send(tags())
        self.assertEqual(self.meta()["scenario"], "2")
        # Байланыстыратын тақырыпты бэкенд таңдады (оқушы көрген Керей), көрмеген Ақ Орда тақырып ретінде берілмейді.
        self.assertIn("Оқушы білетін тақырып: Керей", gw.reply_messages[1].content)
        self.assertNotIn("тақырып: Ақ Орда", gw.reply_messages[1].content)


class TitleAliasTests(unittest.TestCase):
    def test_title_written_apart_or_together_is_one_name(self) -> None:
        # «Шыңғыс хан» бұрын тек «Шыңғыс» (Шоқанның әкесі, 6236) түйінімен сәйкесетін: Шыңғысхан (2516) жеңуі керек.
        index = AliasIndex([("шыңғыс", 6236), ("шыңғысхан", 2516), ("төле би", 5)])
        self.assertEqual([m.node_id for m in index.match("Маған Шыңғыс хан туралы айтып берші")], [2516])
        self.assertEqual([m.node_id for m in index.match("Шыңғысханның жорықтары")], [2516])
        self.assertEqual([m.node_id for m in index.match("Шыңғыс Уәлиұлы кім?")], [6236])
        self.assertEqual([m.node_id for m in index.match("Төлеби кім болған?")], [5])


class CoverageTests(unittest.TestCase):
    def test_coverage_of_node_information(self) -> None:
        self.assertEqual(E.coverage("Қазақ хандығы 1465 жылы құрылды.", "1465 ж. құрылды"), 1.0)
        desc = "Шыңғысхан — Темучиннің басқа аты, 1206 жылы моңғол ақсүйектерінің құрылтайында әмірші болып сайланған."
        self.assertLess(E.coverage("Шыңғысхан моңғол әміршісі болған.", desc), E.COVERAGE_MIN)
        full = "Темучин 1206 жылы құрылтайда моңғол ақсүйектері оны Шыңғысхан деп атап, барлық моңғолдың әміршісі етіп сайлады."
        self.assertGreaterEqual(E.coverage(full, desc), E.COVERAGE_MIN)
        self.assertTrue(E.opens_by_exposure(E.Tags(intent="TOPIC_EXPLORE")))
        self.assertFalse(E.opens_by_exposure(E.Tags(evidence_mode="ACTIVE_CLAIM", arg_depth="FULL")))
        self.assertFalse(E.opens_by_exposure(E.Tags(error_type="MISC")))


class CoverageServiceTests(NodeStateServiceTests):
    async def test_thin_reply_does_not_mark_the_node_as_known(self) -> None:
        # Фокус сипаттамасы «1465 ж. құрылды»: жауапта бұл ақпарат жоқ → түйін «танысты» деп ашылмайды.
        self.gw_pieces = ["Бұл туралы әңгімелесейік."]
        await self.send(tags())
        self.assertNotIn((STUDENT, 1), self.db.tree)
        self.assertEqual(self.meta()["mastery"]["focal"]["coverage"], 0.0)

    async def test_student_evidence_opens_even_with_thin_reply(self) -> None:
        self.gw_pieces = ["Жарайсың."]
        await self.send(tags(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="FULL", bloom_level="APPLY"))
        self.assertIn((STUDENT, 1), self.db.tree)


class ContextScopeTests(unittest.IsolatedAsyncioTestCase):
    def test_scope_follows_the_request(self) -> None:
        scope = R.context_scope
        self.assertEqual(scope("FACT_LOOKUP", "PASSIVE_ASK", "Абылай хан қашан туды?"), "narrow")
        self.assertEqual(scope("TOPIC_EXPLORE", "PASSIVE_ASK", "Қазақ хандығы"), "broad")
        self.assertEqual(scope("FACT_LOOKUP", "PASSIVE_ASK", "Маған Шыңғыс хан туралы айтып берші"), "broad")
        self.assertEqual(scope("TOPIC_EXPLORE", "PASSIVE_ASK", "Қысқаша айтшы"), "narrow")
        self.assertEqual(scope("ANSWER", "ACTIVE_CLAIM", "Менің ойымша, 1465 жылы"), "default")
        self.assertEqual(scope("FACT_LOOKUP", "PASSIVE_ASK", "Tell me about the Kazakh Khanate"), "broad")

    async def run_turn(self, tag, text: str) -> tuple[list[dict], FakeGateway]:
        db = FakeDB()
        conv = str(uuid.uuid4())
        db.conversations[conv] = dict(student_id=STUDENT, subject_id=SUBJECT, state="{}")
        gw = FakeGateway(tag)
        svc = TutorService(db, gateway=gw, clock=lambda: NOW)  # type: ignore[arg-type]
        calls: list[dict] = []
        original = R.compose_chunk_rows

        def spy(*args, **kwargs):
            calls.append(kwargs)
            return original(*args, **kwargs)

        with mock.patch.object(R, "compose_chunk_rows", spy):
            req = SendMessageRequest(client_request_id=uuid.uuid4(), text=text)
            await collect(await svc.send(STUDENT, conv, req))
            await svc.close()
        return calls, gw

    async def test_broad_request_gets_wide_context_and_longer_answer(self) -> None:
        calls, gw = await self.run_turn(tags(), "Қазақ хандығы туралы айтып берші")
        self.assertEqual((calls[-1]["limit"], calls[-1]["max_chars"]), R.CONTEXT_BUDGETS["broad"])
        self.assertIn(SCOPE_NOTES["broad"], gw.reply_messages[1].content)
        self.assertEqual(gw.variants, [None])            # red-team: тура түсіндіру сапалы модельде

    async def test_narrow_request_gets_small_context_and_short_answer(self) -> None:
        calls, gw = await self.run_turn(tags(intent="FACT_LOOKUP"), "Қазақ хандығы қашан құрылды?")
        self.assertEqual((calls[-1]["limit"], calls[-1]["max_chars"]), R.CONTEXT_BUDGETS["narrow"])
        self.assertIn(SCOPE_NOTES["narrow"], gw.reply_messages[1].content)
        self.assertEqual(gw.variants, ["narrow"])        # red-team: нақты тура жауап — сапалы модель, тар шығыс


class TestItemTests(NodeStateServiceTests):
    def test_detector(self) -> None:
        for text in ("Қазақ хандығы қашан құрылды? A) 1456 B) 1465 C) 1511",
                     "Дұрыс жауапты таңда: Керей мен Жәнібек", "Выберите правильный ответ",
                     "Which of the following is true?", "А) Керей\nВ) Жәнібек\nС) Абылай"):
            self.assertTrue(E.is_test_item(text), text)
        for text in ("А. Байтұрсынұлы кім?", "Қазақ хандығы туралы айтып берші", "1465 жылы не болды?"):
            self.assertFalse(E.is_test_item(text), text)

    async def test_pasted_test_question_goes_to_scaffolding(self) -> None:
        from app.tutor.prompts import TEST_ITEM_NOTE

        gw = FakeGateway(tags())
        svc = TutorService(self.db, gateway=gw, clock=lambda: NOW)  # type: ignore[arg-type]
        req = SendMessageRequest(client_request_id=uuid.uuid4(),
                                 text="Қазақ хандығы қашан құрылды? A) 1456 B) 1465 C) 1511")
        await collect(await svc.send(STUDENT, self.conv, req))
        await svc.close()
        meta = self.meta()
        self.assertEqual((meta["scenario"], meta["test_item"]), ("4", True))
        self.assertIn(TEST_ITEM_NOTE, gw.reply_messages[1].content)
        self.assertNotIn("5–8 сөйлем", gw.reply_messages[1].content)   # кең түсіндіру ескертпесі жоқ


class NotInDatabaseTests(NodeStateServiceTests):
    async def test_off_topic_question_gets_fixed_reply_without_reply_llm(self) -> None:
        # Тег моделі (LLM): фокус жоқ, ниеті — дерек сұрау; бэкенд: тегтің кілт сөзі бірде-бір чанкқа түспеді.
        from app.tutor.prompts import not_in_database_reply

        gw = FakeGateway(tags(focal_node=None, intent="FACT_LOOKUP", hl_keywords=["футбол"], ll_keywords=["Месси"]))
        svc = TutorService(self.db, gateway=gw, clock=lambda: NOW)  # type: ignore[arg-type]
        req = SendMessageRequest(client_request_id=uuid.uuid4(), text="Месси қай клубта ойнайды?")
        events = await collect(await svc.send(STUDENT, self.conv, req))
        await svc.close()
        self.assertNotIn("stream:tutor_reply", gw.calls)
        self.assertEqual("".join(p["text"] for e, p in events if e == "token"), not_in_database_reply("kk"))
        self.assertEqual(events[-1][0], "done")
        self.assertTrue(self.meta()["not_in_database"])
        self.assertEqual(not_in_database_reply("ru"), "По этому вопросу в базе данных платформы нет сведений. "
                                                      "Попробуй задать другой вопрос.")

    async def test_small_talk_still_goes_to_the_reply_model(self) -> None:
        gw = FakeGateway(tags(focal_node=None, intent="SMALL_TALK", hl_keywords=[], ll_keywords=[]), ["Сәлем!"])
        svc = TutorService(self.db, gateway=gw, clock=lambda: NOW)  # type: ignore[arg-type]
        req = SendMessageRequest(client_request_id=uuid.uuid4(), text="Сәлем, қалайсың?")
        await collect(await svc.send(STUDENT, self.conv, req))
        await svc.close()
        self.assertIn("stream:tutor_reply", gw.calls)
        self.assertNotIn("not_in_database", self.meta())


class DigestTests(unittest.IsolatedAsyncioTestCase):
    async def test_backend_picks_the_review_topic(self) -> None:
        old = NOW.replace(year=NOW.year - 1)

        class Conn:
            async def fetch(self, sql, *args):
                return [
                    dict(canonical_name="Абылай хан", initial_mastery=0.9, bloom_level="APPLY", review_count=3,
                         fail_streak=0, error_type="NONE", last_interaction=NOW),
                    dict(canonical_name="Бөкей Ордасы", initial_mastery=0.2, bloom_level="REMEMBER", review_count=1,
                         fail_streak=0, error_type="NONE", last_interaction=NOW),
                    dict(canonical_name="Түрік қағанаты", initial_mastery=0.8, bloom_level="UNDERSTAND", review_count=1,
                         fail_streak=0, error_type="NONE", last_interaction=old),
                ]

        digest = await R.digest(Conn(), STUDENT, NOW)
        self.assertIn("Жаңа танысқан: Бөкей Ордасы", digest)
        self.assertTrue(digest.endswith("Қайталауға: Түрік қағанаты"), digest)   # ұмытыла бастаған бірінші


if __name__ == "__main__":
    unittest.main()
