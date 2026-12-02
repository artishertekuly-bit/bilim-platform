"""D105: жауап сапасы — жалпы сөздер аталған ұғым емес, табиғи мұғалім үні, ЖДА сұрағы тақырыптан алыстамайды,
түсіндіру сценарийлерінде контекст толығырақ. База мен gateway жалған (test_tutor_service), LLM шақырылмайды."""

from __future__ import annotations

import unittest
import uuid
from unittest import mock

from app.tutor import retrieval as R
from app.tutor.aliases import AliasIndex
from app.tutor.dto import SendMessageRequest
from app.tutor.prompts import RICH_CONTEXT_SCENARIOS, SCENARIO_GUIDE, SYSTEM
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
        self.assertIn("11. Тірі мұғалім сияқты табиғи сөйле", SYSTEM)
        self.assertNotIn("«дерекқорда бұл туралы нақты дерек жоқ» деп айт", SYSTEM)
        self.assertIn("басқа тұлғаға не оқиғаға секірме", SYSTEM)

    def test_zpd_question_stays_on_topic_without_known_nodes(self) -> None:
        self.assertIn("Ондай түйін болмаса, дәл осы тақырыптың өзі бойынша", SCENARIO_GUIDE["2"])


class RichContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_explanatory_scenario_gets_three_longer_chunks(self) -> None:
        db = FakeDB()
        conv = str(uuid.uuid4())
        db.conversations[conv] = dict(student_id=STUDENT, subject_id=SUBJECT, state="{}")
        svc = TutorService(db, gateway=FakeGateway(tags()), clock=lambda: NOW)  # type: ignore[arg-type]
        calls: list[dict] = []
        original = R.compose_chunk_rows

        def spy(*args, **kwargs):
            calls.append(kwargs)
            return original(*args, **kwargs)

        with mock.patch.object(R, "compose_chunk_rows", spy):
            req = SendMessageRequest(client_request_id=uuid.uuid4(), text="Қазақ хандығы туралы айтшы")
            await collect(await svc.send(STUDENT, conv, req))
            await svc.close()
        self.assertIn("2", RICH_CONTEXT_SCENARIOS)
        self.assertEqual((calls[-1]["limit"], calls[-1]["max_chars"]), (R.RICH_CHUNKS, R.RICH_EXCERPT_CHARS))


if __name__ == "__main__":
    unittest.main()
