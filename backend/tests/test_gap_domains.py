"""GAP-Core Phase C: пәндер арасындағы регрессия (docs/GAP_CORE_SPEC_KK.md §2–§4). DB-сыз фикстуралар, LLM жоқ ($0).

* тарих пен географияның қарама-қарсы мақсат басымдығы;
* Phase B edge case #1: «Абылай ханның Ресеймен байланысы» («сыртқы» сөзісіз) «ішкі саясат» суретін бөгейді;
* география мен информатиканың `expand_term`-і, информатиканың `ReplyFilter` аралықтары, `style="…"` түзетуі;
* біріктірілген `meta["gap"]` v1: схема, ≤ 1 KB, оқушы мәтіні жоқ, `pending_gaps → prev` екі қадамда;
* `CANDIDATES` / `ALIAS_PAGE` пәннің кітаптарымен шектелуі.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import unittest
import uuid
from datetime import timedelta
from unittest import mock

from app import visual_assets as VA
from app.tutor import queries as Q
from app.tutor import retrieval as R
from app.tutor import service as S
from app.tutor.contracts import DecisionPlan, Gap, QuestionPolicy, Target, TurnDiagnostics
from app.tutor.domain import GENERIC, GEOGRAPHY, HISTORY, INFORMATICS, SubjectSlugs, registry
from app.tutor.dto import SendMessageRequest
from app.tutor.engine import Tags
from app.tutor.reply_filter import ReplyFilter
from app.tutor.retrieval import NodeInfo
from app.tutor.targets import resolve_targets
from app.tutor.trace import MAX_TRACE_BYTES, build_trace, pending_from, resolve_prev, size
from app.tutor.validation import filter_visuals
from app.tutor.visuals import VisualCandidate
from tests.test_tutor_service import NOW, STUDENT, SUBJECT, FakeDB, FakeGateway, collect, tags as tag_schema

PERSON, PLACE = 1, 2
CYRILLIC = re.compile(r"[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі]")


def node(node_id: int, name: str, entity_type: str) -> NodeInfo:
    return NodeInfo(node_id=node_id, name=name, entity_type=entity_type, description="", entity_ids=(name,),
                    grade=8, paragraph_no="1", topic_id=f"t#{node_id}", order_key=node_id)


class RegistryAndRankingTests(unittest.TestCase):
    def test_all_packs_registered_and_visual_slugs_extended(self) -> None:
        self.assertIs(registry.for_subject("geography"), GEOGRAPHY)
        self.assertIs(registry.for_subject("informatics"), INFORMATICS)
        self.assertIs(registry.for_subject("history"), HISTORY)
        self.assertIs(registry.for_subject("chemistry"), GENERIC)
        self.assertEqual(VA.SUBJECT_BY_SLUG["geography"], "geography")
        self.assertEqual(VA.SUBJECT_BY_SLUG["informatics"], "informatics")
        self.assertEqual(VA.SUBJECT_BY_SLUG["history"], "kz_history")      # бұрынғы кілттер өзгермеді
        self.assertTrue(INFORMATICS.allow_code_blocks and not GEOGRAPHY.allow_code_blocks)
        self.assertEqual(GEOGRAPHY.clarifying_visual_types, frozenset({"map", "chart", "diagram", "table"}))

    def test_history_and_geography_rank_targets_oppositely(self) -> None:
        info = {PERSON: node(PERSON, "Шоқан Уәлиханов", "person"), PLACE: node(PLACE, "Іле Алатауы", "location")}
        tags = Tags(focal_node=PLACE, bridge_node=PERSON)
        text = "Шоқан Уәлиханов пен Іле Алатауының байланысы"
        hist = resolve_targets(tags, lexical=[], info=info, text=text, pack=HISTORY)
        geo = resolve_targets(tags, lexical=[], info=info, text=text, pack=GEOGRAPHY)
        self.assertEqual((hist.focal, hist.pair), (PERSON, PLACE))      # тарих: тұлға > жер
        self.assertEqual((geo.focal, geo.pair), (PLACE, PERSON))        # география: жер > тұлға
        self.assertIn("FOCUS_INVERSION", {g.subtype for g in hist.gaps})
        self.assertNotIn("FOCUS_INVERSION", {g.subtype for g in geo.gaps})

    def test_geography_keeps_locations_as_prerequisites_without_chronology(self) -> None:
        focal, place = node(PERSON, "Арал теңізі", "natural_object"), node(PLACE, "Орта Азия", "location")
        self.assertTrue(GEOGRAPHY.prereq_eligible(focal, place))
        self.assertFalse(HISTORY.prereq_eligible(focal, place))
        self.assertFalse(GEOGRAPHY.prereq_eligible(focal, place, fanout=50))   # мега-хаб бәрібір алынады
        self.assertIsNone(GEOGRAPHY.time_anchor("XVIII ғасыр, 1771 жыл"))


class EdgeCaseOneTests(unittest.TestCase):
    """Phase B edge case #1: шет мемлекетпен байланыс сұрағы — сыртқы саясат контексі («сыртқы» сөзі болмаса да)."""

    INNER = "Абылай ханның ішкі саясаты"

    def test_relation_with_foreign_state_blocks_inner_policy_visual(self) -> None:
        self.assertEqual(HISTORY.visual_conflict(self.INNER, ["Абылай ханның Ресеймен байланысы"]),
                         "POLARITY:ішкі/сыртқы")
        self.assertEqual(HISTORY.visual_conflict("Внутренняя политика Абылай хана",
                                                 ["Связь Абылай хана с Россией"]), "POLARITY:внутрен/внешн")
        self.assertEqual(HISTORY.visual_conflict(self.INNER, ["Абылайдың Цин империясымен елшілік қатынасы"]),
                         "POLARITY:ішкі/сыртқы")

    def test_dec9_typo_is_covered_by_target_names(self) -> None:
        # «Рсеймен» — опечатка; service мақсат атауларын («Ресей») да контекстке қосады.
        cand = VisualCandidate(id="kazakh7_p041_h01", asset_type="diagram", title=self.INNER, entities=(),
                               book="kazakh7", page=41, webp_rel_path="x.webp", chunk_id="c1")
        kept, dropped = filter_visuals([cand], prompt_ids=["c1"], pack=HISTORY,
                                       query_texts=["Абылай ханның Рсеймен байланысы", "Абылай хан", "Ресей"])
        self.assertEqual((kept, dropped), ([], {"kazakh7_p041_h01": "POLARITY:ішкі/сыртқы"}))

    def test_no_false_block_without_foreign_relation(self) -> None:
        self.assertIsNone(HISTORY.visual_conflict(self.INNER, ["Абылай хан туралы айтшы"]))
        self.assertIsNone(HISTORY.visual_conflict(self.INNER, ["Абылайдың ішкі және сыртқы саясаты"]))
        self.assertIsNone(HISTORY.visual_conflict(self.INNER, ["Бұланты мен Аңырақай шайқасы"]))
        self.assertIsNone(HISTORY.visual_conflict("Абылай ханның сыртқы саясаты", ["Абылайдың Ресеймен байланысы"]))
        self.assertIsNone(GEOGRAPHY.visual_conflict(self.INNER, ["Абылай ханның Ресеймен байланысы"]))


