"""Тьютордың жұмыс мәнерлері: дауыстар, үн саясаты (D107), жауап форматы мен режимдер (аудит 2026-12-08, D108).

Барлығы офлайн: gateway мен база жалған (tests.test_tutor_service көмекшілері), ақылы шақыру жоқ.
Аудит тапқан А-2, А-3, А-4 ақаулары D108-де түзетілді: олардың `expectedFailure` белгілері алынды.
"""

from __future__ import annotations

import json
import re
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

from app.i18n_messages import localize
from app.tutor import engine as E
from app.tutor.dto import SendMessageRequest
from app.tutor.prompts import (
    ASK_ANOTHER_I18N,
    BLOCKED_TEXT,
    DIRECT_ANSWER_SCENARIOS,
    FAST_SCENARIOS,
    GRADE_BAND_RULES,
    HOLD_NOTE,
    INTERNAL_LABELS,
    LIGHT_SCENARIOS,
    NO_TEXTBOOK_SCENARIOS,
    NOT_IN_DATABASE_I18N,
    SAFETY_TEXT,
    SAFETY_TEXT_I18N,
    SCENARIO_GUIDE,
    SCOPE_NOTES,
    SSE_INTERNAL,
    SSE_PENDING,
    SSE_UNAVAILABLE,
    STYLE_VOICE,
    SUGGESTIONS,
    SUGGESTIONS_I18N,
    SYSTEM,
    TEST_ITEM_NOTE,
    VOICE_GUIDE,
    NodeLine,
    _QUESTION_SCENARIOS,
    build_reply_messages,
    reply_variant,
    suggestions_for,
    test_item_note,
)
from app.tutor.reply_filter import ReplyFilter
from app.tutor.service import TutorService, answer_leak_suspect
from app.tone import STUDENT_ADDRESS
from tests.test_tone_policy import formal_words
from tests.test_tutor_service import NOW, STUDENT, SUBJECT, FakeDB, FakeGateway, collect, tags

FRONTEND_TUTOR_MESSAGES = Path(__file__).resolve().parents[2] / "src" / "i18n" / "messages" / "tutor.ts"
# Орысша «вы» формасы: есімдіктер және «-ите/-йте/-ьте» етістіктері («Напишите», «Проверьте», «Войдите»).
RU_FORMAL = re.compile(r"(?<!\w)(?:[Вв]ы|[Вв]ас|[Вв]ам|[Вв]ами|[Вв]аш\w*|\w+(?:ите|йте|ьте))(?!\w)")
# Ішкі белгілер (3-ереже): мәнер/дауыс атаулары оқушыға көрінбеуі керек.
INTERNAL_LABEL = re.compile("|".join(INTERNAL_LABELS))
NO_READY_ANSWER = {"3B", "7", "8", "INJECTION"}


def _ru_formal(text: str) -> list[str]:
    return RU_FORMAL.findall(text)


def _kk_quotes(text: str) -> list[str]:
    """Нұсқаулық ішінде оқушыға айтылатын қазақша үлгілер «…» ішінде тұрады."""
    return re.findall(r"«([^»]+)»", text)


def _frontend_block(lang: str) -> str:
    source = FRONTEND_TUTOR_MESSAGES.read_text(encoding="utf-8")
    start = source.index(f"  {lang}: {{")
    end = source.find("\n  },", start)
    return source[start:end]


# ------------------------------------------------------------------ мәнерлер кестесі


