"""D106: емтихан сұрақтарындағы жауапты ашатын белгілер және гибрид/диалог бағалауы.

Мысалдар — 2026-12-02 сессияларындағы нақты сұрақтар: қате қадам «Сондықтан…» деп басталды, шын/жалған
тұжырымның 12-сі де жалған еді, беташардың реті аталу ретінен құрылды, сәйкестендіру кілті бір мәнді емес еді.
"""

from __future__ import annotations

import random
import unittest
from collections import Counter

from app.examiner.bank.formats import (
    ErrorStepGen,
    MatchingGen,
    SequenceGen,
    TrueFalseFixGen,
    error_step_plan,
)
from app.examiner.bank.pipeline import RequestRecord, error_position_problems
from app.examiner.bank.prompts import GenerationTask, generation_messages, generation_prompt_ref
from app.examiner.session.ai_grader import _grading_messages
from app.examiner.session.dialog import MAX_DIALOG_TURNS, build_dialog_messages

COMMON = {"ecd_skill": "Дағды", "evidence": "Дәлел", "support_quote": "Оқулықтан алынған ұзын дәйексөз сөйлемі."}
RUBRIC_3 = [{"score": 0, "criteria": "Қате", "required_facts": []},
            {"score": 1, "criteria": "Жартылай", "required_facts": ["ислам"]},
            {"score": 2, "criteria": "Дұрыс", "required_facts": ["ислам", "тәңір"]}]


def error_step(steps: list[str], error_index: int) -> ErrorStepGen:
    return ErrorStepGen.model_validate({"stem": "Оқушының пайымдауындағы қате қадамды табыңыз.", "steps": steps,
                                        "error_index": error_index, "correction": "Түзетілген қадам.", **COMMON})


CONCLUSION_CUE = "Т6: тек қате қадам «Сондықтан», «Демек» сияқты қорытынды сөзден басталады"


class ErrorStepCueTests(unittest.TestCase):
    def test_only_the_wrong_step_starts_with_a_conclusion_word(self) -> None:
        resettlement = [
            "1866 жылы Батыс Сібір Бас басқармасы шаруалардың өз беттерімен қоныс аударуына рұқсат етті.",
            "Қоныс аударушылар алдымен жер көріп қайтушыларды жіберіп, қолайлы жерді таңдады.",
            "Жердің құнарлы екенін анықтаған соң, олар ұзақ мерзімді жалға алу келісімшарттарын жасасты.",
            "Сондықтан бұл жерлер кейін бұрынғы иелерінде қалып, қоныс аударушыларға берілмеді.",
        ]
        self.assertIn(CONCLUSION_CUE, error_step(resettlement, 3).problems())
        land = [
            "Патша үкіметі қоныс аудару басқармаларына қазақтардың шұрайлы жерлерін алуға құқық берді.",
            "Соның нәтижесінде шаруалар ең жақсы жерлерге орналасты, ал қазақтар құнарлы аймақтарда қалды.",
            "Жерден ығыстырылған қазақтар мен шаруалар арасында жанжалдар туды.",
            "Кей жерлерде бұл қарулы қақтығысқа алып келді.",
        ]
        self.assertIn(CONCLUSION_CUE, error_step(land, 1).problems())

    def test_conclusion_words_in_correct_steps_hide_the_cue(self) -> None:
        yurt = [
            "Киіз үйдің көлемі кереге қанаттарының санына байланысты.",
            "Алты, сегіз, он, тіпті отыз қанатты киіз үйлер болған.",
            "Демек, қанаты аз киіз үйдің көлемі де кіші болады.",
            "Сондықтан алты қанатты киіз үй сегіз қанатты киіз үйден үлкен болады.",
        ]
        self.assertNotIn(CONCLUSION_CUE, error_step(yurt, 3).problems())
        self.assertNotIn(CONCLUSION_CUE, error_step(yurt, 1).problems())  # қате қадам қорытынды емес

    def test_plan_spreads_the_wrong_step_over_positions_two_to_n(self) -> None:
        plans = [error_step_plan(f"req-{i}") for i in range(4000)]
        self.assertEqual(error_step_plan("req-7"), error_step_plan("req-7"))
        self.assertEqual({count for count, _ in plans}, {4, 5})
        for count in (4, 5):
            positions = Counter(position for n, position in plans if n == count)
            self.assertEqual(set(positions), set(range(2, count + 1)))
            share = max(positions.values()) / sum(positions.values())
            self.assertLess(share, 1 / (count - 1) + 0.05)

    def test_prompt_carries_the_plan_and_the_pipeline_enforces_it(self) -> None:
        task = GenerationTask("error_step", 2, "X1", "Қазақстан тарихы, 8-сынып", "5", "Қоныс аудару",
                              error_step=(4, 3))
        request_text = generation_messages(task, "мәтін")[-1].content
        self.assertIn('"қадам_саны": 4', request_text)
        self.assertIn('"қате_қадам": 3', request_text)

        record = RequestRecord("req-1", "b", "s", "t", 2, "error_step", "X1", ("c1",))
        _, position = error_step_plan("req-1")
        version = generation_prompt_ref("error_step").version
        steps = [f"Қадам {i} мәтіні." for i in range(1, 6)]
        self.assertEqual(error_position_problems(record, error_step(steps, position - 1), version), [])
        wrong = (position % 4) + 1 if position != 1 else 2
        self.assertTrue(error_position_problems(record, error_step(steps, wrong - 1), version))
        # Ереже енгенге дейінгі промпт (орны берілмеген) тексерілмейді.
        self.assertEqual(error_position_problems(record, error_step(steps, wrong - 1), "old+old"), [])


