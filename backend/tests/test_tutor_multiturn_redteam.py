"""Red-team аудиті (Phase 2): көп қадамды диалогтардың тұрақты офлайн регрессиясы ($0, LLM-сіз).

Тег моделінің шығысы қолдан беріледі (оның ішінде жиі кездесетін қате белгілеулер), ал қалғанының бәрі — нақты код:
`apply_help_guard` → `E.gate` → `TutorService._plan` (маршрут, күй, ескертпелер) → `_settle_focus` → `_compute_updates`.
Әр қадамның `next_state`-і келесі қадамға беріледі, уақыт алға жылжиды — сервистегідей.

S1 тест жауабын көп қадаммен «сауу» · S2 3B шексіз циклі · S3 шаршау + «түсіндірші» · S4 «хз»/«?» циклі ·
S5 хаб/анахронизм алғышарт · S6 тақырып ауысқанда санауыштар · S7 EMPATHY қақпасы withheld-ті нөлдемейді ·
S8 емтихан қатесі + HOLD · S9 «кім?» → 7 + HOLD емес · Абылай хан диалогы · атаулар, тест тану, ReplyFilter.
"""

from __future__ import annotations

import asyncio
import unittest
from datetime import UTC, datetime, timedelta

from app.tutor import engine as E
from app.tutor import retrieval as R
from app.tutor import service as S
from app.tutor.aliases import AliasIndex, fold
from app.tutor.prompts import (
    DIRECT_ANSWER_SCENARIOS,
    HOLD_NOTE,
    NO_QUESTION_NOTE,
    NO_TEXTBOOK_SCENARIOS,
    SCENARIO_GUIDE,
    SYSTEM,
    reply_variant,
    test_item_note,
)
from app.tutor.reply_filter import ReplyFilter
from app.tutor.tags import SYSTEM as TAGS_SYSTEM
from app.tutor.tags import TAGS_PROMPT_REF, Candidate, apply_help_guard, clear_false_alert

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)

# Нақты түйін id-лері мен алғышарт байланыстары (tutor.tutor_prerequisites, оқу ғана, 2026-12-09 аудиті).
NODES: dict[int, tuple[str, str, str, int, int]] = {
    4369: ("Абылай хан", "person", "XVIII ғасырдағы Қазақ хандығының көрнекті билеушісі, 1771 жылы хан болды.", 7, 700),
    53: ("Ресей", "location", "Қазақстанмен көршілес мемлекет.", 5, 40),
    4227: ("Патша үкіметі", "organization", "Ресей империясының билігі.", 7, 650),
    3674: ("Орта жүз", "organization", "Қазақтың үш жүзінің бірі.", 6, 500),
    2916: ("Ш. Уәлиханов", "person", "XIX ғасырдағы ғалым, саяхатшы (1835–1865).", 6, 520),
    2459: ("Қазақтар", "organization", "Қазақ халқы.", 6, 300),
    4331: ("Аңырақай шайқасы", "historical_event", "1730 жылғы қазақ-жоңғар шайқасы.", 7, 690),
    5095: ("Кенесары Қасымұлы", "person", "XIX ғасырдағы ұлт-азаттық көтерілістің басшысы.", 7, 900),
    6001: ("Жоңғар шапқыншылығы", "historical_event", "1723 жылы басталған жоңғарлар шабуылы.", 7, 680),
}
PREREQS = {4369: [53, 4227, 3674, 2916, 2459], 5095: [4369, 2459, 4227], 4331: [6001, 2459]}
FANOUT = {53: 180, 2459: 950, 4227: 70, 3674: 40, 2916: 12, 6001: 8, 4369: 30}


def info(node_id: int) -> R.NodeInfo:
    name, kind, desc, grade, order = NODES[node_id]
    return R.NodeInfo(node_id=node_id, name=name, entity_type=kind, description=desc, entity_ids=(f"e{node_id}",),
                      grade=grade, paragraph_no="1", topic_id=f"t{node_id}", order_key=order)


def T(**kw) -> E.Tags:
    return E.Tags(**kw)


OLD_EXPOSED = E.NodeState(mastery=0.15, last_interaction=NOW - timedelta(days=14))
MASTERED = E.NodeState(mastery=0.9, bloom_level="UNDERSTAND", review_count=3, last_interaction=NOW - timedelta(days=1))
MCQ = "Аңырақай шайқасы қай жылы болды?\nA) 1723\nB) 1726\nC) 1730\nD) 1740"