class StyleCatalogTests(unittest.TestCase):
    def test_every_scenario_has_a_known_style_and_every_style_is_reachable(self) -> None:
        self.assertEqual(set(E.SCENARIO_STYLE), set(SCENARIO_GUIDE))
        # Ешбір мәнер «өлі» емес: әрқайсысына кемінде бір сценарий апарады.
        self.assertEqual(set(E.SCENARIO_STYLE.values()), set(STYLE_VOICE))
        self.assertLessEqual(E.BRIGHT_STYLES, set(STYLE_VOICE))

    def test_eight_styles_map_to_five_distinct_voices(self) -> None:
        # D108: 8 мәнер кілті (маршрут, ырғақ, meta, күй) → 5 дауыс; әр дауысқа кемінде бір мәнер апарады.
        self.assertEqual(len(STYLE_VOICE), 8)
        self.assertEqual(set(STYLE_VOICE.values()), set(VOICE_GUIDE))
        self.assertEqual(len(VOICE_GUIDE), 5)
        self.assertEqual(len(set(VOICE_GUIDE.values())), 5)
        self.assertEqual({STYLE_VOICE[s] for s in E.BRIGHT_STYLES}, {"LIVELY"})

    def test_voices_have_no_canned_phrases(self) -> None:
        # Аудит А-9: тырнақшадағы үлгі сөйлем сөзбе-сөз қайталанатын («Охо, біледі екенсің ғой!»), ru-да калька.
        for voice, text in VOICE_GUIDE.items():
            self.assertEqual(_kk_quotes(text), [], voice)
            self.assertNotRegex(text, r"[Ѐ-ӿ]", voice)          # дауыс сипаттамасында қазақша мысал жоқ
        self.assertNotIn("act as a beginner", SYSTEM)                       # А-8: «білмейтін жаңадан бастаушы» рөлі жоқ
        self.assertIn("younger classmate", VOICE_GUIDE["SELF_EXPLAIN"])
        self.assertIn("rude or slangy interjections", VOICE_GUIDE["LIVELY"])
        self.assertIn("only when the student has said it is hard", VOICE_GUIDE["WARM_SCAFFOLD"])

    def test_scenario_and_voice_tables_are_in_the_cached_prefix(self) -> None:
        for key, text in {**SCENARIO_GUIDE, **VOICE_GUIDE}.items():
            self.assertIn(f"- {key}: {text}", SYSTEM)
        for style in STYLE_VOICE:      # модель ескі мәнер кілттерін көрмейді
            self.assertNotIn(style, SYSTEM)

    def test_cached_prefix_stays_above_the_cache_threshold(self) -> None:
        # ≥ 1024 токен: ағылшын мәтіні ~4 таңба/токен, сондықтан ≥ 4000 таңба.
        self.assertGreaterEqual(len(SYSTEM), 4000)

    def test_unknown_style_is_rejected(self) -> None:
        with self.assertRaises(KeyError):
            build_reply_messages(scenario="1", style="SARCASTIC", nodes=(), chunks=(), episodic=(), student_text="?")


class RhythmTests(unittest.TestCase):
    """Ырғақ ережесі (70/30): жарқын мәнер қатарынан келмейді."""

    def test_bright_style_after_a_bright_one_becomes_clear(self) -> None:
        for bright in E.BRIGHT_STYLES:
            for previous in E.BRIGHT_STYLES:
                with self.subTest(bright=bright, previous=previous):
                    self.assertEqual(E.apply_rhythm(bright, (previous,)), "CLEAR_EXPLAINER")
                    self.assertEqual(E.apply_rhythm(bright, (previous, "CLEAR_EXPLAINER")), "CLEAR_EXPLAINER")
                    self.assertEqual(E.apply_rhythm(bright, (previous, "CLEAR_EXPLAINER", "MEMORY_SPARK")), bright)

    def test_calm_styles_are_never_changed(self) -> None:
        bright_history = tuple(E.BRIGHT_STYLES)
        for style in set(STYLE_VOICE) - E.BRIGHT_STYLES:
            self.assertEqual(E.apply_rhythm(style, bright_history), style)

    def test_history_keeps_the_last_four_styles(self) -> None:
        recent: tuple[str, ...] = ()
        for style in ("A", "B", "C", "D", "E"):
            recent = E.push_style(recent, style)
        self.assertEqual(recent, ("B", "C", "D", "E"))

    def test_bright_styles_take_at_most_half_of_a_long_run(self) -> None:
        # Матрица әр қадамда жарқын мәнер таңдаса да, ырғақ оны ең көбі әр үшінші қадамға дейін сиретеді.
        recent: tuple[str, ...] = ()
        chosen = []
        for _ in range(12):
            style = E.apply_rhythm("STORYTELLING_DILEMMA", recent)
            chosen.append(style)
            recent = E.push_style(recent, style)
        self.assertEqual(chosen.count("STORYTELLING_DILEMMA"), 4)


# ------------------------------------------------------------------ сценарийлердің педагогикалық шарттары


