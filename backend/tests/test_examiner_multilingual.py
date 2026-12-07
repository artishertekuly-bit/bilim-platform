"""D103, 3-фаза: AI-емтихан kk / ru / en.

* Сұрақтың аудармасы талап бойынша, бір рет (question_id, lang) жасалады; қазақша түпнұсқа өзгермейді; kk-да,
  шек біткенде не қате болса — ешқандай шақыру жоқ, сұрақ қазақша беріледі.
* Бағалау, түсіндірме мен диалог оқушының тілінде; рубрика мен оқулық қазақша; kk промпттары байтқа дейін бұрынғыдай.
* Тіл денеде болмаса — X-Lang (жоқ болса kk).
LLM де, дерекқор да жоқ.
"""

from __future__ import annotations

import asyncio
import json
import os
import unittest
import uuid
from types import SimpleNamespace
from unittest import mock

from app.examiner.session import service as S
from app.examiner.session.ai_grader import (
    EXPLANATION_SYSTEM,
    _grading_messages,
    explanation_language_note,
    explanation_system,
)
from app.examiner.session.api import _with_lang
from app.examiner.session.dialog import build_dialog_messages
from app.examiner.session.dto import StartMixedRequest, StartSessionRequest
from app.examiner.session.messages import MODERATION_WARNING
from app.examiner.session.service import ExaminerService
from app.i18n_messages import localize
from tests.test_lang_translate import FakeGateway, echo

QID = [str(uuid.uuid4()) for _ in range(3)]


def run(coro):
    return asyncio.run(coro)


class TranslationPool:
    """`ensure_translations`-тің үш сұрауы: жетпейтін аударма, бүгінгі сан, сақтау."""

    def __init__(self, missing: list[str], today: int = 0, error: Exception | None = None,
                 langs: dict[str, str] | None = None) -> None:
        self.missing = missing
        self.today = today
        self.error = error
        self.langs = langs or {}          # D104: түпнұсқаның тілі (әдепкі — kk)
        self.inserted: list[tuple] = []

    async def fetch(self, sql, *args):
        if self.error is not None:
            raise self.error
        if "examiner.session_items" in sql:          # _translate_session: сессияның тапсырмалары
            return [{"question_id": qid} for qid in QID]
        assert "from examiner.questions q" in sql and "q.lang <> $2" in sql and args[1] in ("kk", "ru", "en")
        return [{"question_id": qid, "question_content": json.dumps({"stem": f"Сұрақ {i}: 1465 жыл?",
                                                                      "options": [{"id": "a", "text": "Иә"},
                                                                                  {"id": "b", "text": "Жоқ"}]}),
                 "explanation": "Түсіндірме.", "era": "Қазақ хандығы", "subtopic": None, "period_label": None,
                 "lang": self.langs.get(qid, "kk")}
                for i, qid in enumerate(self.missing) if qid in args[0] and self.langs.get(qid, "kk") != args[1]]

    async def fetchval(self, sql, *args):
        assert "source = 'llm'" in sql
        return self.today

    async def execute(self, sql, *args):
        assert "insert into examiner.question_translations" in sql and "'llm'" in sql
        self.inserted.append(args)
        return "INSERT 0 1"


class EnsureTranslationsTests(unittest.TestCase):
    def test_kazakh_originals_and_empty_make_no_call(self) -> None:
        gateway = FakeGateway(echo("RU"))
        svc = ExaminerService(TranslationPool(QID), gateway=gateway)  # type: ignore[arg-type]
        self.assertEqual(run(svc.ensure_translations(QID, "kk")), 0)       # қазақ түпнұсқа kk-ге аударылмайды
        self.assertEqual(run(svc.ensure_translations([], "ru")), 0)
        self.assertEqual(gateway.calls, [])

    def test_task_built_in_russian_is_translated_into_kazakh(self) -> None:
        """D104: тапсырма құрушының тілінде (ru) — қазақ оқушыға оның kk аудармасы жасалады."""
        pool, gateway = TranslationPool(QID[:1], langs={QID[0]: "ru"}), FakeGateway(echo("KK"))
        svc = ExaminerService(pool, gateway=gateway)  # type: ignore[arg-type]
        self.assertEqual(run(svc.ensure_translations(QID, "kk")), 1)
        self.assertEqual(pool.inserted[0][0], "kk")
        self.assertEqual(run(svc.ensure_translations(QID, "ru")), 0)       # түпнұсқасы ru — ru-ге аударылмайды

    def test_missing_are_translated_once_and_stored_as_llm(self) -> None:
        pool, gateway = TranslationPool(QID[:2]), FakeGateway(echo("EN"))
        svc = ExaminerService(pool, gateway=gateway)  # type: ignore[arg-type]
        self.assertEqual(run(svc.ensure_translations(QID, "en")), 2)
        self.assertEqual(len(gateway.calls), 1)                          # бір пакет
        lang, ids, contents = pool.inserted[0][:3]
        self.assertEqual((lang, ids), ("en", QID[:2]))
        content = json.loads(contents[0])
        self.assertEqual([o["id"] for o in content["options"]], ["a", "b"])   # id-лер сол
        self.assertTrue(content["stem"].startswith("EN ") and "1465" in content["stem"])
        self.assertEqual(pool.inserted[0][-1], S.QUESTIONS_PROMPT_REF.version)

    def test_nothing_missing_means_no_call(self) -> None:
        gateway = FakeGateway(echo("RU"))
        svc = ExaminerService(TranslationPool([]), gateway=gateway)  # type: ignore[arg-type]
        self.assertEqual(run(svc.ensure_translations(QID, "ru")), 0)
        self.assertEqual(gateway.calls, [])

    def test_daily_limit_and_database_errors_fall_back_to_kazakh(self) -> None:
        gateway = FakeGateway(echo("RU"))
        with mock.patch.dict(os.environ, {S.TRANSLATION_DAILY_ENV: "10"}):
            svc = ExaminerService(TranslationPool(QID, today=10), gateway=gateway)  # type: ignore[arg-type]
            self.assertEqual(run(svc.ensure_translations(QID, "ru")), 0)
        import asyncpg

        broken = TranslationPool(QID, error=asyncpg.UndefinedColumnError("column source does not exist"))
        self.assertEqual(run(ExaminerService(broken, gateway=gateway).ensure_translations(QID, "ru")), 0)  # type: ignore[arg-type]
        self.assertEqual(gateway.calls, [])

    def test_limit_caps_the_batch(self) -> None:
        pool, gateway = TranslationPool(QID), FakeGateway(echo("RU"))
        with mock.patch.dict(os.environ, {S.TRANSLATION_DAILY_ENV: "5"}):
            svc = ExaminerService(pool, gateway=gateway)  # type: ignore[arg-type]
            pool.today = 3
            self.assertEqual(run(svc.ensure_translations(QID, "ru")), 2)     # 5 − 3 = 2 орын