class TrueFalseTests(unittest.TestCase):
    @staticmethod
    def gen(statement: str, correction: str) -> TrueFalseFixGen:
        return TrueFalseFixGen.model_validate({
            "stem": "Тұжырымның дұрыс немесе қате екенін анықтаңыз.", "statement": statement, "is_true": False,
            "correction": correction, "rubric": RUBRIC_3, **COMMON})

    def test_half_of_the_packages_are_true_statements(self) -> None:
        gen = self.gen("Бидай ұнынан нан, бауырсақ және тары көже әзірленді.",
                       "Бидай ұнынан нан, бауырсақ және бидай көже әзірленді.")
        self.assertEqual(gen.problems(), [])
        packages = [gen.to_package(random.Random(seed)) for seed in range(400)]
        true_share = sum(p.key["is_true"] for p in packages) / len(packages)
        self.assertGreater(true_share, 0.4)
        self.assertLess(true_share, 0.6)
        shown = next(p for p in packages if p.key["is_true"])
        self.assertEqual(shown.content["statement"], "Бидай ұнынан нан, бауырсақ және бидай көже әзірленді.")
        self.assertEqual(shown.key["correction"], "")
        hidden = next(p for p in packages if not p.key["is_true"])
        self.assertEqual(hidden.content["statement"], "Бидай ұнынан нан, бауырсақ және тары көже әзірленді.")

    def test_fragment_correction_is_never_shown_as_a_statement(self) -> None:
        gen = self.gen("Қазақ хандығы 1456 жылы құрылды.", "1465 жылы")
        self.assertFalse(any(gen.to_package(random.Random(seed)).key["is_true"] for seed in range(50)))

    def test_absolute_word_only_in_the_false_statement(self) -> None:
        cue = "Т6: «тек», «барлық» сияқты сөз тек қате тұжырымда (түзетуде жоқ)"
        bad = self.gen("XV–XVII ғасырларда қазақтар тек исламды ұстанды.",
                       "XV–XVII ғасырларда қазақтар исламмен қатар тәңіршілдік дәстүрлерін де ұстанды.")
        self.assertIn(cue, bad.problems())
        kept = self.gen("Ру-тайпалық жасақтың басында тек хан тұрды.", "Ру-тайпалық жасақтың басында тек рубасы тұрды.")
        self.assertNotIn(cue, kept.problems())


