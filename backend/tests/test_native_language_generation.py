"""D104: тапсырма оны құрушының тілінде генерацияланады; оқулық қазақша қалады; басқа тілдер — аударма."""

from __future__ import annotations

import asyncio
import inspect
import unittest
from pathlib import Path

from app.examiner.bank import formats as F
from app.examiner.bank.pipeline import BankPipeline, RequestRecord
from app.examiner.bank.prompts import LANGUAGE_RULES, GenerationTask, generation_messages
from app.translate import SourceQuestion, translate_questions
from tests.test_lang_translate import FakeGateway, echo

ROOT = Path(__file__).resolve().parents[2]


def task(lang: str = "kk") -> GenerationTask:
    return GenerationTask(format="mcq", level=1, tier="X1", book_title="Қазақстан тарихы, 8-сынып", paragraph_no="5",
                          paragraph_title="Абылай хан", concept="Абылай", lang=lang)


class PromptTests(unittest.TestCase):
    def test_kazakh_prompt_is_unchanged(self) -> None:
        messages = generation_messages(task("kk"), "мәтін")
        self.assertEqual(len(messages), 4)
        self.assertFalse(any(text in m.content for m in messages for text in LANGUAGE_RULES.values()))

    def test_russian_and_english_get_a_language_rule_and_keep_the_quote_in_kazakh(self) -> None:
        for lang in ("ru", "en"):
            messages = generation_messages(task(lang), "мәтін")
            self.assertEqual(len(messages), 5)
            rule = messages[2]
            self.assertEqual((rule.role, rule.content), ("system", LANGUAGE_RULES[lang]))
            self.assertIn("support_quote", rule.content)
            self.assertEqual(messages[3].role, "user")                       # оқулық — нұсқаудан кейін

    def test_request_and_pipeline_carry_the_language(self) -> None:
        self.assertEqual(RequestRecord("c", "b", "s", "t", 1, "mcq", "X1", ()).lang, "kk")
        self.assertIn("lang", inspect.signature(BankPipeline.generate_now).parameters)
        source = inspect.getsource(BankPipeline._plan_requests)
        self.assertEqual(source.count("lang=lang"), 2)                     # сұраныс та, промпт та

    def test_accepted_task_is_stored_with_its_language(self) -> None:
        from app.examiner.bank.repository import PgBankRepository

        source = inspect.getsource(PgBankRepository.accept)
        self.assertIn("socratic_checkpoints, lang)", source)
        self.assertIn("request.lang", source)


class QualityCheckTests(unittest.TestCase):
    def test_text_references_are_caught_in_every_language(self) -> None:
        for stem in ("Мәтінде аталған хан кім?", "Какой хан упомянут в тексте?", "Which khan is named in the text?"):
            self.assertIsNotNone(F._text_reference_problem(stem), stem)
        self.assertIsNone(F._text_reference_problem("Какой хан объединил три жуза?"))

    def test_absolute_words_cover_russian_and_english(self) -> None:
        self.assertTrue({"только", "никогда", "only", "never"} <= F.ABSOLUTE_WORDS)


class TranslationTests(unittest.TestCase):
    def test_russian_original_is_translated_into_kazakh(self) -> None:
        seen: list[str] = []
        base = echo("KK")

        def reply(messages, schema):
            seen.append(messages[0].content)
            return base(messages, schema)

        gateway = FakeGateway(reply)
        question = SourceQuestion("q1", {"stem": "Когда родился Абылай? 1711", "options": [{"id": "a", "text": "1711"},
                                                                                         {"id": "b", "text": "1781"}]},
                                  lang="ru")
        report = asyncio.run(translate_questions([question], "kk", gateway=gateway))
        self.assertEqual(len(report.items), 1)
        self.assertEqual([o["id"] for o in report.items[0].content["options"]], ["a", "b"])
        self.assertIn("from Russian into Kazakh", seen[0])

    def test_same_language_is_never_translated(self) -> None:
        gateway = FakeGateway(echo("RU"))
        question = SourceQuestion("q1", {"stem": "Когда?"}, lang="ru")
        report = asyncio.run(translate_questions([question], "ru", gateway=gateway))
        self.assertEqual((report.items, gateway.calls), ([], []))


class MigrationTests(unittest.TestCase):
    def test_question_language_and_kazakh_translations(self) -> None:
        sql = (ROOT / "supabase" / "migrations" / "20261201160400_examiner_question_lang.sql").read_text(encoding="utf-8")
        self.assertIn("add column lang text not null default 'kk' check (lang in ('kk', 'ru', 'en'))", sql)
        self.assertIn("check (lang in ('kk', 'ru', 'en'))", sql.split("question_translations", 1)[1])


if __name__ == "__main__":
    unittest.main()