class ExpandTermTests(unittest.TestCase):
    def test_geography_keeps_ranges_and_units(self) -> None:
        for term in ("100–200 м", "-40°c", "1500-2000 мм жауын-шашын"):
            self.assertEqual(GEOGRAPHY.expand_term(term), [term])
        self.assertEqual(HISTORY.expand_term("1465-1466"), ["1465", "1466"])     # тарихтың жыл аралығы қалды
        terms = R.keyword_terms(["100–200 м"], ["-40°C"], expand=GEOGRAPHY.expand_term)
        self.assertEqual([t for t, _ in terms], ["-40°c", "100–200 м"])

    def test_informatics_keeps_formulas_and_cell_ranges(self) -> None:
        self.assertEqual(INFORMATICS.expand_term("=сумм(a1:a5)"), ["=сумм(a1:a5)", "сумм"])
        self.assertEqual(INFORMATICS.expand_term("=срзнач(b2:b10)"), ["=срзнач(b2:b10)", "срзнач"])
        self.assertEqual(INFORMATICS.expand_term("a1:a5"), ["a1:a5"])


class ReplyFilterSpanTests(unittest.TestCase):
    CODE = ('Формула: =СУММ(A1:A5) және =СРЗНАЧ(B2:B10). HTML: <div style="color:red">мәтін</div>. '
            "Python: x**2, `**kwargs` және __init__; JS: a && b.")

    def run_filter(self, text: str, size: int, pack=None) -> str:
        flt = ReplyFilter(pack=pack)
        out = "".join(flt.feed(text[i:i + size]) for i in range(0, len(text), size))
        return out + flt.finish()

    def test_informatics_code_survives_any_chunking(self) -> None:
        for size in (1, 3, 7, len(self.CODE)):
            self.assertEqual(self.run_filter(self.CODE, size, INFORMATICS), self.CODE, size)

    def test_internal_route_leaks_are_still_stripped(self) -> None:
        leak = "style=CLEAR_EXPLAINER Абылай хан. <route>scenario=3A; voice=LIVELY</route>Жауап =СУММ(A1:A5)."
        for size in (1, 4, len(leak)):
            # 1 әріптік ағында `<route>` алдындағы бос орын екі еселенеді — пакетсіз де солай (бұрыннан бар).
            out = " ".join(self.run_filter(leak, size, INFORMATICS).split())
            self.assertEqual(out, "Абылай хан. Жауап =СУММ(A1:A5).", size)

    def test_style_fix_without_pack(self) -> None:
        # Тарих пакеті аралық қорғамайды, бірақ `style="…"` HTML атрибуты енді бүлінбейді.
        html = 'Мысал: <div style="color:red">қызыл</div>'
        self.assertEqual(self.run_filter(html, 2, HISTORY), html)
        self.assertEqual(self.run_filter(html, 2), html)
        self.assertEqual(self.run_filter("Мәтін style= соңы", 3), "Мәтін соңы")