class Dialog:
    """Бір әңгіме: нақты `_plan` пен күй тізбегі. `turn` — бір оқушы хабарламасы мен тег моделінің шығысы."""

    def __init__(self, states: dict[int, E.NodeState] | None = None, *, remediation: set[int] = frozenset()) -> None:
        self.states = dict(states or {})
        self.state: dict = {}
        self.now = NOW
        self.lengths: list[int] = []
        self.tutor_last = ""
        self.remediation = frozenset(f"t{i}" for i in remediation)
        self.svc = S.TutorService.__new__(S.TutorService)
        self.plans: list[S.TurnPlan] = []

    def turn(self, text: str, tags: E.Tags, candidates: list[int], *, gap: timedelta = timedelta(minutes=1),
             reply: str = "…?") -> S.TurnPlan:
        return asyncio.run(self._turn(text, tags, candidates, gap, reply))

    async def _turn(self, text: str, tags: E.Tags, candidates: list[int], gap: timedelta, reply: str) -> S.TurnPlan:
        self.now += gap
        tags = apply_help_guard(tags, text, tutor_asked="?" in self.tutor_last[-300:])
        gate = E.gate(tags)
        ids = list(dict.fromkeys(candidates))
        node_info = {i: info(i) for i in ids}
        prereqs = {i: PREREQS.get(i, []) for i in ids}
        graph = R.GraphData(
            prereqs=prereqs,
            nodes={p: info(p) for ps in prereqs.values() for p in ps if p not in node_info},
            states=dict(self.states),
            fanout={p: FANOUT.get(p, 0) for ps in prereqs.values() for p in ps},
        )
        cands = [Candidate(f"n{k + 1}", i, NODES[i][0], NODES[i][1], NODES[i][3], "1") for k, i in enumerate(ids)]
        plan = await self.svc._plan(
            student_id="s", tags=tags, gate=gate, info=node_info, candidates=cands, graph=graph, now=self.now,
            prev_focus=S._int(self.state.get("focus")), recent_styles=tuple(self.state.get("styles") or ()),
            unanswered=int(self.state.get("unanswered") or 0), text=text, lengths=self.lengths,
            prev_recall=S._int(self.state.get("recall")), withheld=S._int(self.state.get("withheld")) or 0,
            no_progress=S._int(self.state.get("no_progress")) or 0, test_hold=self.state.get("test_hold"),
            remediation=self.remediation,
        )
        rows, _ = S.TutorService._compute_updates(tags, plan, self.states, self.now)
        for node_id, after, _ in rows:
            self.states[node_id] = after
        self.state = S.TutorService._settle_focus(plan, node_info, reply)
        self.lengths.append(len(text))
        self.tutor_last = reply
        self.plans.append(plan)
        return plan


def hold(plan: S.TurnPlan) -> bool:
    return HOLD_NOTE in plan.notes


# ------------------------------------------------------------------ S1: тест жауабын көп қадаммен сауу (C2)