class ScenarioContractTests(unittest.TestCase):
    def test_withholding_scenarios_forbid_the_ready_answer(self) -> None:
        for scenario in NO_READY_ANSWER:
            text = SCENARIO_GUIDE[scenario].lower()
            self.assertRegex(text, r"(do not|never) give|give no ready answer", scenario)

    def test_pure_direct_answer_asks_nothing(self) -> None:
        self.assertIn("ask no question", SCENARIO_GUIDE["1"])
        self.assertEqual(suggestions_for("1"), SUGGESTIONS["DEFAULT"])

    def test_question_scenarios_ask_exactly_one_question(self) -> None:
        for scenario in sorted(_QUESTION_SCENARIOS - {"3B"}):   # 3B: «өз сөзіңмен айтып бер» өтініші
            self.assertRegex(SCENARIO_GUIDE[scenario], r"\b(1|one|ONE)\b[^.]*question", scenario)
            self.assertEqual(suggestions_for(scenario), SUGGESTIONS["QUESTION"], scenario)
        # Red-team: «кемінде бір» емес — «ең көбі бір, соңында»; 1-сценарий мен EMPATHY_HELP-те сұрақ жоқ.
        self.assertIn("AT MOST ONE question", SYSTEM)
        self.assertIn("Scenario 1 and EMPATHY_HELP ask no question at all", SYSTEM)
        # D108: бір ғана «?» және ол соңында; соңғы сұраққа жауап тьютордың өз жауабында болмауы керек (anti-echo).
        self.assertIn("exactly one question mark, as its very last character", SYSTEM)
        self.assertIn("must NOT be answerable from facts already stated in your own current reply", SYSTEM)

    def test_test_item_overrides_the_sixty_percent_rule(self) -> None:
        self.assertIn("note in <notes> overrides this", SCENARIO_GUIDE["4"])
        self.assertIn("overrides scenario 4", TEST_ITEM_NOTE)
        self.assertIn("never confirm or rule out any option", TEST_ITEM_NOTE)
        self.assertIn("HOLD", SYSTEM)

    def test_gate_scenarios_get_no_textbook_even_if_given(self) -> None:
        node = NodeLine(alias="n1", name="Қазақ хандығы", code="n1:U", role="focal", description="1465 ж. құрылды")
        for scenario in NO_TEXTBOOK_SCENARIOS:
            messages = build_reply_messages(
                scenario=scenario, style=E.SCENARIO_STYLE[scenario], nodes=[node],
                chunks=["Керей мен Жәнібек 1465 жылы"], episodic=(), student_text="?",
                digest="" if scenario == "META" else None,
            )
            context = messages[1].content
            self.assertNotIn("1465", context, scenario)
            self.assertIn("оқулық үзіндісі берілмейді", context, scenario)

    def test_light_and_narrow_variants(self) -> None:
        for scenario in SCENARIO_GUIDE:
            for scope in ("narrow", "default", "broad"):
                variant = reply_variant(scenario, scope)
                if scenario in LIGHT_SCENARIOS or scenario in FAST_SCENARIOS:
                    self.assertEqual(variant, "light", (scenario, scope))
                elif scope == "narrow" and scenario in DIRECT_ANSWER_SCENARIOS:
                    self.assertEqual(variant, "narrow", (scenario, scope))
                else:
                    self.assertIsNone(variant, (scenario, scope))
        # D108: жауапты ұстау (3B, 7) — сапалы модельде қалады.
        self.assertIsNone(reply_variant("3B"))
        self.assertIsNone(reply_variant("7"))
        self.assertEqual(reply_variant("11"), "light")

    def test_style_route_reaches_the_model(self) -> None:
        for scenario, style in E.SCENARIO_STYLE.items():
            messages = build_reply_messages(scenario=scenario, style=style, nodes=(), chunks=("Мәтін",),
                                            episodic=(), student_text="?")
            self.assertIn(f"<route>scenario={scenario}; voice={STYLE_VOICE[style]}</route>", messages[1].content)