def gap_diag() -> TurnDiagnostics:
    return TurnDiagnostics(
        tags=Tags(focal_node=4369),
        gaps=(Gap("SYSTEM", "FOCUS_INVERSION", "tagger:location->rank:person"),
              Gap("SYSTEM", "LEXICAL_MISS", "fuzzy:рсеимен->53"),
              Gap("COMMUNICATION", "REPEAT_REQUEST", "marker:repeat")),
        targets=(Target(4369, "primary", "tagger"), Target(53, "pair", "fuzzy")), relation_query=True,
    )


class OodPowerAndStopWordTests(unittest.TestCase):
    """OOD 2026-12-10: бос орынды `i ** 2` барлық пакетте сақталады; пакеттің жалпы сөздері мақсат өзегі емес."""

    TEXT = "Квадрат: i ** 2 және x ** 2, (a + b) ** 2, x**2. **Маңызды** ереже."
    EXPECTED = "Квадрат: i ** 2 және x ** 2, (a + b) ** 2, x**2. Маңызды ереже."

    def test_spaced_power_survives_every_pack_and_chunking(self) -> None:
        for pack in (None, HISTORY, GEOGRAPHY, INFORMATICS, GENERIC):
            for size in (1, 2, 3, 5, len(self.TEXT)):
                filt = ReplyFilter(pack=pack)
                out = "".join(filt.feed(self.TEXT[i:i + size]) for i in range(0, len(self.TEXT), size))
                self.assertEqual(out + filt.finish(), self.EXPECTED, (getattr(pack, "key", None), size))

    def test_prose_bold_with_spaces_is_still_stripped(self) -> None:
        for pack in (HISTORY, GEOGRAPHY):
            filt = ReplyFilter(pack=pack)
            self.assertNotIn("**", filt.feed("Абылай ** хан ** — қолбасшы.") + filt.finish())

    def test_pack_generic_and_title_words_are_stop_words(self) -> None:
        from app.tutor.targets import content_words, stop_words, target_names
        stop = stop_words(HISTORY)
        self.assertEqual(content_words("Қасым ханның қасқа жолы", stop), ["касым", "каска", "жолы"])
        self.assertEqual(content_words("Деректер", stop), [])
        self.assertEqual(target_names("Аңырақай шайқасы"), ("Аңырақай шайқасы", "аңырақай"))
        self.assertTrue(stop_words(GENERIC) <= stop and stop_words(GEOGRAPHY) is not None)

    def test_geography_relation_needs_two_named_places(self) -> None:
        info = {PLACE: NodeInfo(node_id=PLACE, name="Іле Алатауы", entity_type="location", description="",
                                entity_ids=("Іле Алатауы",), grade=8, paragraph_no="1", topic_id="t", order_key=1),
                3: NodeInfo(node_id=3, name="Балқаш көлі", entity_type="natural_object", description="",
                            entity_ids=("Балқаш көлі",), grade=8, paragraph_no="1", topic_id="t", order_key=3)}
        on = resolve_targets(Tags(focal_node=PLACE), lexical=[PLACE, 3], info=info,
                             text="Іле Алатауы мен Балқаш көлінің байланысы", pack=GEOGRAPHY)
        self.assertEqual((on.relation_query, on.focal, on.pair), (True, PLACE, 3))
        off = resolve_targets(Tags(focal_node=PLACE), lexical=[PLACE], info=info,
                              text="Іле Алатауының биіктігі мен ауданын айтшы", pack=GEOGRAPHY)
        self.assertEqual((off.relation_query, off.pair), (False, None))


