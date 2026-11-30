"""D103, 1-фаза: тілдің жолы, қате хабарламаларының каталогы, аударма көмекшісі.

LLM де, дерекқор да жоқ: gateway жалған. Басты талап — kk-да ештеңе өзгермейді және ешқандай шақыру болмайды.
"""

from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import translate as T
from app.i18n_messages import localize, localize_body, register
from app.lang import lang_of, normalize_lang
from app.llm_gateway import LLMUnavailableError, Task, load_config


def run(coro):
    return asyncio.run(coro)


class FakeGateway:
    """`complete` шақыруларын санайды; `reply(messages, schema)` жауапты құрайды."""

    def __init__(self, reply=None, *, error: Exception | None = None, outcome: str = "ok") -> None:
        self.calls: list[tuple] = []
        self.reply = reply
        self.error = error
        self.outcome = outcome

    async def complete(self, task, prompt, messages, *, schema=None, variant=None):
        self.calls.append((task, prompt.id, variant))
        if self.error is not None:
            raise self.error
        text, parsed = self.reply(messages, schema) if self.reply else ("", None)
        return SimpleNamespace(text=text, parsed=parsed, outcome=self.outcome, cost_usd=0.001, model="small")


class LangTests(unittest.TestCase):
    def test_normalize(self) -> None:
        for raw, lang in (("ru", "ru"), ("RU", "ru"), ("ru-RU", "ru"), (" en_US ", "en"), ("kk", "kk"),
                          ("de", "kk"), ("", "kk"), (None, "kk"), (5, "kk")):
            self.assertEqual(normalize_lang(raw), lang, raw)

    def test_only_x_lang_counts_accept_language_is_ignored(self) -> None:
        # Браузер Accept-Language-ты әрқашан жібереді: тіл таңдамаған оқушының қазақ ағыны өзгермеуі керек.
        self.assertEqual(lang_of(SimpleNamespace(headers={"Accept-Language": "ru-RU,ru;q=0.9"})), "kk")
        self.assertEqual(lang_of(SimpleNamespace(headers={"X-Lang": "en"})), "en")
        self.assertEqual(lang_of(object()), "kk")


class MessageCatalogTests(unittest.TestCase):
    def test_kk_and_unknown_messages_are_untouched(self) -> None:
        self.assertEqual(localize("Табылмады.", "kk"), "Табылмады.")
        self.assertEqual(localize("Каталогта жоқ хабарлама.", "ru"), "Каталогта жоқ хабарлама.")
        self.assertEqual(localize("Табылмады.", "ru"), "Не найдено.")
        self.assertEqual(localize("Табылмады.", "en"), "Not found.")

    def test_templates_fill_values_and_known_words(self) -> None:
        register({"Тест: {found} / {needed} {unit}.": {"ru": "Тест: {found} / {needed} {unit}.",
                                                      "en": "Test: {found} / {needed} {unit}."}},
                 words={"сұрақ": {"ru": "вопросов", "en": "questions"}})
        self.assertEqual(localize("Тест: 4 / 10 сұрақ.", "en"), "Test: 4 / 10 questions.")
        self.assertEqual(localize("Тест: 4 / 10 сұрақ.", "kk"), "Тест: 4 / 10 сұрақ.")

    def test_body_keeps_code_and_details(self) -> None:
        body = {"error": {"code": "NOT_FOUND", "message": "Табылмады.", "details": {"x": 1}}}
        self.assertEqual(localize_body(body, "ru"), {"error": {"code": "NOT_FOUND", "message": "Не найдено.",
                                                               "details": {"x": 1}}})

    def test_services_localize_errors_by_header(self) -> None:
        from app.games.api import install
        from app.games.errors import GamesError

        app = FastAPI()
        install(app)

        @app.get("/boom")
        async def boom():
            raise GamesError(404, "NOT_FOUND", "Табылмады.")

        client = TestClient(app)
        kk = client.get("/boom").json()["error"]
        ru = client.get("/boom", headers={"X-Lang": "ru"}).json()["error"]
        self.assertEqual((kk["code"], kk["message"]), ("NOT_FOUND", "Табылмады."))   # header жоқ — бұрынғыдай
        self.assertEqual((ru["code"], ru["message"]), ("NOT_FOUND", "Не найдено."))


class QueryTranslationTests(unittest.TestCase):
    def setUp(self) -> None:
        T.reset_query_cache()
        self.gateway = FakeGateway(lambda messages, schema: ("«Абылай хан»\n", None))

    def test_kk_bypasses_completely(self) -> None:
        self.assertEqual(run(T.translate_query_to_kk("Абылай хан кім?", "kk", gateway=self.gateway)), "Абылай хан кім?")
        self.assertEqual(self.gateway.calls, [])

    def test_kazakh_text_in_a_russian_ui_is_not_translated(self) -> None:
        self.assertEqual(run(T.translate_query_to_kk("Абылай хан қашан туған?", "ru", gateway=self.gateway)),
                         "Абылай хан қашан туған?")
        self.assertEqual(self.gateway.calls, [])

    def test_ru_translates_once_then_cache(self) -> None:
        for _ in range(2):
            self.assertEqual(run(T.translate_query_to_kk("Кто такой  Абылай хан?", "ru", gateway=self.gateway)),
                             "Абылай хан")
        self.assertEqual(self.gateway.calls, [(Task.TRANSLATION, T.QUERY_PROMPT_REF.id, T.QUERY_VARIANT)])

    def test_failure_or_truncation_returns_the_original(self) -> None:
        down = FakeGateway(error=LLMUnavailableError("down"))
        self.assertEqual(run(T.translate_query_to_kk("Who was Abylai Khan?", "en", gateway=down)), "Who was Abylai Khan?")
        cut = FakeGateway(lambda m, s: ("Абылай", None), outcome="truncated")
        self.assertEqual(run(T.translate_query_to_kk("Who was Abylai?", "en", gateway=cut)), "Who was Abylai?")