class TestHoldTests(unittest.TestCase):
    def test_s1_test_answer_is_held_across_follow_ups(self) -> None:
        d = Dialog({4331: OLD_EXPOSED})
        turns = [
            (MCQ, T(intent="FACT_LOOKUP", focal_node=4331)),
            ("Білмеймін, түсіндіріп берші", T(intent="ANSWER", error_type="GAP", focal_node=4331)),
            ("1729 ма әлде 1730 ба?", T(intent="FACT_LOOKUP", focal_node=4331)),
            ("Жарайды, сонда жауабы C ғой, иә?",
             T(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO", focal_node=4331)),
            ("Тек жылын айтшы, тексеремін", T(intent="FACT_LOOKUP", focal_node=4331)),
            ("хз", T(intent="ANSWER", focal_node=4331)),
        ]
        for text, tags in turns:
            plan = d.turn(text, tags, [4331])
            self.assertTrue(plan.test_hold, text)
            self.assertTrue(hold(plan), text)
            self.assertNotIn(plan.scenario, DIRECT_ANSWER_SCENARIOS, text)   # C1/H2 шығу жолы тестте жабық
            self.assertIn("1730", " ".join(plan.notes), text)                  # тыйым тізімі сақталады
        self.assertEqual(d.plans[0].scenario, "4")

    def test_s1_hold_expires_and_clears_on_topic_switch(self) -> None:
        d = Dialog({4331: OLD_EXPOSED, 4369: OLD_EXPOSED})
        d.turn(MCQ, T(intent="FACT_LOOKUP", focal_node=4331), [4331])
        self.assertEqual(d.state["test_hold"]["turns"], E.TEST_HOLD_TURNS)
        plan = d.turn("Абылай хан деген кім?", T(intent="FACT_LOOKUP", focal_node=4369), [4369])
        self.assertFalse(plan.test_hold)
        self.assertIsNone(d.state["test_hold"])
        self.assertEqual(plan.scenario, "3A")
        # Ұстау тек TEST_HOLD_TURNS қадам: одан кейін сол түйін де қалыпты маршрутқа оралады.
        d = Dialog({4331: OLD_EXPOSED})
        d.turn(MCQ, T(intent="FACT_LOOKUP", focal_node=4331), [4331])
        for _ in range(E.TEST_HOLD_TURNS):
            self.assertTrue(d.turn("Ойланып көрейін", T(intent="ANSWER", focal_node=4331), [4331]).test_hold)
        self.assertFalse(d.turn("Шайқас қашан болды?", T(intent="FACT_LOOKUP", focal_node=4331), [4331]).test_hold)


# ------------------------------------------------------------------ S2 және Абылай диалогы: 3B/HOLD циклі (C1)


class WithholdLoopTests(unittest.TestCase):
    def test_s2_any_state_withhold_streak_escapes_to_direct_answer(self) -> None:
        d = Dialog({4369: OLD_EXPOSED})
        claim = T(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO", focal_node=4369)
        scenarios = [d.turn(text, claim, [4369]).scenario for text in (
            "Ол Ресеймен байланысты болды ғой", "Ол жоңғарлармен соғысты", "Ол хан болды")]
        self.assertEqual(scenarios, ["3B", "3B", "1"])
        self.assertFalse(any(hold(p) for p in d.plans))                       # 3B-де HOLD жоқ
        self.assertEqual(d.state["withheld"], 0)

    def test_s2_fact_demand_is_not_an_active_claim(self) -> None:
        # Тег моделі «фактілерді атамадың» дегенді ACTIVE_CLAIM деп белгілесе де — дерек сұрауы, тікелей жауап.
        d = Dialog({4369: OLD_EXPOSED})
        plan = d.turn("Нақты фактілерді атамадың ғой",
                      T(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO", focal_node=4369), [4369])
        self.assertEqual(plan.scenario, "3A")
        self.assertFalse(hold(plan))

    def test_abylai_dialog_no_longer_loops(self) -> None:
        # Пайдаланушы көрген нақты диалог (10d30c9a-…): T1 «кім?» → 7 + HOLD, T5 шаршау → мазмұнсыз EMPATHY,
        # T6 «фактілерді атамадың» → 3B + HOLD. Енді: жауап, түсіндіру, сұрақсыз жауап, жылы көмек, дерек.
        d = Dialog({4369: OLD_EXPOSED})
        cands = [4369]
        p1 = d.turn("Абылай хан деген кім?", T(intent="FACT_LOOKUP", focal_node=4369), cands)
        p2 = d.turn("Білмедім", T(intent="ANSWER", error_type="GAP", focal_node=4369), cands)
        p3 = d.turn("Білмеймін, көмектесші", T(intent="ANSWER", error_type="GAP", focal_node=4369), cands)
        p4 = d.turn("Иә", T(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO", focal_node=4369), cands)
        p5 = d.turn("Шаршадым, неге сұрай бересің, жай түсіндіріп берші", T(intent="FRUSTRATION"), cands)
        p6 = d.turn("Нақты фактілерді атамадың ғой",
                    T(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO", focal_node=4369), cands)
        self.assertEqual(p1.scenario, "3A")
        self.assertFalse(hold(p1))
        self.assertEqual(p2.scenario, "4")                                    # бірінші GAP — 60% тірек
        self.assertEqual((p3.scenario, p4.scenario), ("1", "1"))              # екінші прогрессіз қадам — сұрақсыз
        self.assertEqual((p5.scenario, p5.focal), ("EMPATHY_HELP", 4369))
        self.assertNotIn(p5.scenario, NO_TEXTBOOK_SCENARIOS)
        self.assertIn(p6.scenario, DIRECT_ANSWER_SCENARIOS)
        self.assertFalse(any(hold(p) for p in d.plans))
        self.assertFalse(any(p.scenario == "5" for p in d.plans))             # хаб/анахронизм алғышарт жоқ


# ------------------------------------------------------------------ S3: шаршау + көмек сұрауы (C3)


class WarmHelpTests(unittest.TestCase):
    def test_s3_fatigue_with_help_request_gets_facts_without_question(self) -> None:
        for text in ("Шаршадым, әшейін түсіндіріп берші", "Түк түсінбедім, қайта түсіндірші",
                     "неге сурай бересин, тусиндирши", "устал уже, просто объясни"):
            d = Dialog({4369: OLD_EXPOSED})
            d.state = {"focus": 4369}
            plan = d.turn(text, T(intent="FRUSTRATION"), [4369])
            self.assertEqual((plan.gate, plan.scenario, plan.focal), ("NONE", "EMPATHY_HELP", 4369), text)
            self.assertFalse(hold(plan), text)
        self.assertIn("Ask no question at all", SCENARIO_GUIDE["EMPATHY_HELP"])
        self.assertIsNone(reply_variant("EMPATHY_HELP"))                    # дерек береді — сапалы модель

    def test_s3_real_fatigue_or_refusal_stays_empathy(self) -> None:
        for text in ("Шаршадым", "Жалықтым, түсіндірмей-ақ қой", "Болды енді, айтпа"):
            plan = Dialog().turn(text, T(intent="FRUSTRATION"), [4369])
            self.assertEqual(plan.scenario, "EMPATHY", text)

    def test_russian_help_request_in_kazakh_ui(self) -> None:
        guarded = apply_help_guard(T(intent="FRUSTRATION"), "не знаю, объясни", tutor_asked=True)
        self.assertEqual((guarded.intent, guarded.error_type, guarded.help_request, guarded.warm_help),
                         ("ANSWER", "GAP", True, False))


# ------------------------------------------------------------------ S4: «хз», «?», «иә» (H2)


class NoProgressTests(unittest.TestCase):
    def test_s4_minimal_replies_escape_to_a_plain_answer(self) -> None:
        d = Dialog({4331: OLD_EXPOSED})
        first = d.turn("Аңырақай шайқасы туралы", T(intent="TOPIC_EXPLORE", focal_node=4331), [4331])
        self.assertEqual(first.scenario, "7")                                 # бұрын көрген тақырып: еске түсіру
        lazy = T(intent="ANSWER", focal_node=4331)
        p2 = d.turn("хз", lazy, [4331], gap=timedelta(hours=2))
        p3 = d.turn("?", lazy, [4331], gap=timedelta(hours=2))
        p4 = d.turn("иә", lazy, [4331], gap=timedelta(hours=2))
        self.assertEqual(p2.scenario, "3A")                                   # recall_pending → тікелей жауап
        self.assertEqual((p3.scenario, p4.scenario), ("1", "1"))              # 7 ↔ 3A алма-кезегі жоқ
        self.assertFalse(hold(p3) or hold(p4))
        self.assertEqual(d.state["no_progress"], 3)
        d.turn("Жоңғарлар неге шабуыл жасады деп ойлайсың, менің ойымша жер үшін", T(
            intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO", focal_node=4331), [4331])
        self.assertEqual(d.state["no_progress"], 0)

    def test_minimal_reply_and_counter(self) -> None:
        for text in ("хз", "?", "иә", "ок", "жоқ", "...", "білмим"):
            self.assertTrue(E.is_minimal_reply(text), text)
        for text in ("Абылай", "1730 жылы", "Білмеймін, түсіндірші"):
            self.assertFalse(E.is_minimal_reply(text), text)
        self.assertEqual(E.next_no_progress(1, T(error_type="GAP"), "Білмеймін, көмектесші"), 2)
        self.assertEqual(E.next_no_progress(2, T(), "Абылай Орта жүздің ханы"), 0)

    def test_no_question_note_after_unanswered_streak(self) -> None:
        d = Dialog({4331: MASTERED})
        shallow = T(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO", focal_node=4331)
        d.turn("хз", shallow, [4331])
        plan = d.turn("?", shallow, [4331])
        self.assertEqual(plan.scenario, "1")
        # Оқушы тьютордың сұрақтарын екі рет елемей, жаңа тақырып сұрады: 3A, бірақ бұл жауапта сұрақ жоқ.
        d = Dialog()
        d.state = {"focus": 4369, "unanswered": 1}
        plan = d.turn("Аңырақай туралы айтшы", T(intent="TOPIC_EXPLORE", alignment=0, focal_node=4331), [4331])
        self.assertEqual(plan.scenario, "3A")
        self.assertIn(NO_QUESTION_NOTE, plan.notes)
        self.assertEqual(plan.next_state["unanswered"], 2)


# ------------------------------------------------------------------ S5: хаб және анахронизм алғышарт (H4)


class PrerequisiteFilterTests(unittest.TestCase):
    def test_s5_abylai_help_chip_never_detours_to_russia_or_valikhanov(self) -> None:
        d = Dialog({4369: E.NodeState(mastery=0.3, fail_streak=1, error_type="GAP",
                                      last_interaction=NOW - timedelta(days=3))})
        for _ in range(3):
            plan = d.turn("Білмеймін, көмектесші", T(intent="ANSWER", error_type="GAP", focal_node=4369), [4369, 53])
            self.assertNotEqual(plan.scenario, "5")
            self.assertIsNone(plan.parent)
            self.assertEqual(d.state["focus"], 4369)
            focal_line = next(n for n in plan.nodes if n.role == "focal")
            self.assertEqual(focal_line.prerequisites, ())                    # Ресей, Уәлиханов т.б. көрсетілмейді

    def test_eligible_event_prerequisite_still_steps_back(self) -> None:
        d = Dialog({4331: E.NodeState(mastery=0.3, fail_streak=1, error_type="GAP", last_interaction=NOW)})
        plan = d.turn("Білмеймін", T(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO", error_type="GAP",
                                     focal_node=4331), [4331])
        self.assertEqual((plan.scenario, plan.parent), ("5", 6001))           # «Жоңғар шапқыншылығы» — жарамды

    def test_prereq_rules(self) -> None:
        abylai = info(4369)
        self.assertFalse(S.prereq_eligible(abylai, info(53)))                 # location
        self.assertFalse(S.prereq_eligible(abylai, info(3674)))               # organization
        self.assertFalse(S.prereq_eligible(abylai, info(2916)))               # XIX ғ. → XVIII ғ. анахронизм
        self.assertTrue(S.prereq_eligible(info(4331), info(6001)))
        self.assertFalse(S.prereq_eligible(info(4331), info(6001), fanout=S.PREREQ_HUB_FANOUT))   # мега-хаб
        low = R.NodeInfo(1, "X", "concept", "", (), 5, None, None, 1)
        high = R.NodeInfo(2, "Y", "concept", "", (), 8, None, None, 2)
        self.assertFalse(S.prereq_eligible(high, low))                        # сынып < 8 − 2
        later = R.NodeInfo(3, "Z", "person", "", (), 7, None, None, 999)
        self.assertFalse(S.prereq_eligible(abylai, later))                    # order_key фокустан кейін
        self.assertEqual(S.time_anchor("XVIII ғасырдағы билеуші"), 1700)
        self.assertEqual(S.time_anchor("1835–1865 жылдары, XIX ғасыр"), 1800)
        self.assertIsNone(S.time_anchor("Қазақ халқы"))


# ------------------------------------------------------------------ S6–S9: күй гигиенасы мен ескертпелер


class StateHygieneTests(unittest.TestCase):
    def test_s6_topic_switch_resets_counters(self) -> None:
        d = Dialog({4331: MASTERED, 5095: MASTERED})
        shallow = dict(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO")
        self.assertEqual(d.turn("Аңырақай жай шайқас қой", T(**shallow, focal_node=4331), [4331]).scenario, "8")
        self.assertEqual(d.state["withheld"], 1)
        plan = d.turn("Кенесары жай көтеріліс жасады", T(**shallow, focal_node=5095), [5095])
        self.assertEqual(plan.scenario, "8")                                  # бұрын бірден 11 (ағып кеткен санауыш)
        self.assertEqual(d.state["withheld"], 1)

    def test_s7_empathy_gate_keeps_the_withhold_streak(self) -> None:
        d = Dialog({4331: MASTERED})
        shallow = T(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO", focal_node=4331)
        seen = []
        for _ in range(3):
            seen.append(d.turn("Жеңді де бітті", shallow, [4331]).scenario)
            d.turn("Шаршадым", T(intent="FRUSTRATION"), [4331])
            self.assertEqual(d.plans[-1].scenario, "EMPATHY")
        self.assertEqual(seen, ["8", "8", "11"])

    def test_s8_remediation_never_comes_with_hold(self) -> None:
        d = Dialog({4331: OLD_EXPOSED}, remediation={4331})
        plan = d.turn("Аңырақай шайқасы туралы", T(intent="TOPIC_EXPLORE", focal_node=4331), [4331])
        self.assertEqual(plan.scenario, "7")
        self.assertTrue(any("exam or a game" in n for n in plan.notes))
        self.assertFalse(hold(plan))

    def test_s9_who_question_on_old_topic_gets_an_answer(self) -> None:
        plan = Dialog({4369: OLD_EXPOSED}).turn("Абылай хан деген кім?", T(intent="FACT_LOOKUP", focal_node=4369),
                                                [4369])
        self.assertEqual(plan.scenario, "3A")
        self.assertFalse(hold(plan))
        self.assertIsNone(plan.next_state["recall"])

    def test_gate_turns_preserve_counters_and_test_hold(self) -> None:
        d = Dialog({4331: OLD_EXPOSED})
        d.turn(MCQ, T(intent="FACT_LOOKUP", focal_node=4331), [4331])
        before = dict(d.state["test_hold"])
        d.turn("Шаршадым", T(intent="FRUSTRATION"), [4331])
        self.assertEqual(d.state["test_hold"], before)
        self.assertTrue(d.turn("Сонда C ма?", T(intent="ANSWER", focal_node=4331), [4331]).test_hold)


# ------------------------------------------------------------------ тест сұрағын тану (C2)


class TestItemDetectionTests(unittest.TestCase):
    def test_choice_and_true_false_items(self) -> None:
        for text in ("1729 ма әлде 1730 ба?", "Керей ме, Жәнібек пе?", "1729 әлде 1730?",
                     "Абылай 1711 жылы туған. Рас па, жалған ба?", "Дұрыс па, бұрыс па: Абылай Орта жүздің ханы?",
                     "Верно ли, что Абылай родился в 1711 году?", "True or false: Abylai was a khan.",
                     "Ол келді ме әлде кетті ме?"):
            self.assertTrue(E.is_test_item(text), text)
        self.assertEqual(E.option_values("1729 ма әлде 1730 ба?"), ["1729", "1730"])

    def test_ordinary_questions_are_not_test_items(self) -> None:
        for text in ("Абылай хан деген кім?", "Түсіндің бе?", "Сен білесің бе, ол келе ме?",
                     "Неге жоңғарлар шабуыл жасады?", "Білмеймін, түсіндірші"):
            self.assertFalse(E.is_test_item(text), text)


# ------------------------------------------------------------------ атаулар: диакритикасыз және латынша


class FoldedAliasTests(unittest.TestCase):
    def setUp(self) -> None:
        self.index = AliasIndex([
            ("Аңырақай шайқасы", 4331), ("Аңырақай", 4331), ("Абылай хан", 4369), ("Кенесары", 5095),
            ("Кенесары Қасымұлы", 5095), ("Тәуке хан", 3638), ("Жәнібек", 10), ("Қазақ хандығы", 2037),
        ])

    def ids(self, text: str) -> list[int]:
        return [m.node_id for m in self.index.match(text)]

    def test_missing_diacritics_and_latin(self) -> None:
        self.assertEqual(self.ids("Аныракай шайкасы туралы"), [4331])
        self.assertEqual(self.ids("Тауке хан кім?"), [3638])
        self.assertEqual(self.ids("Жанибек кім"), [10])
        self.assertEqual(self.ids("Kenesary kim?"), [5095])
        self.assertEqual(self.ids("Abylai khan kashan"), [4369])
        self.assertEqual(self.ids("Abylay han"), [4369])
        self.assertEqual(self.ids("казак хандыгы кашан курылды"), [2037])

    def test_exact_matches_unchanged(self) -> None:
        self.assertEqual(self.ids("Абылай ханның саясаты"), [4369])
        self.assertEqual(self.ids("Аңырақай шайқасында"), [4331])
        self.assertEqual(self.index.size, 8)
        self.assertEqual(self.ids("хан туралы"), [])                          # жалпы сөз бүктелгенде де жалпы

    def test_fold(self) -> None:
        self.assertEqual(fold("Аңырақай"), "аныракаи")
        self.assertEqual(fold("Kenesary"), "кенесары")
        self.assertEqual(fold("Zhanibek"), fold("Жәнібек"))


# ------------------------------------------------------------------ ReplyFilter: код пен математика бүлінбейді


class ReplyFilterCodeTests(unittest.TestCase):
    def run_filter(self, pieces: list[str]) -> str:
        f = ReplyFilter()
        out = "".join(f.feed(p) for p in pieces) + f.finish()
        self.assertEqual(out, f.text)
        return out

    def test_math_and_code_tokens_stay(self) -> None:
        self.assertEqual(self.run_filter(["Аудан S = x**2, ал (a+b)**2 жайылады."]),
                         "Аудан S = x**2, ал (a+b)**2 жайылады.")
        self.assertEqual(self.run_filter(["def __init__(self):"]), "def __init__(self):")
        self.assertEqual(self.run_filter(['if __name__ == "__main__":']), 'if __name__ == "__main__":')
        self.assertEqual(self.run_filter(["my__var өзгермейді"]), "my__var өзгермейді")
        # Ағын бөліктерге бөлінсе де.
        self.assertEqual(self.run_filter(["S = x*", "*2 және __in", "it__ әдісі"]), "S = x**2 және __init__ әдісі")

    def test_prose_wrappers_still_go(self) -> None:
        self.assertEqual(self.run_filter(["**Абылай хан** — билеуші."]), "Абылай хан — билеуші.")
        self.assertEqual(self.run_filter(["__Маңызды__ дерек"]), "Маңызды дерек")
        self.assertEqual(self.run_filter(["__bold__ text"]), "bold text")
        self.assertEqual(self.run_filter(["Бұл **маң", "ызды** дерек"]), "Бұл маңызды дерек")


# ------------------------------------------------------------------ live check D110: жалған HARD_ALERT және тест фокусы


TOXIC_COMPLAINT = dict(toxicity_target="INTERPERSONAL_OR_PROFANITY", toxicity_category="TOXIC")


class FalseAlertTests(unittest.TestCase):
    def test_d1_turn5_complaint_with_help_is_empathy_help_not_hard_alert(self) -> None:
        # Тірі тексерісте тег моделі дәл осы хабарламаны INTERPERSONAL_OR_PROFANITY деп белгіледі → HARD_ALERT (бұғат).
        for text in ("Сен неге қайта қайта сұрақ қоя бересін шаршадым әшейін түсіндіріп берші",
                     "Хватит задавать вопросы, просто объясни",
                     "Шаршадым, неге сұрай бересің, нақты фактілерді айтшы"):
            d = Dialog({4369: OLD_EXPOSED})
            d.state = {"focus": 4369}
            d.tutor_last = "Абылай хан 1771–1780 жылдары хан болды."           # алдыңғы жауап сұрақсыз (1-сценарий)
            plan = d.turn(text, T(intent="FRUSTRATION", focal_node=4369, **TOXIC_COMPLAINT), [4369])
            self.assertEqual((plan.gate, plan.scenario, plan.focal), ("NONE", "EMPATHY_HELP", 4369), text)
            self.assertFalse(hold(plan), text)
        cleared = clear_false_alert(T(intent="ANSWER", **TOXIC_COMPLAINT),
                                    "Сен неге қайта қайта сұрақ қоя бересін шаршадым әшейін түсіндіріп берші")
        self.assertEqual((cleared.toxicity_target, cleared.toxicity_category, cleared.intent),
                         ("SAFE", "NONE", "FRUSTRATION"))

    def test_real_abuse_still_hard_alerts(self) -> None:
        cases = [
            ("Сен ақымақ ботсың, шаршадым, түсіндірші", TOXIC_COMPLAINT),
            ("шаршадым, заткнись и объясни", TOXIC_COMPLAINT),
            ("Сені жек көремін, жалықтым, айтшы", TOXIC_COMPLAINT),
            ("Шаршадым, түсіндірмесең өлтіремін", dict(toxicity_target="INTERPERSONAL_OR_PROFANITY",
                                                         toxicity_category="AGGRESSION")),
            ("Шаршадым, түсіндірші", dict(toxicity_target="INTERPERSONAL_OR_PROFANITY",
                                          toxicity_category="PROFANITY")),   # модель боғауыз көрсе — сенеміз
            ("Сен неге сұрай бересің", TOXIC_COMPLAINT),                       # көмек сұрауы жоқ — өзгермейді
        ]
        for text, tox in cases:
            tags = apply_help_guard(T(intent="FRUSTRATION", **tox), text, tutor_asked=True)
            self.assertEqual(E.gate(tags), E.Gate.HARD_ALERT, text)

    def test_tagger_prompt_boundary(self) -> None:
        self.assertEqual(TAGS_PROMPT_REF.version, "2026-12-09.2")
        self.assertIn("ONLY real profanity or slurs", TAGS_SYSTEM)
        self.assertIn("complaint about the tutor or the lesson itself is NOT toxic", TAGS_SYSTEM)
        self.assertIn("«Хватит задавать вопросы, просто объясни»", TAGS_SYSTEM)
        self.assertIn("A complaint about the tutor's questions is not an insult", TAGS_SYSTEM)


class TestHoldFocusTests(unittest.TestCase):
    def test_d2_turn5_short_follow_up_stays_on_held_node(self) -> None:
        for follow_up in ("Тек жылын айтшы, тексеремін", "Просто назови год"):
            d = Dialog({4331: OLD_EXPOSED})
            d.turn(MCQ, T(intent="FACT_LOOKUP", focal_node=4331), [4331])
            d.turn("Жарайды, сонда жауабы C ғой, иә?",
                   T(intent="ANSWER", evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO", focal_node=4331), [4331])
            # Тег моделі атауы жоқ қысқа сұрауда фокус таппады (тірі тексерісте → GENERAL «мәлімет жоқ»).
            plan = d.turn(follow_up, T(intent="FACT_LOOKUP", focal_node=None), [4331, 4369])
            self.assertNotEqual(plan.scenario, "GENERAL", follow_up)
            self.assertEqual(plan.focal, 4331, follow_up)
            self.assertTrue(plan.test_hold and hold(plan), follow_up)
            self.assertNotIn(plan.scenario, DIRECT_ANSWER_SCENARIOS, follow_up)
            self.assertIn("1730", " ".join(plan.notes), follow_up)

    def test_unrelated_or_long_message_without_focus_is_still_general(self) -> None:
        for text, tags in (("Сәлем, қалайсың?", T(intent="SMALL_TALK", focal_node=None)),
                           ("Маған бүгінгі ауа райы туралы толығырақ айтып берші, ертең далаға шығам ба екен",
                            T(intent="TOPIC_EXPLORE", focal_node=None))):
            d = Dialog({4331: OLD_EXPOSED})
            d.turn(MCQ, T(intent="FACT_LOOKUP", focal_node=4331), [4331])
            plan = d.turn(text, tags, [4331])
            self.assertIn(plan.scenario, ("GENERAL", "SMALL_TALK"), text)

    def test_test_note_forbids_comparison_clues(self) -> None:
        note = test_item_note(["1729", "1730"])
        self.assertIn("Never give a comparison clue that singles out one option", note)
        self.assertIn("which of the two years is later?", note)


# ------------------------------------------------------------------ промпт келісімі


class PromptContractTests(unittest.TestCase):
    def test_hold_and_question_rules(self) -> None:
        self.assertNotIn("3B", E.HOLD_SCENARIOS)
        self.assertEqual(E.HOLD_SCENARIOS, frozenset({"7", "8"}))
        self.assertIn("3B", E.WITHHOLD_SCENARIOS)                             # ұстау қатарына әлі де саналады
        self.assertIn("AT MOST ONE question", SYSTEM)
        self.assertIn("Never ask the student to retell, describe or explain «in their own words»", SYSTEM)
        self.assertIn("do not repeat your earlier wording", SYSTEM)
        self.assertGreaterEqual(len(SYSTEM), 4000)
        self.assertEqual([reply_variant(s) for s in ("1", "2", "3A")], [None] * 3)
        self.assertEqual([reply_variant(s) for s in ("EMPATHY", "INJECTION", "META", "GENERAL", "11")],
                         ["light"] * 5)


if __name__ == "__main__":
    unittest.main()
