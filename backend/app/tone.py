"""Платформаның қаратылу саясаты (D107, TONE_POLICY): оқушыға — «сен», мұғалім мен ата-анаға — «сіз».

Бұрын тьютор «сен», ал емтихан генераторы «бүкіл платформада бірыңғай «сіз»» дейтін: бір оқушы бір платформада
екі түрлі қаратылу естіді. Оқушыға арналған барлық промпт осы тұрақтыларды қолданады; `.md` генерация шаблондары
бірдей мәтінмен жазылады, оны `tests/test_tone_policy.py` тексереді.
"""

from __future__ import annotations

STUDENT_ADDRESS_KK = (
    "Оқушыға бүкіл платформада бірыңғай «сен» формасында, жылы әрі сыйластықпен қаратыл "
    "(«таңда», «түсіндір», «дәлелде», «қалай ойлайсың?», «түсіндіріп бере аласың ба?»); «сіз» формасына ауыспа."
)
TEACHER_ADDRESS_KK = "Мұғалім мен ата-анаға «сіз» формасында қаратыл."

TONE_POLICY: dict[str, str] = {"student": STUDENT_ADDRESS_KK, "teacher": TEACHER_ADDRESS_KK}

# D107 + 2026-12-08: the LLM system prompts are written in English (fewer input tokens than Kazakh), so they carry the
# same policy as English instructions. The Kazakh forms the model must produce stay quoted verbatim inside them.
# The Kazakh constants above remain the reference text for the Kazakh `.md` generation templates.
STUDENT_ADDRESS = (
    "Address the student warmly and respectfully with the informal Kazakh «сен» form "
    "(«таңда», «түсіндір», «дәлелде», «қалай ойлайсың?», «түсіндіріп бере аласың ба?»); never switch to «сіз». "
    "In Russian use «ты»."
)
TEACHER_ADDRESS = "Address teachers and parents politely with the Kazakh «сіз» form (in Russian «вы»)."

TONE_POLICY_EN: dict[str, str] = {"student": STUDENT_ADDRESS, "teacher": TEACHER_ADDRESS}
