"""GAP-Core Phase B: үш класты диагностика, бір сұрақ саясаты, QuestionGuard, валидаторлар, сурет сүзгісі.

docs/GAP_CORE_SPEC_KK.md §3.2–3.3. LLM жоқ ($0). Негізгі тексеріс — `on` режимі; `shadow` (әдепкі) жауапқа әсер етпейді.
"""

from __future__ import annotations

import json
import os
import unittest
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from app.tutor import service as S
from app.tutor.contracts import Gap, Target, TurnDiagnostics
from app.tutor.diagnostics import communication_gaps, decide, diagnose, jaccard
from app.tutor.domain import GENERIC, HISTORY
from app.tutor.dto import SendMessageRequest
from app.tutor.engine import Tags
from app.tutor.prompts import (
    ANTI_REPEAT_NOTE,
    DEFERRAL_NOTE,
    FACTS_NOTE,
    HOLD_NOTE,
    POLICY_NO_QUESTION_NOTE,
    REPAIR_NOTE,
    SYSTEM,
)
from app.tutor.validation import (
    QuestionGuard,
    analyze_questions,
    chunk_title,
    deferral_phrase,
    filter_visuals,
    validate_reply,
)
from app.tutor.visuals import VisualCandidate
from tests.test_tutor_service import NOW, STUDENT, SUBJECT, FakeDB, FakeGateway, collect, tags as tag_schema

REPEAT_TEXT = "Қалай келесі тақырыпта түсінбедім"
DEMAND_TEXT = "мен сол күйі түсінбедім сен нақты фактілер берген жоқсыңғой"
PREV_TUTOR = "Абылай хан Ресеймен келіссөз жүргізді. Сен қалай ойлайсың, неге?"
REPLY = "Абылай хан 1740 жылы Ресейге адал болуға ант берді. Ол Цинмен де елшілік алмасты. Түсінікті ме?"


def plan(scenario: str = "2", *, notes: tuple[str, ...] = (), test_hold: bool = False, options=None):
    return SimpleNamespace(scenario=scenario, notes=list(notes), test_hold=test_hold, options=options or [])


def diag_for(text: str, *, tutor_last: str = PREV_TUTOR, history: tuple[str, ...] = (), intent: str = "FACT_LOOKUP"):
    return diagnose(Tags(intent=intent, focal_node=1), text=text, tutor_last=tutor_last,
                    tutor_history=list(history) or [tutor_last])


def subtypes(diag: TurnDiagnostics) -> set[str]:
    return {g.subtype for g in diag.gaps}


def stream(guard: QuestionGuard, text: str, size: int) -> str:
    out = "".join(guard.feed(text[i:i + size]) for i in range(0, len(text), size))
    return out + guard.finish()