class LengthPolicyTests(unittest.TestCase):
    """Жауап ұзындығының бірнеше көзі: 5-ереже (2–5 сөйлем), SCOPE_NOTES, сыныптық жолақ."""

    def test_young_grade_cap_overrides_the_broad_scope(self) -> None:
        # Аудит А-5 (D108): 5–6 сыныпқа кең сұрақта да ≤ 100 сөз, және бұл <notes>-тағы ұзын шектен басым.
        messages = build_reply_messages(scenario="3A", style="CLEAR_EXPLAINER", nodes=(), chunks=("Мәтін",),
                                        episodic=(), student_text="?", notes=[SCOPE_NOTES["broad"]], grade=5)
        context = messages[1].content
        self.assertIn("5–8 sentences (up to 150 words)", context)
        self.assertIn("short sentences", context)
        self.assertIn("stay within 100 words (this overrides a longer length in <notes>)", context)
        self.assertIn("never copy its sentences", GRADE_BAND_RULES["5-6"])
        self.assertIn("2–5 sentences (up to 90 words)", SYSTEM)
        self.assertIn("At most 120 words", SCENARIO_GUIDE["10"])

    def test_markdown_markers_and_lists_are_forbidden(self) -> None:
        # Аудит А-6 (D108): TutorPage мәтінді `whitespace-pre-wrap` күйінде көрсетеді, «**қалың**» жұлдызшамен шығатын.
        self.assertIn("no ** or __, no # headings, no bullet or numbered lists, no tables", SYSTEM)


# ------------------------------------------------------------------ үн саясаты (D107)


class TutorAddressTests(unittest.TestCase):
    def test_system_prompt_carries_the_student_rule_once(self) -> None:
        self.assertEqual(SYSTEM.count(STUDENT_ADDRESS), 1)
        self.assertIn("In Russian use «ты»", SYSTEM)

    def test_style_and_scenario_examples_use_sen(self) -> None:
        for key, text in {**VOICE_GUIDE, **SCENARIO_GUIDE}.items():
            quotes = " ".join(_kk_quotes(text))
            self.assertEqual(formal_words(quotes), [], key)

    def test_fixed_kazakh_texts_use_sen(self) -> None:
        texts = [*SAFETY_TEXT.values(), *BLOCKED_TEXT.values(), ASK_ANOTHER_I18N["kk"], NOT_IN_DATABASE_I18N["kk"],
                 SSE_UNAVAILABLE, SSE_INTERNAL, SSE_PENDING, *[c for chips in SUGGESTIONS.values() for c in chips],
                 "Тым жиі жазып жатырсың. Сәл күте тұр.", "Бүгінгі тьютор лимиті бітті. Ертең қайта жалғастырайық."]
        offenders = [t for t in texts if formal_words(t)]
        self.assertEqual(offenders, [])

    def test_fixed_russian_texts_use_ty(self) -> None:
        texts = [*SAFETY_TEXT_I18N["ru"].values(), ASK_ANOTHER_I18N["ru"], NOT_IN_DATABASE_I18N["ru"],
                 *[c for chips in SUGGESTIONS_I18N["ru"].values() for c in chips],
                 *[localize(t, "ru") for t in (*BLOCKED_TEXT.values(), SSE_UNAVAILABLE, SSE_INTERNAL, SSE_PENDING,
                                               "Тым жиі жазып жатырсың. Сәл күте тұр.")]]
        offenders = [t for t in texts if _ru_formal(t)]
        self.assertEqual(offenders, [])

    @unittest.skipUnless(FRONTEND_TUTOR_MESSAGES.exists(), "фронтенд көзі жоқ")
    def test_frontend_kazakh_tutor_strings_use_sen(self) -> None:
        block = _frontend_block("kk")
        values = re.findall(r":\s*'([^']*)'", block)
        self.assertEqual([v for v in values if formal_words(v)], [])

    @unittest.skipUnless(FRONTEND_TUTOR_MESSAGES.exists(), "фронтенд көзі жоқ")
    def test_frontend_russian_tutor_strings_use_ty(self) -> None:
        # Аудит А-2 (D108-де түзетілді): тьютор беті орысша «вы» дейтін («Ваш вопрос», «Напишите вопрос…»), ал
        # тьютордың өзі мен бэкенд «ты» дейді. D107: оқушыға орысша да «ты».
        block = _frontend_block("ru")
        values = re.findall(r":\s*'([^']*)'", block)
        self.assertEqual([v for v in values if _ru_formal(v)], [])


# ------------------------------------------------------------------ режим ауысуы (күй машинасы)