class TraceTests(unittest.TestCase):
    MODES = {"targets": "on", "diagnostics": "on", "validation": "shadow"}

    def trace(self, **kw):
        base = dict(
            subject="history", pack=HISTORY, modes=self.MODES, diag=gap_diag(),
            decision=DecisionPlan(plan=None, strategy="REPAIR_SIMPLIFY", questions=QuestionPolicy(max_questions=0)),
            scenario="3A", targets_applied=True, chunks=3, per_target={4369: 2, 53: 1},
            visual_dropped={"kazakh7_p041_h01": "POLARITY:ішкі/сыртқы"}, validation_flags=["DEFERRAL_PHRASE"],
            prev={"REPEAT_REQUEST": "RESOLVED"},
        )
        base.update(kw)
        return build_trace(**base)

    def test_schema_matches_spec(self) -> None:
        trace = self.trace()
        self.assertEqual(set(trace), {"v", "subject", "pack", "modes", "events", "decision", "knowledge",
                                      "validation_flags", "shadow", "prev"})
        self.assertEqual((trace["v"], trace["pack"]), (1, "history@1"))
        self.assertEqual(trace["decision"], {"strategy": "REPAIR_SIMPLIFY", "scenario": "3A", "max_questions": 0,
                                             "hold": False, "targets": [4369, 53]})
        self.assertEqual(trace["knowledge"]["per_target"], {"4369": 2, "53": 1})
        self.assertEqual([e["action"] for e in trace["events"]], ["SWAP_TARGETS", "FUZZY_TARGET", "REPAIR_SIMPLIFY"])
        self.assertEqual(trace["shadow"], {"validation": True})

    def test_no_raw_student_text_and_size_budget(self) -> None:
        trace = self.trace()
        events = json.dumps(trace["events"], ensure_ascii=False)
        self.assertNotIn("рсеимен", events)
        self.assertIsNone(CYRILLIC.search(events))
        self.assertLessEqual(size(trace), MAX_TRACE_BYTES)
        many = TurnDiagnostics(tags=Tags(), gaps=tuple(Gap("COGNITIVE", f"SUBTYPE_{i:02d}", "x" * 200)
                                                         for i in range(20)))
        huge = self.trace(diag=many, visual_dropped={f"asset_{i:03d}_long_identifier": "NOT_PROMPT_LINKED"
                                                     for i in range(20)})
        self.assertLessEqual(size(huge), MAX_TRACE_BYTES)
        self.assertTrue(huge["events"])

    def test_pending_and_prev_rules(self) -> None:
        pending = pending_from(gap_diag())
        self.assertEqual(pending, [{"c": "SYSTEM", "s": "FOCUS_INVERSION", "t": 4369},
                                   {"c": "SYSTEM", "s": "LEXICAL_MISS", "t": 53},
                                   {"c": "COMMUNICATION", "s": "REPEAT_REQUEST", "t": 4369}])
        self.assertNotIn("рсеимен", json.dumps(pending, ensure_ascii=False))
        again = TurnDiagnostics(tags=Tags(), gaps=(Gap("COMMUNICATION", "REPEAT_REQUEST"),))
        prev = resolve_prev(pending, current=again, tags=Tags(intent="ANSWER", focal_node=4369),
                            text="Түсінбедім әлі")
        self.assertEqual(prev["REPEAT_REQUEST"], "RECURRENCE")
        self.assertEqual(prev["LEXICAL_MISS"], "RESOLVED")
        self.assertEqual(prev["FOCUS_INVERSION"], "RESOLVED")         # тек ANSWER: мақсат қайта сұралмады
        fine = resolve_prev(pending, current=None, tags=Tags(intent="TOPIC_EXPLORE", focal_node=4369),
                            text="Енді түсіндім, Ресейге елші жіберген")
        self.assertEqual((fine["REPEAT_REQUEST"], fine["FOCUS_INVERSION"]), ("RESOLVED", "UNRESOLVED"))
        self.assertEqual(resolve_prev([{"c": "COMMUNICATION", "s": "FACT_DEMAND"}], current=None, tags=Tags(),
                                      text="иә")["FACT_DEMAND"], "UNRESOLVED")
        self.assertEqual(resolve_prev("broken", current=None, tags=Tags(), text="x"), {})