class DiagnosticsTests(unittest.TestCase):
    def test_repeat_request_triggers_simplify_repair_without_questions(self) -> None:
        diag = diag_for(REPEAT_TEXT)
        self.assertIn("REPEAT_REQUEST", subtypes(diag))
        self.assertIn("OVER_QUESTIONED", subtypes(diag))          # алдыңғы жауап сұрақпен бітті
        self.assertTrue(all(g.cls == "COMMUNICATION" for g in diag.gaps))
        decision = decide(diag, plan(), tutor_last=PREV_TUTOR)
        self.assertEqual((decision.strategy, decision.questions.max_questions), ("REPAIR_SIMPLIFY", 0))
        self.assertIn(REPAIR_NOTE, decision.notes)
        self.assertIn("Абылай хан Ресеймен келіссөз жүргізді.", " ".join(decision.notes))   # қайталамайтын сөйлем
        self.assertIn(POLICY_NO_QUESTION_NOTE, decision.notes)

    def test_fact_demand_with_repeat_gets_facts_and_no_question(self) -> None:
        diag = diag_for(DEMAND_TEXT)
        self.assertTrue({"REPEAT_REQUEST", "FACT_DEMAND"} <= subtypes(diag))
        decision = decide(diag, plan(), tutor_last=PREV_TUTOR)
        self.assertEqual(decision.questions.max_questions, 0)
        self.assertIn(FACTS_NOTE, decision.notes)

    def test_fact_demand_alone_is_direct_facts(self) -> None:
        diag = diag_for("Сұрақ қойма, нақты факт айтшы", tutor_last="Абылай хан туралы айтайын.")
        self.assertEqual(subtypes(diag), {"FACT_DEMAND"})
        decision = decide(diag, plan("4"), tutor_last="")
        self.assertEqual((decision.strategy, decision.questions.max_questions), ("DIRECT_FACTS", 0))

    def test_russian_markers_and_diacritic_folding(self) -> None:
        self.assertIn("REPEAT_REQUEST", subtypes(diag_for("Не понял, объясни еще раз")))
        self.assertIn("REPEAT_REQUEST", subtypes(diag_for("тусинбедим")))
        self.assertIn("FACT_DEMAND", subtypes(diag_for("без вопросов, просто факты")))

    def test_active_test_hold_is_never_bypassed(self) -> None:
        diag = diag_for("түсінбедім, нақты факт бер")
        held = plan("7", notes=(HOLD_NOTE,), test_hold=True, options=["1740", "1771"])
        decision = decide(diag, held, tutor_last=PREV_TUTOR)
        self.assertTrue(decision.questions.hold_answer)
        self.assertEqual(decision.strategy, "HOLD")
        self.assertEqual(decision.questions.max_questions, 1)       # HOLD_NOTE бір бағыттаушы сұрақ талап етеді
        self.assertEqual(decision.questions.forbidden, ("1740", "1771"))
        self.assertNotIn(FACTS_NOTE, decision.notes)
        self.assertNotIn(REPAIR_NOTE, decision.notes)
        self.assertEqual(decision.notes, (ANTI_REPEAT_NOTE,))

    def test_over_questioned_on_minimal_reply_and_clarification(self) -> None:
        self.assertIn("OVER_QUESTIONED", subtypes(diag_for("иә", intent="ANSWER")))
        self.assertIn("OVER_QUESTIONED", subtypes(diag_for("Не деп тұрсың?", intent="OFF_TOPIC")))
        # Мазмұнды жауап — сұраққа жауап берді, GAP жоқ.
        self.assertEqual(subtypes(diag_for("Ол хандықты күшейту үшін солай істеді", intent="ANSWER")), set())
        # Алдыңғы жауапта сұрақ болмаса — OVER_QUESTIONED жоқ.
        self.assertNotIn("OVER_QUESTIONED", subtypes(diag_for("иә", tutor_last="Жақсы.", intent="ANSWER")))

    def test_repetition_risk_jaccard_above_threshold(self) -> None:
        a = "Абылай хан Ресей империясымен дипломатиялық келіссөздер жүргізіп, Орта жүздің тәуелсіздігін сақтады."
        b = "Абылай хан Ресей империясымен дипломатиялық келіссөздер жүргізіп, Орта жүздің тәуелсіздігін қорғады."
        self.assertGreater(jaccard(a, b), 0.6)
        gaps = communication_gaps("иә", tutor_last="Жақсы.", tutor_history=[a, b], intent="ANSWER")
        self.assertEqual([g.subtype for g in gaps], ["REPETITION_RISK"])
        decision = decide(TurnDiagnostics(tags=Tags(), gaps=tuple(gaps)), plan())
        self.assertEqual(decision.questions.max_questions, 0)
        self.assertIn(ANTI_REPEAT_NOTE, decision.notes)
        different = "Бұланты шайқасы 1728 жылы болды, қазақ жасақтары жоңғарларды жеңді."
        self.assertEqual(communication_gaps("иә", tutor_last="", tutor_history=[a, different], intent="ANSWER"), [])

    def test_phase_a_system_gaps_are_kept_and_cognitive_added(self) -> None:
        base = TurnDiagnostics(tags=Tags(), gaps=(Gap("SYSTEM", "FOCUS_INVERSION"),),
                               targets=(Target(1, "primary", "tagger"),))
        tags = Tags(evidence_mode="ACTIVE_CLAIM", arg_depth="ECHO", error_type="MISC")
        diag = diagnose(tags, text="Ол 1730 жылы болды", tutor_last="", tutor_history=[], base=base)
        self.assertEqual([g.cls for g in diag.gaps], ["SYSTEM", "COGNITIVE", "COGNITIVE"])
        self.assertEqual(diag.focal, 1)

    def test_special_routes_get_no_repair_notes(self) -> None:
        for scenario in ("META", "INJECTION", "EMPATHY", "GENERAL"):
            self.assertEqual(decide(diag_for(REPEAT_TEXT), plan(scenario)).notes, ())
        # EMPATHY_HELP сценарийі өзі сұрақсыз: жөндеу ескертпесі бар, бірақ «сұрақ қойма» қайталанбайды.
        decision = decide(diag_for(REPEAT_TEXT), plan("EMPATHY_HELP"), tutor_last=PREV_TUTOR)
        self.assertEqual(decision.questions.max_questions, 0)
        self.assertIn(REPAIR_NOTE, decision.notes)
        self.assertNotIn(POLICY_NO_QUESTION_NOTE, decision.notes)

    def test_new_notes_are_dynamic_not_in_cached_system(self) -> None:
        for note in (POLICY_NO_QUESTION_NOTE, REPAIR_NOTE, FACTS_NOTE, ANTI_REPEAT_NOTE, DEFERRAL_NOTE):
            self.assertNotIn(note, SYSTEM)


