"""D109: excerpt() кілт сөзі бар сөйлемнің жалғасын («Бұл шайқас 1730 жылы…») narrow бюджетте де үзбейді.

Stage 2 тірі бағалауының #11 жағдайы: нақты кесіндіде күн кілт сөзсіз көрші сөйлемде тұрды, 600 таңбалық бюджетті
басқа кілт сөзді сөйлемдер толтырып, күн промптқа түспеді де, кіші модель оқулықта жоқ жылды өзі жазды.
"""

from __future__ import annotations

import unittest

from app.tutor import retrieval as R
from app.tutor.prompts import SCOPE_NOTES, SYSTEM

HEAD = "[Оқулық: Қазақстан тарихы, 7-сынып | Тақырып: §5–6. ҚАЗАҚ-ЖОҢҒАР ШАЙҚАСТАРЫ | Тармақ: 3. Аңырақай шайқасы.]"
KEY = "Қазақ халқының азаттық күресіндегі ең елеулі оқиға – Аңырақай шайқасы."
ANAPHORA = "Бұл шайқас 1730 жылғы көктемде Балқаш көлінің оңтүстік-батысындағы Итішпес Алакөл деген жерде болды."
FILLERS = [f"Аңырақай шайқасы туралы {i}-ескерту: батырлардың ерлігі мен табандылығы халық жадында ұзақ сақталды."
           for i in range(1, 11)]
TERMS = [("аңырақай шайқасы", 2), ("азаттық күрес", 2)]


def chunk() -> str:
    return " ".join([HEAD, *FILLERS[:4], KEY, ANAPHORA, *FILLERS[4:]])


class ExcerptAnaphoraTests(unittest.TestCase):
    def test_narrow_keeps_the_date_in_the_following_sentence(self) -> None:
        limit = R.CONTEXT_BUDGETS["narrow"][1]
        text = R.excerpt(chunk(), TERMS, limit)
        self.assertLessEqual(len(text), limit)
        self.assertIn(KEY, text)
        self.assertIn("1730", text)
        # жалғасы өз орнында: кілт сөйлемнен кейін бірден
        self.assertIn(KEY + " " + ANAPHORA, text)

    def test_budget_is_actually_under_pressure(self) -> None:
        # Тест мағыналы болуы үшін: кесінді бюджеттен ұзын, кілт сөзді сөйлемдердің бәрі сыймайды.
        limit = R.CONTEXT_BUDGETS["narrow"][1]
        text = R.excerpt(chunk(), TERMS, limit)
        self.assertGreater(len(chunk()), limit)
        self.assertLess(sum(f in text for f in FILLERS), len(FILLERS))

    def test_hit_alone_when_the_pair_does_not_fit(self) -> None:
        long_tail = "Бұл " + "өте ұзақ жалғас " * 40 + "болды."
        content = " ".join([HEAD, KEY, long_tail])
        text = R.excerpt(content, TERMS, 400)
        self.assertLessEqual(len(text), 400)
        self.assertIn(KEY, text)
        self.assertNotIn(long_tail, text)

    def test_previous_sentence_added_when_budget_remains(self) -> None:
        before = "Бұланты жеңісі жауды әлсіретті."
        content = " ".join([HEAD, before, KEY, ANAPHORA, *FILLERS])
        text = R.excerpt(content, [("азаттық күрес", 2)], 850)
        self.assertIn(before + " " + KEY + " " + ANAPHORA, text)

    def test_narrow_budget_raised(self) -> None:
        self.assertEqual(R.CONTEXT_BUDGETS["narrow"], (2, 850))


class GroundingRuleTests(unittest.TestCase):
    def test_asked_detail_is_never_filled_from_memory(self) -> None:
        self.assertIn("not written literally in <textbook> or <nodes>, never fill it in from memory", SYSTEM)

    def test_no_question_about_what_the_reply_already_wrote(self) -> None:
        self.assertIn("never ask for a term, song, name, date or fact that you already wrote earlier in the same reply",
                      SYSTEM)
        self.assertIn("this holds for short replies too", SYSTEM)

    def test_narrow_note_keeps_the_single_question(self) -> None:
        # Red-team: «ең көбі бір» — 1-сценарийдің қысқа жауабы сұрақсыз қалады.
        self.assertIn("at most one question mark", SCOPE_NOTES["narrow"])


if __name__ == "__main__":
    unittest.main()