class SubjectScopeTests(unittest.TestCase):
    class Conn:
        def __init__(self) -> None:
            self.calls: list[tuple[str, tuple]] = []

        async def fetchrow(self, sql, *args):
            self.calls.append((sql, args))
            return {"ranked": "[]", "nodes": "[]", "prev_prereqs": "[]"}

        async def fetch(self, sql, *args):
            self.calls.append((sql, args))
            return []

    def test_candidates_sql_scoped_only_when_books_known(self) -> None:
        conn = self.Conn()
        asyncio.run(R.candidates(conn, [], chunk_vector=1, explicit_ids=[7], prev_focus=None, subject_id=None,
                                 books=("kazakh6.md", "kazakh7.md")))
        sql, args = conn.calls[-1]
        self.assertIs(sql, Q.CANDIDATES_SCOPED)
        self.assertEqual(sql.count("n.book = any($7::text[])"), 3)          # vn, pre, nodes
        self.assertEqual((len(args), args[-1]), (7, ["kazakh6.md", "kazakh7.md"]))
        asyncio.run(R.candidates(conn, [], chunk_vector=1, explicit_ids=[7], prev_focus=None, subject_id=None))
        sql, args = conn.calls[-1]
        self.assertIs(sql, Q.CANDIDATES)
        self.assertNotIn("n.book", sql)
        self.assertEqual(len(args), 6)                                       # бұрынғы сұрау өзгермеді

    def test_alias_page_scoped_only_when_books_known(self) -> None:
        conn = self.Conn()
        asyncio.run(R.alias_rows(conn, books=("geo8.md",)))
        sql, args = conn.calls[-1]
        self.assertIs(sql, Q.ALIAS_PAGE_SCOPED)
        self.assertIn("n.book = any($4::text[])", sql)
        self.assertEqual(args, (-1, "", R.ALIAS_PAGE_ROWS, ["geo8.md"]))
        asyncio.run(R.alias_rows(conn))
        self.assertEqual(conn.calls[-1], (Q.ALIAS_PAGE, (-1, "", R.ALIAS_PAGE_ROWS)))
        self.assertNotIn("n.book = any", Q.ALIAS_PAGE)

    def test_subject_books_loaded_once_in_warm_cache(self) -> None:
        class Rag:
            async def fetch(self, sql, *args):
                assert "tutor:domain_subjects" in sql and "corpus.textbooks" in sql
                return [dict(id="g", slug="geography", books=["geo8.md", "geo7.md", None]),
                        dict(id="h", slug="history", books=[])]
        slugs = SubjectSlugs()
        self.assertEqual(slugs.books_for("g"), ())                            # кэш әлі жоқ — шектелмейді
        asyncio.run(slugs.load(Rag()))
        self.assertEqual(slugs.books_for("g"), ("geo7.md", "geo8.md"))
        self.assertEqual((slugs.books_for("h"), slugs.books_for("x")), ((), ()))
        self.assertEqual((slugs.pack_for("g")[0], slugs.slug_for("g")), (GEOGRAPHY, "geography"))