class QuestionGuardTests(unittest.TestCase):
    def test_trailing_question_trimmed_for_any_chunking(self) -> None:
        expected = "Абылай хан 1740 жылы Ресейге адал болуға ант берді. Ол Цинмен де елшілік алмасты. "
        for size in (1, 2, 3, 7, 16, len(REPLY)):
            guard = QuestionGuard(0, enforce=True)
            self.assertEqual(stream(guard, REPLY, size), expected, size)
            self.assertEqual(guard.flags, ("QUESTION_TRIMMED",))
            self.assertEqual(guard.text, expected)

    def test_question_in_middle_is_released_when_content_follows(self) -> None:
        text = "Неге солай болды? Себебі жоңғарлар шабуыл жасады. Ойланып көр?"
        for size in (1, 5, len(text)):
            guard = QuestionGuard(0, enforce=True)
            self.assertEqual(stream(guard, text, size), "Неге солай болды? Себебі жоңғарлар шабуыл жасады. ")
            self.assertEqual(guard.flags, ("QUESTION_TRIMMED", "QUESTION_OVERFLOW"))

    def test_single_question_reply_is_never_emptied(self) -> None:
        for size in (1, 4, 100):
            guard = QuestionGuard(0, enforce=True)
            self.assertEqual(stream(guard, "Қай шайқасты айтып тұрсың?", size), "Қай шайқасты айтып тұрсың?")
            self.assertEqual(guard.flags, ("QUESTION_OVERFLOW",))

    def test_newlines_quotes_and_plain_reply(self) -> None:
        guard = QuestionGuard(0, enforce=True)
        self.assertEqual(stream(guard, "Дерек бір.\n\n«Келесі не болды?»", 3), "Дерек бір.\n\n")
        guard = QuestionGuard(0, enforce=True)
        self.assertEqual(stream(guard, "Дерек бір. Дерек екі.", 2), "Дерек бір. Дерек екі.")
        self.assertEqual(guard.flags, ())

    def test_one_question_policy_flags_overflow_only(self) -> None:
        guard = QuestionGuard(1, enforce=True)
        text = "Неге? Қашан? Дерек."
        self.assertEqual(stream(guard, text, 2), text)
        self.assertEqual(guard.flags, ("QUESTION_OVERFLOW",))

    def test_shadow_streams_everything_but_records_would_be_flags(self) -> None:
        guard = QuestionGuard(0, enforce=False)
        self.assertEqual(stream(guard, REPLY, 3), REPLY)
        self.assertEqual(guard.flags, ("QUESTION_TRIMMED",))
        self.assertEqual(analyze_questions(REPLY, 0)[1], guard.flags)