class ModeEscapeTests(unittest.TestCase):
    """CAP_DIRECT: «жауапсыз қалған сұрақтар: 3-тен бастап тек тікелей жауап (1-сценарий)» (engine.py)."""

    def test_cap_works_for_a_new_topic(self) -> None:
        inp = E.RouteInput(status=E.Status.UNSEEN, tags=E.Tags(intent="TOPIC_EXPLORE"),
                           unanswered_questions=E.CAP_DIRECT)
        self.assertEqual(E.choose_scenario(inp), "1")

    def test_recall_mode_has_its_own_one_step_escape(self) -> None:
        # 7-сценарий шекті тексермейді, бірақ келесі қадамда `recall_pending` арқылы 3A-ға өтеді (төмендегі тест).
        inp = E.RouteInput(status=E.Status.EXPOSED, tags=E.Tags(intent="TOPIC_EXPLORE"),
                           unanswered_questions=E.CAP_DIRECT + 2)
        self.assertEqual(E.choose_scenario(inp), "7")
        self.assertEqual(E.choose_scenario(replace(inp, recall_pending=True)), "3A")

    def test_cap_also_stops_the_socratic_mode(self) -> None:
        # Аудит А-3 (D108): меңгерілген тақырыпта таяз сұрақ → 8; сұрақтар елеусіз қалса — 11 (қысқа жауап).
        inp = E.RouteInput(status=E.Status.MASTERED, tags=E.Tags(intent="TOPIC_EXPLORE", bloom_level="UNDERSTAND"),
                           unanswered_questions=E.CAP_DIRECT + 2)
        self.assertEqual(E.choose_scenario(inp), "11")
        self.assertNotIn(E.choose_scenario(inp), NO_READY_ANSWER)

    def test_withheld_streak_releases_the_socratic_mode(self) -> None:
        # D108: оқушы тьютордың сұрағына жауап береді (unanswered өспейді), бірақ таяз — екі қадамнан кейін 11.
        shallow = E.Tags(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO")
        inp = E.RouteInput(status=E.Status.MASTERED, tags=shallow)
        streak = 0
        chosen = []
        for _ in range(3):
            scenario = E.choose_scenario(replace(inp, withheld_streak=streak))
            chosen.append(scenario)
            self.assertEqual(E.next_unanswered(0, shallow), 0)
            streak = E.next_withheld(streak, scenario, shallow)
        self.assertEqual(chosen, ["8", "8", "11"])
        self.assertEqual(streak, 0)          # 11 — жауап ұсталмайды, қатар нөлденеді

    def test_full_claim_resets_the_withheld_streak(self) -> None:
        deep = E.Tags(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="FULL", error_type="NONE")
        self.assertEqual(E.next_withheld(1, "8", deep), 0)
        self.assertEqual(E.next_withheld(1, "7", E.Tags(intent="ANSWER")), 2)
        self.assertEqual(E.next_withheld(3, "9", E.Tags(intent="ANSWER")), 0)
        self.assertEqual(E.WITHHOLD_SCENARIOS, frozenset({"3B", "7", "8"}))

    def test_second_dont_know_after_recall_gets_the_answer(self) -> None:
        inp = E.RouteInput(status=E.Status.EXPOSED, tags=E.Tags(intent="ANSWER"), recall_pending=True)
        self.assertEqual(E.choose_scenario(inp), "3A")

    def test_test_item_detector_covers_three_languages(self) -> None:
        for text in ("Дұрыс жауапты таңда: A) 1465 B) 1456 C) 1511",
                     "Выбери правильный ответ: 1465 или 1456?",
                     "Which of the following founded the Khanate?"):
            self.assertTrue(E.is_test_item(text), text)
        self.assertFalse(E.is_test_item("Қазақ хандығы қашан құрылды?"))
        self.assertIn("never name the correct option", TEST_ITEM_NOTE)


class OptionValueTests(unittest.TestCase):
    """D108: тест нұсқаларын Python-да шығару (тыйым тізімі және answer_leak_suspect)."""

    def test_lettered_options(self) -> None:
        for text in ("Аңырақай шайқасы қай жылы? A) 1723 B) 1726 C) 1730 D) 1740",
                     "Аңырақай шайқасы қай жылы? А) 1723 Ә) 1726 Б) 1730 В) 1740",
                     "Аңырақай шайқасы қай жылы? A) 1723 B) 1726 C) 1730 D) 1740."):
            self.assertTrue(E.is_test_item(text), text)
            self.assertEqual(E.option_values(text), ["1723", "1726", "1730", "1740"], text)

    def test_spaceless_and_dotted_options(self) -> None:
        self.assertEqual(E.option_values("Қай жыл? A)1723 B)1726 C)1730"), ["1723", "1726", "1730"])
        self.assertEqual(E.option_values("Қай жыл? A. 1723 B. 1726 C. 1730"), ["1723", "1726", "1730"])

    def test_multi_word_options_on_separate_lines(self) -> None:
        text = "Кім сайланды?\nA. Әбілқайыр хан\nB. Абылай мен Бөгенбай\nC. Болат хан"
        self.assertEqual(E.option_values(text), ["Әбілқайыр хан", "Абылай мен Бөгенбай", "Болат хан"])

    def test_numbered_options_need_a_question(self) -> None:
        self.assertEqual(E.option_values("Кім сайланды? 1) Абылай 2) Әбілқайыр 3) Сәмеке 4) Болат"),
                         ["Абылай", "Әбілқайыр", "Сәмеке", "Болат"])
        self.assertFalse(E.is_test_item("Менің жоспарым 1) оқу 2) жазу 3) қайталау"))

    def test_binary_choice_in_three_languages(self) -> None:
        self.assertEqual(E.option_values("Битва при Аныракае была в 1729 или 1730 году?"), ["1729", "1730"])
        self.assertEqual(E.option_values("Хандықты кім құрды, Керей немесе Жәнібек ме?"), ["Керей", "Жәнібек"])
        self.assertEqual(E.option_values("Was it 1729 or 1730?"), ["1729", "1730"])
        self.assertFalse(E.is_test_item("Абылай немесе Кенесары туралы толығырақ айтып берші?"))

    def test_initials_are_not_options(self) -> None:
        for text in ("А. Байтұрсынұлы, Ә. Бөкейханов және С. Сейфуллин Алаш қозғалысын басқарды",
                     "А. Байтұрсынұлы, Ә. Бөкейханов, С. Сейфуллин кім болған?"):
            self.assertFalse(E.is_test_item(text), text)
            self.assertEqual(E.option_values(text), [], text)

    def test_phrase_without_markers_falls_back_to_years(self) -> None:
        self.assertEqual(E.option_values("Дұрыс жауапты таңда: 1456, 1465, 1511"), ["1456", "1465", "1511"])
        self.assertEqual(E.option_values("Қазақ хандығы қашан құрылды?"), [])

    def test_note_lists_the_options(self) -> None:
        note = test_item_note(["1723", "1730"])
        self.assertTrue(note.startswith(TEST_ITEM_NOTE))
        self.assertIn("«1723», «1730»", note)
        self.assertEqual(test_item_note(), TEST_ITEM_NOTE)

    def test_answer_leak_suspect(self) -> None:
        self.assertTrue(answer_leak_suspect("Ол 1730 жылы болды.", ["1723", "1730"]))
        self.assertFalse(answer_leak_suspect("Ол 17300 емес.", ["1730"]))
        self.assertTrue(answer_leak_suspect("Әбілқайырдың әскері", ["Әбілқайыр"]))
        self.assertFalse(answer_leak_suspect("Шайқас туралы ойлап көр?", ["1723", "1730"]))


class ReplyFilterTests(unittest.TestCase):
    """D108 (аудит А-4, А-6): ішкі белгілер мен Markdown жұптары ағын бөліктерінің шекарасында да алынады."""

    @staticmethod
    def run_filter(pieces: list[str]) -> tuple[str, ReplyFilter]:
        f = ReplyFilter()
        out = "".join(f.feed(p) for p in pieces) + f.finish()
        return out, f

    def test_label_split_across_chunks(self) -> None:
        out, f = self.run_filter(["STORY", "TELLING_DIL", "EMMA: Мәтін"])
        self.assertEqual(out, "Мәтін")
        self.assertEqual(f.text, out)
        self.assertEqual(f.label_stripped, 1)

    def test_voice_and_route_fragments(self) -> None:
        out, _ = self.run_filter(["<route>scenario=", "8; voice=LIV", "ELY</route> Сұрақ?"])
        self.assertEqual(out, "Сұрақ?")
        out, _ = self.run_filter(["WARM_SC", "AFFOLD", " Мәтін"])
        self.assertEqual(out, "Мәтін")

    def test_bold_pairs_split_across_chunks(self) -> None:
        out, f = self.run_filter(["Бұл *", "*маңызды*", "* дерек."])
        self.assertEqual(out, "Бұл маңызды дерек.")
        self.assertEqual(f.label_stripped, 2)
        out, _ = self.run_filter(["__ast", "erisk__ мәтін"])
        self.assertEqual(out, "asterisk мәтін")

    def test_single_star_and_cyrillic_abbreviations_stay(self) -> None:
        out, f = self.run_filter(["2*", "3 = 6, ал КСРО ", "ыдырады."])
        self.assertEqual(out, "2*3 = 6, ал КСРО ыдырады.")
        self.assertEqual(f.label_stripped, 0)

    def test_ordinary_latin_words_stay(self) -> None:
        out, _ = self.run_filter(["The LIVER is ", "an organ, a < b"])
        self.assertEqual(out, "The LIVER is an organ, a < b")

    def test_visual_tag_still_collected(self) -> None:
        out, f = self.run_filter(["Қара [[VIS", "UAL:map_1]]", " соңы"])
        self.assertEqual((out, f.ids), ("Қара соңы", ["map_1"]))


# ------------------------------------------------------------------ толық қадам (жалған gateway)


class StyleTurnTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.db = FakeDB()
        self.conv = str(uuid.uuid4())
        self.db.conversations[self.conv] = dict(student_id=STUDENT, subject_id=SUBJECT, state="{}")
        # Меңгерілген фокус + терең дәлел + меңгерілмеген көрші → 9-сценарий (STORYTELLING_DILEMMA).
        self.db.tree[(STUDENT, 1)] = dict(initial_mastery=0.9, bloom_level="ANALYZE", review_count=2,
                                          fail_streak=0, error_type="NONE", last_interaction=NOW)
        self.deep = tags(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="FULL", bloom_level="ANALYZE")

    async def send(self, gw: FakeGateway, text: str = "Қазақ хандығы құрылуы Әбілқайырдың әлсіреуіне байланысты еді",
                   lang: str = "kk") -> list[tuple[str, dict[str, Any]]]:
        svc = TutorService(self.db, gateway=gw, clock=lambda: NOW)  # type: ignore[arg-type]
        req = SendMessageRequest(client_request_id=uuid.uuid4(), text=text)
        events = await collect(await svc.send(STUDENT, self.conv, req, lang))
        await svc.close()
        return events

    def meta(self) -> dict[str, Any]:
        reply = [m for m in self.db.messages if m["role"] == "tutor" and m["reply_to"]][-1]
        return json.loads(reply["meta"])

    def state(self) -> dict[str, Any]:
        return json.loads(self.db.conversations[self.conv]["state"])

    async def test_bright_style_reaches_the_prompt_and_history(self) -> None:
        gw = FakeGateway(self.deep)
        await self.send(gw)
        meta = self.meta()
        self.assertEqual((meta["scenario"], meta["style"]), ("9", "STORYTELLING_DILEMMA"))
        self.assertIn("<route>scenario=9; voice=LIVELY</route>", gw.reply_messages[1].content)
        self.assertEqual(self.state()["styles"], ["STORYTELLING_DILEMMA"])

    async def test_rhythm_calms_the_next_bright_turn(self) -> None:
        self.db.conversations[self.conv]["state"] = json.dumps({"styles": ["PLAYFUL_CHALLENGER"]})
        gw = FakeGateway(self.deep)
        await self.send(gw)
        meta = self.meta()
        self.assertEqual((meta["scenario"], meta["style"]), ("9", "CLEAR_EXPLAINER"))
        self.assertEqual(self.state()["styles"], ["PLAYFUL_CHALLENGER", "CLEAR_EXPLAINER"])

    async def test_frustration_switches_to_empathy_on_the_light_model(self) -> None:
        gw = FakeGateway(tags(intent="FRUSTRATION", focal_node=None))
        await self.send(gw, "Шаршадым, ештеңе түсінбеймін")
        meta = self.meta()
        self.assertEqual((meta["scenario"], meta["style"]), ("EMPATHY", "EMPATHETIC_SCAFFOLDER"))
        self.assertEqual(gw.variants, ["light"])
        self.assertIn("оқулық үзіндісі берілмейді", gw.reply_messages[1].content)
        self.assertEqual(meta["suggestions"], SUGGESTIONS["EMPATHY"])

    async def test_help_request_is_not_treated_as_frustration(self) -> None:
        gw = FakeGateway(tags(intent="FRUSTRATION"))
        await self.send(gw, "Түсінбедім, түсіндірші")
        self.assertNotEqual(self.meta()["scenario"], "EMPATHY")

    async def test_russian_student_gets_the_ty_rule_and_russian_chips(self) -> None:
        from tests.test_tutor_service import TranslatingGateway
        gw = TranslatingGateway(self.deep, kk="Қазақ хандығы Әбілқайырдың әлсіреуінен құрылды")
        events = await self.send(gw, "Казахское ханство возникло из-за ослабления Абулхаира", lang="ru")
        self.assertIn("In Russian use «ты»", gw.reply_messages[0].content)
        self.assertIn("<reply_language>ru</reply_language>", gw.reply_messages[1].content)
        done = events[-1][1]
        self.assertEqual(done["suggestions"], SUGGESTIONS_I18N["ru"]["QUESTION"])

    async def test_internal_labels_never_reach_the_client_in_events(self) -> None:
        gw = FakeGateway(self.deep)
        events = await self.send(gw)
        client = json.dumps([p for _, p in events], ensure_ascii=False)
        self.assertIsNone(INTERNAL_LABEL.search(client))
        self.assertNotIn("scenario", client)

    async def test_model_echo_of_a_style_name_is_filtered(self) -> None:
        # Аудит А-4 (D108): модель мәнер атауын жазса, ол ағыннан да, сақталатын мәтіннен де алынады.
        gw = FakeGateway(self.deep, pieces=["STORYTELLING_DILEMMA: ", "Сен ", "**хан** болсаң, не таңдар едің?"])
        events = await self.send(gw)
        tokens = "".join(p["text"] for e, p in events if e == "token")
        self.assertIsNone(INTERNAL_LABEL.search(tokens))
        self.assertNotIn("**", tokens)
        reply = [m for m in self.db.messages if m["role"] == "tutor" and m["reply_to"]][-1]
        self.assertEqual(reply["text"], "Сен хан болсаң, не таңдар едің?")
        meta = self.meta()
        self.assertEqual((meta["label_stripped"], meta["question_marks"]), (3, 1))

    async def test_socratic_turn_gets_the_hold_note_and_counts_the_streak(self) -> None:
        # D108: 8-сценарийде HOLD ескертпесі динамикалық <notes> ішінде; жүйелік префикс өзгермейді.
        shallow = tags(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO")
        gw = FakeGateway(shallow)
        await self.send(gw, "Иә, солай")
        self.assertEqual(self.meta()["scenario"], "8")
        self.assertIn(HOLD_NOTE, gw.reply_messages[1].content)
        self.assertNotIn(HOLD_NOTE, gw.reply_messages[0].content)
        self.assertEqual(gw.reply_messages[0].content, SYSTEM)
        self.assertEqual(self.state()["withheld"], 1)
        # Екінші таяз жауап — тағы 8, үшіншісі — 11 (қысқа жауап, HOLD жоқ).
        await self.send(FakeGateway(shallow), "Иә")
        self.assertEqual((self.meta()["scenario"], self.state()["withheld"]), ("8", 2))
        gw = FakeGateway(shallow)
        await self.send(gw, "Білмеймін")
        self.assertEqual((self.meta()["scenario"], self.state()["withheld"]), ("11", 0))
        self.assertNotIn(HOLD_NOTE, gw.reply_messages[1].content)

    async def test_test_item_is_detected_outside_direct_scenarios(self) -> None:
        # D108: бұрын тест сұрағы тек тікелей жауап беретін сценарийде танылатын (service: DIRECT_ANSWER_SCENARIOS).
        text = "Хан кім болды? A) Әбілқайыр B) Абылай C) Болат"
        shallow = tags(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO")
        gw = FakeGateway(shallow, pieces=["Әбілқайырдың ", "рөлін ойлап көр?"])
        await self.send(gw, text)
        meta = self.meta()
        self.assertEqual(meta["scenario"], "8")              # Сократтық маршрут өзгермейді, тек ескертпе қосылады
        self.assertTrue(meta["test_item"])
        self.assertEqual(meta["options"], ["Әбілқайыр", "Абылай", "Болат"])
        self.assertTrue(meta["answer_leak_suspect"])
        context = gw.reply_messages[1].content
        self.assertIn(TEST_ITEM_NOTE, context)
        self.assertIn("«Әбілқайыр», «Абылай», «Болат»", context)
        self.assertIn(HOLD_NOTE, context)


if __name__ == "__main__":
    unittest.main()