class ScopedDB(FakeDB):
    """FakeDB + CANDIDATES_SCOPED: 7-параметр (кітаптар) жазылады, түйіндер кітабы бойынша сүзіледі."""

    def __init__(self) -> None:
        super().__init__()
        self.candidate_books: list[list[str]] = []

    def _candidates(self, args: tuple):
        if len(args) == 7:
            self.candidate_books.append(args[6])
            args = args[:6]
        return super()._candidates(args)


class TwoTurnTests(unittest.IsolatedAsyncioTestCase):
    """`pending_gaps` FINALIZE-тың күй жазбасымен келесі қадамға өтеді; қадамдағы SQL тізімі өзгермейді."""

    async def asyncSetUp(self) -> None:
        self.db = ScopedDB()
        self.conv = str(uuid.uuid4())
        self.db.conversations[self.conv] = dict(student_id=STUDENT, subject_id=SUBJECT, state="{}")
        self.db.messages.append(dict(message_id=str(uuid.uuid4()), conversation_id=self.conv, student_id=STUDENT,
                                     role="tutor", text="Қазақ хандығын кім құрды деп ойлайсың?", status="complete",
                                     meta="{}", created_at=NOW - timedelta(minutes=5), reply_to=None))

    async def send(self, text: str, *, books: list[str] | None = None) -> dict:
        gw = FakeGateway(tag_schema(intent="TOPIC_EXPLORE"), pieces=["Қазақ хандығы 1465 жылы құрылды."])
        svc = S.TutorService(self.db, gateway=gw, clock=lambda: NOW)  # type: ignore[arg-type]
        if books is not None:
            class Rag:
                async def fetch(self, sql, *args):
                    return [dict(id=SUBJECT, slug="history", books=books)]
            await svc._subjects.load(Rag())
        with mock.patch.dict(os.environ, {S.GAP_DIAGNOSTICS_ENV: "on", S.GAP_VALIDATION_ENV: "on"}):
            events = await collect(await svc.send(STUDENT, self.conv, SendMessageRequest(
                client_request_id=uuid.uuid4(), text=text)))
            await svc.close()
        self.assertEqual(events[-1][0], "done")
        reply = [m for m in self.db.messages if m["role"] == "tutor"][-1]
        return json.loads(reply["meta"])

    def state(self) -> dict:
        return json.loads(self.db.conversations[self.conv]["state"])

    async def test_repeat_request_resolved_on_next_turn(self) -> None:
        first = await self.send("түсінбедім, қайта түсіндірші")
        self.assertEqual(first["gap"]["prev"], {})
        self.assertIn({"c": "COMMUNICATION", "s": "REPEAT_REQUEST", "t": 1}, self.state()["pending_gaps"])
        second = await self.send("Енді түсіндім, оны Керей мен Жәнібек құрды")
        self.assertEqual(second["gap"]["prev"]["REPEAT_REQUEST"], "RESOLVED")
        self.assertNotIn("pending_gaps", self.state())                     # жаңа GAP жоқ — күй тазарды
        for meta in (first, second):
            raw = json.dumps(meta["gap"], ensure_ascii=False)
            self.assertNotIn("түсінбедім", raw)
            self.assertLessEqual(size(meta["gap"]), MAX_TRACE_BYTES)

    async def test_repeat_request_recurrence(self) -> None:
        await self.send("түсінбедім")
        second = await self.send("сол күйі түсінбедім")
        self.assertEqual(second["gap"]["prev"]["REPEAT_REQUEST"], "RECURRENCE")

    async def test_scoped_candidates_without_extra_queries(self) -> None:
        await self.send("Қазақ хандығы туралы айтшы", books=["kazakh6.md"])
        self.assertEqual(self.db.candidate_books, [["kazakh6.md"]])
        self.assertEqual(self.db.queries.count("candidates"), 1)
        self.assertNotIn("domain_subjects", self.db.queries)               # кэш warm-да, қадамда емес


if __name__ == "__main__":
    unittest.main()