class ValidatorTests(unittest.TestCase):
    def test_dec9_deferral_phrase_is_flagged(self) -> None:
        reply = "Ресей — Қазақстанның көршісі. Абылай хан туралы келесі тақырыпта толығырақ айтамыз."
        self.assertTrue(deferral_phrase(reply))
        self.assertIn("DEFERRAL_PHRASE", validate_reply(reply, scenario="3A").flags)
        self.assertTrue(deferral_phrase("Это мы разберём в следующей теме"))
        self.assertTrue(deferral_phrase("келеси такырыпта"))
        # 5 («кейін ораламыз») мен 9 («Келесі тақырып» көпірі) сценарийлері оны өздері талап етеді.
        self.assertNotIn("DEFERRAL_PHRASE", validate_reply(reply, scenario="9").flags)

    def test_repeat_similar_against_previous_tutor_turn(self) -> None:
        prev = "Абылай хан Ресей империясымен дипломатиялық келіссөздер жүргізіп, Орта жүздің тәуелсіздігін сақтады."
        now = "Абылай хан Ресей империясымен дипломатиялық келіссөздер жүргізіп, Орта жүздің тәуелсіздігін қорғады."
        self.assertEqual(validate_reply(now, scenario="2", previous_tutor=prev).flags, ("REPEAT_SIMILAR",))
        self.assertEqual(validate_reply("Бұланты шайқасы 1728 жылы болды.", scenario="2",
                                        previous_tutor=prev).flags, ())


def visual(vid: str, title: str, *, chunk_id: str | None = None, entities=(), context: str | None = None):
    return VisualCandidate(id=vid, asset_type="diagram", title=title, entities=tuple(entities), book="kazakh7",
                           page=41, webp_rel_path=f"{vid}.webp", chunk_id=chunk_id, context=context)


class VisualGateTests(unittest.TestCase):
    FOREIGN = ["Абылай ханның сыртқы саясаты қандай болды?"]
    NAMES = ["Абылай хан", "абылай"]

    def test_inner_policy_diagram_blocked_on_foreign_policy_query(self) -> None:
        inner = visual("v_inner", "Абылай ханның ішкі саясаты", chunk_id="c1")
        outer = visual("v_outer", "Абылай ханның сыртқы саясаты", chunk_id="c1")
        kept, dropped = filter_visuals([inner, outer], prompt_ids=["c1"], query_texts=self.FOREIGN, pack=HISTORY)
        self.assertEqual([v.id for v in kept], ["v_outer"])
        self.assertEqual(dropped, {"v_inner": "POLARITY:ішкі/сыртқы"})
        # Пакетсіз пәнде полярлық ережесі жоқ.
        kept, _ = filter_visuals([inner], prompt_ids=["c1"], query_texts=self.FOREIGN, pack=GENERIC)
        self.assertEqual(len(kept), 1)

    def test_unlinked_chunk_visual_blocked_unless_it_names_a_target(self) -> None:
        stray = visual("v_stray", "Жоңғар шапқыншылығы картасы", chunk_id="c9", entities=["Жоңғар хандығы"])
        named = visual("v_named", "Абылай хан ордасы", chunk_id="c9")
        kept, dropped = filter_visuals([stray, named], prompt_ids=["c1"], target_names=self.NAMES, pack=HISTORY)
        self.assertEqual([v.id for v in kept], ["v_named"])
        self.assertEqual(dropped, {"v_stray": "NOT_PROMPT_LINKED"})

    def test_context_must_align_with_prompt_chunk_titles(self) -> None:
        cand = visual("v_ctx", "Абылай хан", chunk_id="c9", context="§ 9. Қазақ хандығының құрылуы")
        prompt_title = chunk_title("[Оқулық: kazakh7 | Тақырып: §7-8. Абылай ханның сыртқы саясаты]\nМәтін")
        self.assertEqual(prompt_title, "Абылай ханның сыртқы саясаты")
        _, dropped = filter_visuals([cand], prompt_ids=["c1"], prompt_titles=[prompt_title],
                                    target_names=self.NAMES, pack=HISTORY)
        self.assertEqual(dropped, {"v_ctx": "CONTEXT_MISMATCH"})
        aligned = visual("v_ok", "Абылай хан", chunk_id="c9", context="§ 8. Абылай ханның сыртқы саясаты")
        kept, _ = filter_visuals([aligned], prompt_ids=["c1"], prompt_titles=[prompt_title],
                                 target_names=self.NAMES, pack=HISTORY)
        self.assertEqual([v.id for v in kept], ["v_ok"])

    def test_back_to_back_duplicate_blocked(self) -> None:
        cand = visual("kazakh7_p041_h01", "Абылай хан", chunk_id="c1")
        kept, dropped = filter_visuals([cand], prompt_ids=["c1"], recent_ids=["kazakh7_p041_h01"], pack=HISTORY)
        self.assertEqual((kept, dropped), ([], {"kazakh7_p041_h01": "RECENT_DUPLICATE"}))


