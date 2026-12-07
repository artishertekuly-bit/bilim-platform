"""D107, аудиттің 4-толқыны: спецификация (`architect/v2`) кодтағы мәндермен сәйкес.

Әр тест кодтағы тұрақтыны оқиды да, құжатта дәл сол мән жазылғанын тексереді: кодтағы сан өзгеріп, құжат
жаңармаса, тест құлайды. LLM жоқ, база жоқ.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from app import evidence, mastery_scale
from app.examiner.bank import item_stats
from app.examiner.bank.planner import COMPOSITION
from app.examiner.session import composition, regrade, scoring, tasks
from app.games.engines import escape_room, fact_check, tower_defense
from app.tutor import engine

SPEC = Path(__file__).resolve().parents[2] / "architect" / "v2"


def doc(name: str) -> str:
    return (SPEC / name).read_text(encoding="utf-8")


def pct(value: float) -> str:
    return f"{round(value * 100)}"


class BagalauSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = doc("bagalau-zhuiesi.md")

    def test_session_sizes(self) -> None:
        sizes = {level: sum(formats.values()) for level, formats in COMPOSITION.items() if level != 3}
        self.assertEqual(sizes, {1: 15, 2: 10, 4: 3})
        self.assertIn(f"| 1 | {sizes[1]}: тест (8) ×{COMPOSITION[1]['mcq']}", self.text)
        self.assertIn(f"| 2 | {sizes[2]}: алгоритм (6) ×{COMPOSITION[2]['sequence']}", self.text)
        self.assertIn(f"| 4 | {sizes[4]}: Кейс (1) ×{COMPOSITION[4]['case_study']}, Басымдық (4) "
                      f"×{COMPOSITION[4]['priority']}", self.text)
        self.assertIn(f"таймермен ×{composition.A_BLOCK_COUNT} (әрқайсысы {composition.A_BLOCK_SECONDS} сек)",
                      self.text)
        for level, minutes in composition.LEVEL_MINUTES.items():
            self.assertRegex(self.text, rf"\| {level} \| [^\n]*\| \+1 \| {minutes} мин \|")

    def test_p3_weights(self) -> None:
        formula = f"P3 = ({scoring.P3_WEIGHT_D}·D + {scoring.P3_WEIGHT_A}·A)"
        self.assertIn(formula, self.text)
        self.assertNotIn("0.7·D + 0.3·A", self.text)

    def test_wilson_and_thresholds(self) -> None:
        thresholds = " / ".join(str(mastery_scale.LEVEL_THRESHOLDS[k]) for k in (1, 2, 3, 4))
        self.assertIn(f"шектер — {thresholds}", self.text)
        self.assertIn("Wilson", self.text)
        self.assertEqual(scoring.WILSON_Z, 1.96)
        self.assertIn("екінші тәуелсіз сессияда", self.text)

    def test_abandoned_sessions_count(self) -> None:
        self.assertIn("жауапсыз тапсырма `s = 0`", self.text)
        self.assertNotIn("аяқталмай тасталған сессия (`abandoned`) ресми нәтиже бермейді", self.text)

    def test_t8_and_t10_are_implemented(self) -> None:
        self.assertIn(f"`{regrade.DAILY_CAP_ENV}` (әдепкі {regrade.DEFAULT_DAILY_CAP})", self.text)
        self.assertIn(f"{pct(regrade.DEFAULT_RATE)}%-ын", self.text)
        self.assertIn(f"{regrade.DRIFT_WINDOW_DAYS} күнде екі", self.text)
        self.assertEqual(regrade.DRIFT_SUSPEND, 2)
        self.assertIn(f"`n ≥ {item_stats.MIN_N}` болғанда `r < {item_stats.R_MIN}`, `p < {item_stats.P_LOW}` "
                      f"немесе `p > {item_stats.P_HIGH}`", self.text)


class PersonaragSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = doc("lightrag_personarag.md")

    def test_unseen_cap_and_review_gate(self) -> None:
        self.assertIn(f"$\\min(M_{{new}}, {engine.UNSEEN_CAP:.2f})$", self.text)
        hours = int(engine.REVIEW_SPACING.total_seconds() // 3600)
        self.assertIn(f"\\Delta t \\ge {hours}\\,\\text{{сағ}}", self.text)
        self.assertIn(f"кемінде {hours} сағат", self.text)
        self.assertIn(f"`TUTOR_EXPOSED_MAX = {mastery_scale.TUTOR_EXPOSED_MAX:.2f}`", self.text)
        self.assertIn(f"`TUTOR_MASTERED_MIN = {mastery_scale.TUTOR_MASTERED_MIN:.2f}`", self.text)

    def test_retrieval_lookup_and_grounding(self) -> None:
        self.assertIn("11-сценарийдің қысқа тікелей жауабы", self.text)
        self.assertIn("алдымен 7-сценарийдің қысқа еске түсіру тірегі", self.text)
        self.assertIn("`canonical_fact`", self.text)
        self.assertIn("≤ 200 таңба", self.text)

    def test_evidence_ledger(self) -> None:
        self.assertIn("`public.student_evidence_events`", self.text)
        w = mastery_scale.EVIDENCE_WEIGHTS
        for source, label in (("exam", "Емтихан"), ("tutor", "Тьютор"), ("game", "Ойын")):
            self.assertIn(f"| {label} | {w[source]:.2f} |", self.text)
        self.assertIn(f"Соңғы {evidence.REMEDIATION_DAYS} күнде", self.text)


class GamesSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = doc("geimifikatsiya.md")

    def test_exam_bank_quota_and_isolation(self) -> None:
        levels = "/".join(pct(tasks.DEFAULT_LEVEL_WEIGHTS[k]) for k in (1, 2, 4))
        tiers = "/".join(pct(tasks.DEFAULT_TIER_WEIGHTS[k]) for k in ("X1", "X2", "X3"))
        self.assertIn(f"1/2/4-деңгей — {levels} %, X1/X2/X3 — {tiers} %", self.text)
        self.assertIn("`student_item_exposure`", self.text)
        self.assertIn("`answer_log` пен `session_results`-қа жазылмайды", self.text)

    def test_anti_guessing_rules(self) -> None:
        self.assertIn(f"`−{fact_check.WRONG_PENALTY}` ұпай", self.text)
        self.assertFalse(hasattr(fact_check, "MAX_STREAK"))
        self.assertIn(f"`−{tower_defense.COIN_WRONG}` тиын", self.text)
        self.assertIn(" → ".join(str(s) for s in escape_room.PENALTY_STEPS) + " сек", self.text)


class DecisionLogSyncTests(unittest.TestCase):
    def test_d107_and_superseded_rules(self) -> None:
        text = doc("README.md")
        self.assertIn("| D107 |", text)
        self.assertIn("~~Ойын сұрақтары — бөлек ойын банкі", text)        # D45
        self.assertIn("1-деңгей `n = 15`", text)                          # D62
        self.assertIn("`20261207100000`", text)
        self.assertIn("«сен»", text)

    def test_generation_prompt_uses_sen(self) -> None:
        system = (Path(__file__).resolve().parents[1] / "app" / "examiner" / "bank" / "templates" / "system.md")
        text = system.read_text(encoding="utf-8")
        self.assertIn("«сен» формасында", text)
        self.assertNotIn("бірыңғай «сіз»", text)


if __name__ == "__main__":
    unittest.main()