class ServeTranslatedTests(unittest.TestCase):
    def test_kazakh_only_or_preparing_session_is_returned_as_is(self) -> None:
        gateway = FakeGateway(echo("RU"))
        svc = ExaminerService(TranslationPool(QID), gateway=gateway)  # type: ignore[arg-type]
        session = SimpleNamespace(session_id="s1", status="active")
        self.assertIs(run(svc._serve_translated("u", session, "kk")), session)   # бәрі қазақша — аударма жоқ
        self.assertEqual(gateway.calls, [])
        preparing = SimpleNamespace(session_id="s1", status="preparing")
        self.assertIs(run(svc._serve_translated("u", preparing, "ru")), preparing)


class PromptLanguageTests(unittest.TestCase):
    ARGS = dict(max_score=4, question_content={"stem": "Неге?"}, key={}, rubric_0_4=[], reference_context=None,
                answer_text="Потому что…")

    def test_grading_note_only_for_ru_en(self) -> None:
        kk = _grading_messages(**self.ARGS)
        self.assertEqual(kk, _grading_messages(**self.ARGS, lang="kk"))
        self.assertNotIn("<answer_language>", kk[-1].content)
        ru = _grading_messages(**self.ARGS, lang="ru")
        self.assertEqual(ru[0], kk[0])                                       # жүйелік промпт өзгермейді
        self.assertIn("<answer_language>ru</answer_language>", ru[-1].content)
        self.assertIn("Write `reason` in Kazakh", ru[-1].content)           # мұғалімге — қазақша

    def test_explanation_prompt(self) -> None:
        # 2026-12-08: one static system prompt for every language (cache prefix); the language is in the tail.
        self.assertTrue(explanation_system("kk") is explanation_system("ru") is EXPLANATION_SYSTEM)
        self.assertIsNone(explanation_language_note("kk"))
        self.assertIn("ONLY in English", explanation_language_note("en") or "")
        self.assertIn("ONLY in Russian", explanation_language_note("ru") or "")

    def test_dialog_note_in_the_last_message_only(self) -> None:
        args = dict(format_name="socratic", content={"situation": "x", "opening_question": "Неге?"}, key={},
                    reference_context={"text": "Оқулық"}, history_turns=[], student_text="Потому что", turn_no=1)
        kk = build_dialog_messages(**args)
        ru = build_dialog_messages(**args, lang="ru")
        self.assertEqual([m.content for m in kk[:-1]], [m.content for m in ru[:-1]])
        self.assertNotIn("<reply_language>", kk[-1].content)
        self.assertIn("<reply_language>ru</reply_language>", ru[-1].content)
        self.assertIn("[DIALOG_END]", ru[-1].content)


class RequestLanguageTests(unittest.TestCase):
    def test_header_fills_only_a_missing_lang(self) -> None:
        rid = uuid.uuid4()
        body = StartSessionRequest(client_request_id=rid, subject_id=uuid.uuid4(), level=1)
        self.assertEqual(_with_lang(body, "en").lang, "en")
        explicit = StartSessionRequest(client_request_id=rid, subject_id=uuid.uuid4(), level=1, lang="kk")
        self.assertEqual(_with_lang(explicit, "ru").lang, "kk")
        mixed = StartMixedRequest(client_request_id=rid, subject_id=uuid.uuid4(), count=10)
        self.assertEqual(_with_lang(mixed, "ru").lang, "ru")
        self.assertEqual(_with_lang(mixed, "kk").lang, "kk")

    def test_kk_request_hash_is_unchanged(self) -> None:
        payload = StartSessionRequest(client_request_id=uuid.uuid4(), subject_id=uuid.uuid4(), level=1)
        kk = _with_lang(payload, "kk").model_dump(mode="json")
        self.assertEqual(S._start_fields(kk), S._start_fields(payload.model_dump(mode="json")))
        self.assertNotIn("lang", S._start_fields(kk))

    def test_student_facing_messages_are_localized(self) -> None:
        self.assertTrue(localize(MODERATION_WARNING, "en").startswith("Warning (1/2)"))
        self.assertEqual(localize(S.ON_DEMAND_LIMIT_TEXT, "kk"), S.ON_DEMAND_LIMIT_TEXT)
        self.assertTrue(localize(S.ON_DEMAND_LIMIT_TEXT, "ru").startswith("Лимит"))
        self.assertTrue(localize(S.PREPARE_SHORT, "en").startswith("Not enough tasks"))


if __name__ == "__main__":
    unittest.main()