class ServiceModeTests(unittest.IsolatedAsyncioTestCase):
    """Толық қадам: алдыңғы жауап сұрақпен бітті, оқушы «түсінбедім … нақты фактілер» дейді, модель тағы сұрақ қояды."""

    PIECES = ["Қазақ хандығы 14", "65 жылы құрылды. Оны Керей мен ", "Жәнібек құрды. Сен қалай ойлайсың", "?"]

    async def turn(self, diagnostics: str | None, validation: str | None) -> tuple[dict, str, str, str]:
        db = FakeDB()
        conv = str(uuid.uuid4())
        db.conversations[conv] = dict(student_id=STUDENT, subject_id=SUBJECT, state="{}")
        db.messages.append(dict(message_id=str(uuid.uuid4()), conversation_id=conv, student_id=STUDENT, role="tutor",
                                text="Қазақ хандығын кім құрды деп ойлайсың?", status="complete", meta="{}",
                                created_at=NOW - timedelta(minutes=1), reply_to=None))
        gw = FakeGateway(tag_schema(intent="TOPIC_EXPLORE"), pieces=list(self.PIECES))
        svc = S.TutorService(db, gateway=gw, clock=lambda: NOW)  # type: ignore[arg-type]
        env = {k: v for k, v in ((S.GAP_DIAGNOSTICS_ENV, diagnostics), (S.GAP_VALIDATION_ENV, validation)) if v}
        with mock.patch.dict(os.environ, env, clear=False):
            for key in (S.GAP_DIAGNOSTICS_ENV, S.GAP_VALIDATION_ENV):
                if key not in env:
                    os.environ.pop(key, None)
            req = SendMessageRequest(client_request_id=uuid.uuid4(), text=DEMAND_TEXT)
            events = await collect(await svc.send(STUDENT, conv, req))
            await svc.close()
        self.assertEqual(events[-1][0], "done")
        streamed = "".join(e[1]["text"] for e in events if e[0] == "token")
        reply = [m for m in db.messages if m["role"] == "tutor"][-1]
        notes = "\n".join(m.content for m in gw.reply_messages if m.role != "system")
        return json.loads(reply["meta"]), reply["text"], streamed, notes

    async def test_on_mode_repairs_and_trims_trailing_question(self) -> None:
        meta, text, streamed, notes = await self.turn("on", "on")
        self.assertEqual(text, "Қазақ хандығы 1465 жылы құрылды. Оны Керей мен Жәнібек құрды.")
        self.assertEqual(streamed.rstrip(), text)           # клиент сұрақты көрмеді
        gap = meta["gap"]                                   # Phase C: бір конверт
        decision = gap["decision"]
        self.assertEqual((gap["modes"]["diagnostics"], decision["strategy"], decision["max_questions"]),
                         ("on", "REPAIR_SIMPLIFY", 0))
        subtypes = {e["gap_subtype"] for e in gap["events"]}
        self.assertTrue({"REPEAT_REQUEST", "FACT_DEMAND", "OVER_QUESTIONED"} <= subtypes)
        self.assertEqual(gap["validation_flags"], ["QUESTION_TRIMMED"])
        self.assertEqual(gap["shadow"], {})
        self.assertEqual(meta["question_marks"], 0)
        for note in (REPAIR_NOTE, FACTS_NOTE, POLICY_NO_QUESTION_NOTE, DEFERRAL_NOTE):
            self.assertIn(note, notes)

    async def test_shadow_default_records_but_does_not_interfere(self) -> None:
        meta, text, streamed, notes = await self.turn(None, None)
        self.assertEqual(text, "".join(self.PIECES))
        self.assertEqual(streamed, text)
        gap = meta["gap"]
        self.assertEqual((gap["modes"]["diagnostics"], gap["modes"]["validation"]), ("shadow", "shadow"))
        self.assertEqual(gap["shadow"], {"notes": 4, "validation": True})        # есептелді, қолданылмады
        self.assertEqual(gap["validation_flags"], ["QUESTION_TRIMMED"])         # «on болса кесілер еді»
        self.assertEqual(gap["knowledge"]["visual_dropped"], {})
        for note in (REPAIR_NOTE, FACTS_NOTE, POLICY_NO_QUESTION_NOTE, DEFERRAL_NOTE):
            self.assertNotIn(note, notes)

    async def test_off_computes_nothing(self) -> None:
        meta, text, _, _ = await self.turn("off", "off")
        self.assertEqual(text, "".join(self.PIECES))
        gap = meta["gap"]                                   # targets shadow-да: конверт бар, Phase B бөлігі бос
        self.assertEqual((gap["modes"]["diagnostics"], gap["modes"]["validation"]), ("off", "off"))
        self.assertEqual((gap["decision"]["strategy"], gap["validation_flags"]), (None, []))
        self.assertEqual([e for e in gap["events"] if e["gap_class"] == "COMMUNICATION"], [])