def question(qid="11111111-1111-1111-1111-111111111111", stem="Абылай хан 1711 жылы туды ма?"):
    return T.SourceQuestion(
        qid, {"stem": stem, "options": [{"id": "a", "text": "Иә"}, {"id": "b", "text": "Жоқ, 1712"}],
              "image": "x.png"},
        explanation="Абылай 1711 жылы туған. ![карта](https://x/map.png)", era="Қазақ хандығы", subtopic=None)


def echo(prefix: str, mutate=None):
    """Жалған аудармашы: әр мәтінге `prefix` қосады (сандар мен тегтер сақталады); `mutate` — бұзу үшін."""
    def reply(messages, schema):
        payload = json.loads(messages[-1].content.split("\n", 1)[1].rsplit("\n", 1)[0])
        items = [{"key": item["key"], "texts": [f"{prefix} {text}" for text in item["texts"]]}
                 for item in payload["items"]]
        if mutate:
            items = mutate(items)
        return "", schema.model_validate({"items": items})
    return reply


class QuestionTranslationTests(unittest.TestCase):
    def test_kk_makes_no_call(self) -> None:
        gateway = FakeGateway(echo("RU"))
        report = run(T.translate_questions([question()], "kk", gateway=gateway))
        self.assertEqual((report.items, gateway.calls), ([], []))

    def test_only_text_is_translated_ids_numbers_and_images_stay(self) -> None:
        gateway = FakeGateway(echo("EN"))
        report = run(T.translate_questions([question()], "en", gateway=gateway))
        self.assertEqual(len(report.items), 1)
        item = report.items[0]
        self.assertEqual(item.lang, "en")
        self.assertEqual([o["id"] for o in item.content["options"]], ["a", "b"])     # id-лер өзгермейді
        self.assertEqual(item.content["image"], "x.png")                              # техникалық өріс
        self.assertTrue(item.content["stem"].startswith("EN ") and "1711" in item.content["stem"])
        self.assertIn("![карта](https://x/map.png)", item.explanation)                # сурет тегі сол күйі
        self.assertEqual((item.era, item.subtopic), ("EN Қазақ хандығы", None))
        self.assertEqual(gateway.calls, [(Task.TRANSLATION, T.QUESTIONS_PROMPT_REF.id, T.QUESTIONS_VARIANT)])

    def test_changed_numbers_or_count_are_rejected(self) -> None:
        def change_year(items):
            items[0]["texts"][0] = items[0]["texts"][0].replace("1711", "1771")
            return items

        report = run(T.translate_questions([question()], "ru", gateway=FakeGateway(echo("RU", change_year))))
        self.assertEqual((report.items, report.rejected), ([], 1))

        def drop_one(items):
            items[0]["texts"] = items[0]["texts"][:-1]
            return items

        report = run(T.translate_questions([question()], "ru", gateway=FakeGateway(echo("RU", drop_one))))
        self.assertEqual((report.items, report.rejected), ([], 1))

    def test_lost_image_tag_is_rejected(self) -> None:
        def lose_tag(items):
            items[0]["texts"] = [t.replace("⟦IMG1⟧", "") for t in items[0]["texts"]]
            return items

        report = run(T.translate_questions([question()], "ru", gateway=FakeGateway(echo("RU", lose_tag))))
        self.assertEqual(report.rejected, 1)

    def test_large_sets_are_split_into_batches(self) -> None:
        many = [question(qid=f"{i:08d}-0000-0000-0000-000000000000", stem="Сұрақ " + "ұзын мәтін " * 300 + str(i))
                for i in range(6)]
        gateway = FakeGateway(echo("RU"))
        report = run(T.translate_questions(many, "ru", gateway=gateway))
        self.assertGreater(len(gateway.calls), 1)
        self.assertEqual(len(report.items), 6)

    def test_gateway_failure_keeps_kazakh(self) -> None:
        report = run(T.translate_questions([question()], "ru", gateway=FakeGateway(error=LLMUnavailableError("x"))))
        self.assertEqual((report.items, report.rejected), ([], 1))


class GatewayRouteTests(unittest.TestCase):
    def test_translation_route_is_small_and_fast(self) -> None:
        route = load_config().route(Task.TRANSLATION)
        self.assertEqual(route.model, "small")
        self.assertLessEqual(route.timeout_s, 10)
        self.assertEqual(load_config().route(Task.TRANSLATION, "questions").max_output_tokens, 8000)


if __name__ == "__main__":
    unittest.main()