ORDER_CUE = "Т7: support_quote-та реттің дәлелі жоқ (жыл, «кейін», «алдымен»…): рет тек аталу ретіне сүйенеді"


class SequenceEvidenceTests(unittest.TestCase):
    @staticmethod
    def gen(quote: str) -> SequenceGen:
        return SequenceGen.model_validate({
            "stem": "Ретімен орналастырыңыз.", "steps": ["Келіннің беті ашылды", "Жаңа жұрты таныстырылды",
                                                      "Өсиет айтылды"], **{**COMMON, "support_quote": quote}})

    def test_mention_order_is_rejected(self) -> None:
        quote = ("Беташарда келіннің беті ашылып, жаңа жұрты таныстырылды. Инабатты, ибалы, жақсы келін болуға "
                 "үндейтін өсиеттер айтылды.")
        self.assertIn(ORDER_CUE, self.gen(quote).problems())

    def test_time_markers_pass(self) -> None:
        for quote in (
            "Болашақ күйеу қалыңмал төлеуі тиіс болды. … Сәбигі дүниеге келісімен жас келіншек кимешек киді.",
            "1861 жылы басыбайлылық жойылды, ал 1866 жылы өз бетімен қоныс аударуға рұқсат берілді.",
            "Алдымен кереге жайылады, содан соң уық шаншылады.",
            "XV ғ. ортасында хандық құрылды, XVI ғасырда күшейді.",
            # себеп-салдар тізбегі
            "Билеуші әулеттің жасы жағынан ең үлкені қаған сайланды. Мұның өзі кәмелетке жетпеген ханзаданы таққа "
            "отырғызудан сақтап, елдің қауіпсіздігін қамтамасыз етті.",
        ):
            self.assertNotIn(ORDER_CUE, self.gen(quote).problems(), quote)


class MatchingAmbiguityTests(unittest.TestCase):
    @staticmethod
    def gen(pairs: list[tuple[str, str]], quote: str) -> MatchingGen:
        return MatchingGen.model_validate({
            "stem": "Сәйкестендіріңіз.", "pairs": [{"left": left, "right": right} for left, right in pairs],
            **{**COMMON, "support_quote": quote}})

    def test_names_listed_together_share_the_attribute(self) -> None:
        quote = ("Олар екіге бөлініп, революцияшыл бағыттағы Т. Бокин, Ә. Майкотов,\n\nС. Сейфуллин, С. Мендешев, "
                 "Ә. Жангелдиндер қарулы күрес жолын таңдады. Ал ұлттық-либералдық бағыттағы Алаш зиялылары "
                 "Ә. Бөкейхан, М. Дулатов, А. Байтұрсынұлы бастаған топ елді қантөгістен сақтау үшін патша өкіметімен "
                 "тіл табысу жолдарын іздеді. Күрестің бейбіт саяси әдістерін жақтады.")
        gen = self.gen([("Қарулы күрес жолы", "Т. Бокин"), ("Революцияшыл бағыт", "Ә. Майкотов"),
                        ("Ұлттық-либералдық бағыт", "Ә. Бөкейхан"), ("Бейбіт саяси әдістер", "М. Дулатов")], quote)
        self.assertTrue(any("бір тізімде" in problem for problem in gen.problems()), gen.problems())

    def test_item_inside_another_item(self) -> None:
        quote = ("Энеолиттік мәдениеттің қоныстары шағын болды. Қоныстар өзен жағалауларында орналасты. "
                 "Тұрғақтар жартылай жер үй түрінде тұрғызылды.")
        gen = self.gen([("Қоныс", "өзен жағалауы"), ("Энеолит қонысы", "шағын"), ("Қола қонысы", "бекіністі"),
                        ("Тұрғын үй", "жартылай жер үй")], quote)
        self.assertTrue(any("ішінде" in problem for problem in gen.problems()), gen.problems())

    def test_distinct_pairs_pass(self) -> None:
        cities = self.gen([("Отырар", "Сырдария"), ("Тараз", "Талас"), ("Испиджаб", "Сайрам")],
                          "Отырар мен Тараз осы жолдың бойындағы ірі қалалар еді.")
        self.assertEqual(cities.problems(), [])
        hominids = self.gen([("Австралопитек", "650 см³ ми көлемі"), ("Питекантроп", "900 см³ ми көлемі"),
                             ("Синантроп", "1000 см³ ми көлемі")],
                            "Австралопитектің ми көлемі 650 см³, питекантроптың ми көлемі 900 см³ болды.")
        self.assertEqual(hominids.problems(), [])