# OOD stress test 2026-12-10: F4 (маркерлер) және F5 (max_questions=1 бойынша QuestionGuard) регрессиясы.
class OodMarkerTests(unittest.TestCase):
    def test_confusion_and_simplify_request_is_repair_without_questions(self) -> None:
        diag = diag_for("шатасып кеттім, қарапайым мысалмен бөліп айтшы", intent="TOPIC_EXPLORE")
        self.assertIn("REPEAT_REQUEST", subtypes(diag))
        decision = decide(diag, plan(), tutor_last=PREV_TUTOR)
        self.assertEqual((decision.strategy, decision.questions.max_questions), ("REPAIR_SIMPLIFY", 0))
        self.assertIn(REPAIR_NOTE, decision.notes)

    def test_new_repeat_markers_kk_ru_and_folded(self) -> None:
        for text in ("шатастым", "түк ұқпадым", "ұқпадым ғой", "жеңілдетіп айтшы", "оңайырақ түсіндірші",
                     "шатасып кеттим", "тук укпадым", "не догоняю", "я запутался", "запуталась совсем",
                     "можно попроще?"):
            self.assertIn("REPEAT_REQUEST", subtypes(diag_for(text, tutor_last="Жақсы.")), text)

    def test_negated_or_historical_forms_do_not_trigger_repair(self) -> None:
        for text in ("шатаспадым, бәрі анық", "түсіндім, рахмет", "қарапайым халық қалай өмір сүрді?",
                     "салықты жеңілдетіп отырды ма?", "Тәуке хан заңдарды оңай қабылдатты ма?"):
            self.assertNotIn("REPEAT_REQUEST", subtypes(diag_for(text, tutor_last="Жақсы.")), text)

    def test_fact_demand_without_fluff_is_direct_facts(self) -> None:
        diag = diag_for("жалпы сөзсіз нақты жылдарын берші", tutor_last="Кенесары хан туралы айтайын.")
        self.assertEqual(subtypes(diag), {"FACT_DEMAND"})
        decision = decide(diag, plan("4"), tutor_last="")
        self.assertEqual((decision.strategy, decision.questions.max_questions), ("DIRECT_FACTS", 0))
        for text in ("нақты дата керек", "без воды, только даты", "дай конкретные факты", "конкретные даты"):
            self.assertIn("FACT_DEMAND", subtypes(diag_for(text, tutor_last="Жақсы.")), text)


