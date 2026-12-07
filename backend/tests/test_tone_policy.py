"""D107 TONE_POLICY: оқушыға — «сен», мұғалім мен ата-анаға — «сіз».

Бұрын емтихан генераторы «бүкіл платформада бірыңғай «сіз»» деп талап ететін, ал тьютор «сен» дейтін.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from app.examiner.bank.prompts import load_prompt
from app.examiner.session import messages as exam_messages
from app.examiner.session.ai_grader import explanation_system
from app.examiner.session.dialog import build_dialog_messages
from app.games import messages as game_messages
from app.services.learning_analysis_prompt import _shared_identity_and_safety_rules
from app.games.judge import SYSTEM as JUDGE_SYSTEM
from app.tone import STUDENT_ADDRESS, TEACHER_ADDRESS, TONE_POLICY, TONE_POLICY_EN
from app.tutor.prompts import SYSTEM as TUTOR_SYSTEM

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "examiner" / "bank" / "templates"
# 2-жақ анайы емес түрі: «-ңыз/-ңіз» жалғаулы сөз, «сіз/сізге/сіздің», «-асыз/-есіз» етістіктері.
FORMAL = re.compile(r"(?<![\w-])(?:\w+(?:ңыз|ңіз)\w*|[Сс]із\w*|\w{3,}(?:асыз|есіз|йсыз|йсіз))(?![\w-])")
NOT_ADDRESS = re.compile(r"^(маңыз|белгісіз|мағынасыз|қатесіз|нәтижесіз|сілтемесіз|нүктесіз)")


def formal_words(text: str) -> list[str]:
    return [w for w in FORMAL.findall(text) if not NOT_ADDRESS.match(w.lower())]


class TonePolicyTests(unittest.TestCase):
    def test_policy_has_both_audiences(self) -> None:
        self.assertIn("«сен»", TONE_POLICY["student"])
        self.assertIn("«сіз»", TONE_POLICY["teacher"])
        # 2026-12-08: LLM system prompts are English; the policy keeps the Kazakh forms quoted verbatim.
        self.assertIn("«сен»", TONE_POLICY_EN["student"])
        self.assertIn("never switch to «сіз»", TONE_POLICY_EN["student"])
        self.assertIn("«сіз»", TONE_POLICY_EN["teacher"])

    def test_generation_templates_address_the_student_with_sen(self) -> None:
        self.assertIn("«сен» формасында", load_prompt("system").body)
        for path in sorted(TEMPLATES.glob("*.md")):
            body = load_prompt(path.stem).body
            # Жүйелік шаблонда «сіз» тек тыйым ретінде кездеседі: ««сіз» формасына ауыспа».
            words = [w for w in formal_words(body.replace("«сіз» формасына ауыспа", "")) if w != "сіз"]
            self.assertEqual(words, [], path.name)

    def test_llm_prompts_share_the_student_rule(self) -> None:
        # The English system prompts embed the same policy text (app/tone.py), not a paraphrase.
        self.assertIn(STUDENT_ADDRESS, TUTOR_SYSTEM)
        self.assertIn(STUDENT_ADDRESS, JUDGE_SYSTEM)
        self.assertIn(STUDENT_ADDRESS, explanation_system("kk"))
        for fmt, content, key in (("socratic", {"situation": "Ж", "opening_question": "?"}, {}),
                                  ("teach_ai", {"situation": "Ж", "opening_message": "?"},
                                   {"ai_persona": "Сыныптас", "misconception": "Қате"})):
            system = build_dialog_messages(format_name=fmt, content=content, key=key, reference_context=None,
                                           history_turns=[], student_text="Жауап", turn_no=1)[0].content
            self.assertIn(STUDENT_ADDRESS, system, fmt)
            self.assertNotIn("сыпайы «сіз»", system, fmt)
        rules = _shared_identity_and_safety_rules()
        self.assertIn(STUDENT_ADDRESS, rules)
        self.assertIn(TEACHER_ADDRESS, rules)

    def test_student_facing_backend_messages_use_sen(self) -> None:
        for module in (exam_messages, game_messages):
            source = Path(module.__file__).read_text(encoding="utf-8")
            kazakh = re.findall(r'"([^"\n]*[ӘәҒғҚқҢңӨөҰұҮүІі][^"\n]*)"', source)
            offenders = [text for text in kazakh if formal_words(text)]
            self.assertEqual(offenders, [], module.__name__)


if __name__ == "__main__":
    unittest.main()
