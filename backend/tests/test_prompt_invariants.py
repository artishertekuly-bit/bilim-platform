"""2026-12-08 English prompt rewrite: what must not change. $0 — no LLM call.
Іске қосу: python -m unittest discover -s backend/tests -t backend"""

from __future__ import annotations

import re
import unittest

from app.examiner.bank import checks, concepts
from app.examiner.session import ai_grader, dialog, input_filter
from app.games import judge
from app.services import learning_analysis_prompt
from app.tutor import prompts as tutor

CYRILLIC = re.compile(r"[А-Яа-яӘәҒғҚқҢңӨөҰұҮүІіЁё]")
QUOTED = re.compile(r"«[^»]*»")


def grading_system(lang: str = "kk", max_score: int = 4) -> str:
    return ai_grader._grading_messages(max_score=max_score, question_content={}, key={}, rubric_0_4=[],
                                       reference_context=None, answer_text="Жауап", lang=lang)[0].content


class PromptInvariantTests(unittest.TestCase):
    def test_judge_is_subject_neutral(self) -> None:
        self.assertNotIn("тарих", judge.SYSTEM.lower())
        self.assertNotIn("history", judge.SYSTEM.lower())
        self.assertIn("<textbook>", judge.SYSTEM)
        self.assertIn("Kazakh", judge.SYSTEM)   # tips and summary for the students stay in Kazakh

    def test_grader_rules_are_one_language(self) -> None:
        for score in (2, 4):
            system = grading_system(max_score=score)
            self.assertIsNone(CYRILLIC.search(QUOTED.sub("", system)), system)
            self.assertIn("`reason`: 1-2 short sentences for the teacher, always in Kazakh", system)
            self.assertIn("VERBATIM", system)
            self.assertIn("<student_answer>", system)
        self.assertEqual(grading_system("kk"), grading_system("ru"))   # cache prefix: language only in the tail

    def test_verbatim_markers_survive(self) -> None:
        self.assertEqual(tutor.NOT_IN_DATABASE, "Бұл сұрақ бойынша платформаның дерекқорында мәлімет жоқ")
        self.assertIn(f"«{tutor.NOT_IN_DATABASE}»", tutor.SYSTEM)
        self.assertIn("[[VISUAL:<id>]]", tutor.SYSTEM)
        for tag in ("<textbook>", "<nodes>", "<episodic>", "<route>", "<notes>", "<student_message>", "<digest>"):
            self.assertIn(tag, tutor.SYSTEM, tag)
        self.assertEqual(dialog.END_MARKER, "[DIALOG_END]")
        socratic = dialog.build_dialog_messages(format_name="socratic", content={}, key={}, reference_context=None,
                                                history_turns=[], student_text="x", turn_no=1)[0].content
        self.assertIn("`[DIALOG_END]`", socratic)
        self.assertIn('{"concepts": [{"term"', concepts.CONCEPT_SYSTEM)
        self.assertIn('{"correct_option_ids": [...]}', checks.SOLVER_SYSTEM)
        self.assertIn('{"category": "...", "reason": "..."}', input_filter.MODERATION_SYSTEM)

    def test_concept_types_stay_kazakh_values(self) -> None:
        for kind in concepts.CONCEPT_TYPES:
            self.assertIn(f"«{kind}»", concepts.CONCEPT_SYSTEM)

    def test_concept_rewrite_does_not_invalidate_stored_concepts(self) -> None:
        # The hash epoch is pinned: a wording-only rewrite must not re-extract (paid) every chunk.
        self.assertEqual(concepts.CONCEPT_CACHE_EPOCH, "2026-11-19.2")
        self.assertNotEqual(concepts.CONCEPT_PROMPT.version, concepts.CONCEPT_CACHE_EPOCH)

    def test_versions_bumped(self) -> None:
        refs = (ai_grader.GRADING_PROMPT_REF, ai_grader.SECOND_GRADING_PROMPT_REF,
                ai_grader.EXPLANATION_PROMPT_REF, dialog.DIALOG_PROMPT_REF, input_filter.MODERATION_PROMPT_REF,
                judge.JUDGE_PROMPT_REF, concepts.CONCEPT_PROMPT, checks.SOLVER_PROMPT)
        for ref in refs:
            self.assertEqual(ref.version, "2026-12-08.1", ref.id)
        # D108: тьютор жауабының промпты (дауыстар, HOLD, anti-echo) бөлек көтерілді.
        self.assertEqual(tutor.REPLY_PROMPT_REF.version, "2026-12-09.1")
        self.assertEqual(learning_analysis_prompt.PROMPT_VERSION, "2026-12-08.1")

    def test_tutor_prefix_stays_cacheable_and_language_neutral(self) -> None:
        # OpenAI caches prefixes of ≥ 1024 tokens; English ≈ 4 chars/token, so keep a safe margin.
        self.assertGreater(len(tutor.SYSTEM), 5000)
        self.assertNotIn("<reply_language>", tutor.SYSTEM)
        self.assertIn("literary Kazakh", tutor.SYSTEM)


if __name__ == "__main__":
    unittest.main()