class OodQuestionGuardOneTests(unittest.TestCase):
    TWO = "Жеті жарғы елді біріктірді. Неге солай болды деп ойлайсың? Тағы қандай заң білесің?"
    KEPT = "Жеті жарғы елді біріктірді. Неге солай болды деп ойлайсың? "

    def test_second_trailing_question_trimmed_for_any_chunking(self) -> None:
        for size in range(1, len(self.TWO) + 1):
            guard = QuestionGuard(1, enforce=True)
            self.assertEqual(stream(guard, self.TWO, size), self.KEPT, size)
            self.assertEqual(guard.flags, ("QUESTION_TRIMMED",))
            self.assertEqual(guard.text, self.KEPT)
        self.assertEqual(analyze_questions(self.TWO, 1), (self.KEPT, ("QUESTION_TRIMMED",)))

    def test_shadow_one_question_records_would_trim(self) -> None:
        guard = QuestionGuard(1, enforce=False)
        self.assertEqual(stream(guard, self.TWO, 4), self.TWO)
        self.assertEqual(guard.flags, ("QUESTION_TRIMMED",))

    def test_single_allowed_question_is_kept(self) -> None:
        text = "Жеті жарғы елді біріктірді. Неге солай болды деп ойлайсың?"
        for size in (1, 3, 100):
            guard = QuestionGuard(1, enforce=True)
            self.assertEqual(stream(guard, text, size), text)
            self.assertEqual(guard.flags, ())

    def test_all_questions_reply_keeps_first_and_is_never_empty(self) -> None:
        for size in (1, 5, 100):
            guard = QuestionGuard(1, enforce=True)
            self.assertEqual(stream(guard, "Қай хан? Қай жылы?", size), "Қай хан? ")
            self.assertEqual(guard.flags, ("QUESTION_TRIMMED",))

    def test_mid_text_overflow_is_flagged_not_trimmed(self) -> None:
        text = "Неге? Қашан? Дерек."
        guard = QuestionGuard(1, enforce=True)
        self.assertEqual(stream(guard, text, 2), text)
        self.assertEqual(guard.flags, ("QUESTION_OVERFLOW",))

    def test_question_mark_inside_code_is_not_a_question(self) -> None:
        code = "Си тілінде `x = a > b ? a : b` деп жазылады. Python-да ```\nprint(a if a > b else b)  # ?\n``` болады."
        for maximum in (0, 1):
            for size in (1, 3, 7, len(code)):
                guard = QuestionGuard(maximum, enforce=True)
                self.assertEqual(stream(guard, code, size), code, (maximum, size))
                self.assertEqual(guard.flags, ())
        tail = code + " Түсінікті ме?"
        guard = QuestionGuard(1, enforce=True)
        self.assertEqual(stream(guard, tail, 3), tail)
        self.assertEqual(guard.flags, ())

    def test_quoted_question_inside_sentence_is_not_a_boundary(self) -> None:
        text = "Жеті жарғы елді біріктірді. Осыны «неге мұндай заң керек болды?» деген жағынан айтайын ба?"
        for size in (1, 4, 100):
            guard = QuestionGuard(1, enforce=True)
            self.assertEqual(stream(guard, text, size), text)
            self.assertEqual(guard.flags, ())



if __name__ == "__main__":
    unittest.main()