class HybridGradingNoteTests(unittest.TestCase):
    ARGS = {"question_content": {"stem": "?"}, "key": {}, "rubric_0_4": [], "reference_context": None,
            "answer_text": "Цитадель"}

    def test_grader_knows_the_code_part_is_correct(self) -> None:
        priority = _grading_messages(max_score=2, format_name="priority", **self.ARGS)
        self.assertIn("the student's order is CORRECT", priority[-1].content)
        verdict = _grading_messages(max_score=2, format_name="true_false_fix", **self.ARGS)
        self.assertIn("CORRECTLY identified the statement as false", verdict[-1].content)
        plain = _grading_messages(max_score=4, format_name="short_answer", **self.ARGS)
        self.assertNotIn("<grading_note>", plain[-1].content)
        # Жүйелік промпт өзгермейді: prompt cache сақталады.
        other = _grading_messages(max_score=2, format_name="short_answer", **self.ARGS)
        self.assertEqual(priority[0].content, other[0].content)
        self.assertNotIn("<grading_note>", other[-1].content)


class SocraticCheckpointTests(unittest.TestCase):
    CHECKPOINTS = [
        {"id": "c1", "goal": "Ресми дипломатиялық байланысты дәлелдеу.", "probe_question": "Елшіліктер?"},
        {"id": "c2", "goal": "Жібек саудасының экономикалық маңызын түсіндіру.", "probe_question": "Жібек жолы?"},
        {"id": "c3", "goal": "Сыртқы саясаттағы орнын қорытындылау.", "probe_question": "Әскери-сауда келісімі?"},
    ]

    def messages(self, turn_no: int, fmt: str = "socratic"):
        content = ({"situation": "Жағдай", "opening_question": "Неге маңызды?"} if fmt == "socratic"
                   else {"situation": "Жағдай", "opening_message": "Қате ой"})
        key = {} if fmt == "socratic" else {"ai_persona": "Сыныптас", "misconception": "Екеуі бір"}
        history = [{"turn_no": n, "student_text": f"Жауап {n}", "examiner_text": f"Сұрақ {n}"}
                   for n in range(1, turn_no)]
        return build_dialog_messages(format_name=fmt, content=content, key=key, reference_context=None,
                                     history_turns=history, student_text="Білмедім", turn_no=turn_no,
                                     checkpoints=self.CHECKPOINTS)

    def test_each_turn_probes_the_next_checkpoint(self) -> None:
        first, second = self.messages(1)[-1].content, self.messages(2)[-1].content
        self.assertIn("Жібек саудасының", first)
        self.assertNotIn("Сыртқы саясаттағы", first)
        self.assertIn("Сыртқы саясаттағы", second)
        final = self.messages(MAX_DIALOG_TURNS)[-1].content
        self.assertNotIn("Aim your next question at this checkpoint", final)
        self.assertIn("Ask no new question", final)

    def test_system_prompt_and_teach_ai_unchanged(self) -> None:
        self.assertEqual(self.messages(1)[0].content, self.messages(3)[0].content)
        self.assertNotIn("Aim your next question at this checkpoint", self.messages(1, "teach_ai")[-1].content)


if __name__ == "__main__":
    unittest.main()
