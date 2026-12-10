"""GAP-Core Phase A: DomainPack, HistoryDomainPack, resolve_targets, multi-target retrieval (docs/GAP_CORE_SPEC_KK.md).

Live check 2026-12-09: «Абылай ханның Рсеймен байланысы» — тегер Ресейді (location) фокус етті, «Рсеймен» опечаткасы
салдарынан Ресей атауы табылмады. `TUTOR_GAP_TARGETS=on` болса: [primary Абылай хан, pair Ресей],
Gap(SYSTEM, FOCUS_INVERSION) және Gap(SYSTEM, LEXICAL_MISS). `shadow` (әдепкі) — тек meta, маршрут өзгермейді.
"""

from __future__ import annotations

import json
import os
import unittest
import uuid
from unittest import mock

from app.tutor import service as S
from app.tutor.domain import GENERIC, HISTORY, SubjectSlugs, registry
from app.tutor.domain import history as H
from app.tutor.engine import Tags
from app.tutor.prompts import ROLE_LABELS, SYSTEM, NodeLine, _node_block
from app.tutor.retrieval import NodeInfo, compose_chunk_rows
from app.tutor.targets import fuzzy_mentions, resolve_targets, target_names
from tests.test_tutor_service import NOW, STUDENT, SUBJECT, FakeDB, FakeGateway, collect, tags as tag_schema
from app.tutor.dto import SendMessageRequest

ABYLAI, RUSSIA, BULANTY, ANYRAKAI = 10, 11, 20, 21
ABYLAI_TEXT = "Абылай ханның Рсеймен байланысы"


def node(node_id: int, name: str, entity_type: str, description: str = "", grade: int = 7) -> NodeInfo:
    return NodeInfo(node_id=node_id, name=name, entity_type=entity_type, description=description,
                    entity_ids=(name,), grade=grade, paragraph_no="7", topic_id=f"t#{node_id}", order_key=node_id)


INFO = {
    ABYLAI: node(ABYLAI, "Абылай хан", "person", "XVIII ғасырдағы қазақ ханы"),
    RUSSIA: node(RUSSIA, "Ресей", "location", "Көрші мемлекет", grade=5),
    BULANTY: node(BULANTY, "Бұланты шайқасы", "historical_event", "1728 жылы"),
    ANYRAKAI: node(ANYRAKAI, "Аңырақай шайқасы", "historical_event", "1730 жылы"),
}


class RegistryTests(unittest.TestCase):
    def test_history_slugs_map_to_history_pack(self) -> None:
        self.assertIs(registry.for_subject("history"), HISTORY)
        self.assertIs(registry.for_subject("world_history"), HISTORY)

    def test_unknown_subject_is_generic_not_history(self) -> None:
        self.assertIs(registry.for_subject("chemistry"), GENERIC)
        self.assertIs(registry.for_subject(None), GENERIC)

    def test_subject_slugs_cold_cache_uses_corpus_default(self) -> None:
        slugs = SubjectSlugs()
        self.assertEqual(slugs.pack_for(str(uuid.uuid4())), (HISTORY, "default"))

    async def _load(self, slugs: SubjectSlugs, rows: list[dict]) -> None:
        class Rag:
            async def fetch(self, sql: str, *args):
                assert "tutor:domain_subjects" in sql
                return rows
        await slugs.load(Rag())

    def test_subject_slugs_loaded_cache_resolves_by_id(self) -> None:
        import asyncio
        geo, hist = str(uuid.uuid4()), str(uuid.uuid4())
        slugs = SubjectSlugs()
        asyncio.run(self._load(slugs, [dict(id=hist, slug="history"), dict(id=geo, slug="chemistry")]))
        self.assertEqual(slugs.pack_for(hist), (HISTORY, "slug"))
        self.assertEqual(slugs.pack_for(geo), (GENERIC, "slug"))

    def test_history_rules_moved_with_backward_compatible_reexports(self) -> None:
        self.assertIs(S.prereq_eligible, H.prereq_eligible)
        self.assertIs(S.time_anchor, H.time_anchor)
        self.assertEqual(S.PREREQ_EXCLUDED_TYPES, frozenset({"location", "organization"}))
        self.assertEqual(H.time_anchor("XVIII ғасыр, 1771 жыл"), 1700)
        # Тарихта жер алғышарт емес; пәнге тәуелсіз пакетте — алғышарт бола алады.
        self.assertFalse(HISTORY.prereq_eligible(INFO[ABYLAI], INFO[RUSSIA]))
        self.assertTrue(GENERIC.prereq_eligible(INFO[ABYLAI], INFO[RUSSIA]))
        self.assertEqual(HISTORY.expand_term("1465-1466"), ["1465", "1466"])

    def test_history_visual_conflict_polarity(self) -> None:
        self.assertEqual(HISTORY.visual_conflict("Сыртқы саясат сызбасы", ["Абылайдың ішкі саясаты"]),
                         "POLARITY:сыртқы/ішкі")
        self.assertIsNone(HISTORY.visual_conflict("Сыртқы саясат", ["Сыртқы және ішкі саясат"]))


class ResolveTargetsTests(unittest.TestCase):
    def test_abylai_russia_swaps_focus_and_records_system_gaps(self) -> None:
        tags = Tags(intent="FACT_LOOKUP", focal_node=RUSSIA, bridge_node=None)
        diag = resolve_targets(tags, lexical=[ABYLAI], info=INFO, text=ABYLAI_TEXT, pack=HISTORY)
        self.assertTrue(diag.relation_query)
        self.assertEqual((diag.focal, diag.pair), (ABYLAI, RUSSIA))
        self.assertEqual([t.role for t in diag.targets], ["primary", "pair"])
        subtypes = {g.subtype: g for g in diag.gaps}
        self.assertEqual(subtypes["FOCUS_INVERSION"].cls, "SYSTEM")
        self.assertEqual(subtypes["FOCUS_INVERSION"].evidence, "tagger:location->rank:person")
        self.assertEqual(subtypes["LEXICAL_MISS"].evidence, f"fuzzy:рсеимен->{RUSSIA}")

    def test_generic_pack_keeps_tagger_order(self) -> None:
        # Пакетсіз пәнде типтер тең: тегердің фокусы өзгермейді (басымдық — пәннің шешімі, ядроның емес).
        tags = Tags(focal_node=RUSSIA)
        diag = resolve_targets(tags, lexical=[ABYLAI], info=INFO, text=ABYLAI_TEXT, pack=GENERIC)
        self.assertEqual((diag.focal, diag.pair), (RUSSIA, ABYLAI))
        self.assertNotIn("FOCUS_INVERSION", [g.subtype for g in diag.gaps])

    def test_two_battle_comparison_keeps_both_targets(self) -> None:
        tags = Tags(intent="TOPIC_EXPLORE", focal_node=BULANTY)
        diag = resolve_targets(tags, lexical=[BULANTY, ANYRAKAI], info=INFO,
                               text="Бұланты мен Аңырақай шайқастарын салыстыршы", pack=HISTORY)
        self.assertEqual((diag.focal, diag.pair), (BULANTY, ANYRAKAI))
        self.assertEqual(diag.gaps, ())

    def test_non_relation_question_keeps_tagger_focus(self) -> None:
        tags = Tags(focal_node=RUSSIA)
        diag = resolve_targets(tags, lexical=[RUSSIA], info=INFO, text="Ресей туралы айтшы", pack=HISTORY)
        self.assertFalse(diag.relation_query)
        self.assertEqual((diag.focal, diag.pair), (RUSSIA, None))

    def test_sentence_initial_men_is_not_a_connector(self) -> None:
        self.assertFalse(HISTORY.is_relation_query("Мен білмеймін, түсіндірші"))
        self.assertTrue(HISTORY.is_relation_query("Буланты мен Аныракай"))

    def test_fuzzy_is_bounded(self) -> None:
        self.assertEqual(fuzzy_mentions(ABYLAI_TEXT, "Ресей"), "рсеймен")
        self.assertIsNone(fuzzy_mentions("Россия туралы", "Ресей"))      # 1 әріптен көп айырма
        self.assertIsNone(fuzzy_mentions("хн туралы", "Хан"))             # ≥ 5 әріпті сөз ғана
        self.assertEqual(target_names("Абылай хан"), ("Абылай хан", "абылай"))


class MultiTargetChunkTests(unittest.TestCase):
    ROWS = [
        ("a", "Абылай хан Қытаймен келіссөз жүргізді.", 0, 0),
        ("b", "Абылай хан Орта жүздің ханы болды.", 0, 0),
        ("c", "Ресей империясы шекарада бекіністер салды.", 0, 0),
    ]
    NAMES = [target_names("Абылай хан"), target_names("Ресей")]

    def ids(self, rows, **kw) -> list[str]:
        return [cid for cid, _ in compose_chunk_rows(rows, [], [], limit=2, max_chars=None, **kw)]

    def test_legacy_ranking_is_unchanged_without_targets(self) -> None:
        self.assertEqual(self.ids(self.ROWS), ["a", "b"])

    def test_each_target_gets_at_least_one_chunk(self) -> None:
        self.assertEqual(self.ids(self.ROWS, target_names=self.NAMES), ["a", "c"])

    def test_co_mention_chunk_gets_bonus(self) -> None:
        rows = [*self.ROWS, ("d", "Абылай Ресеймен де, Қытаймен де байланыс ұстады.", 0, 0)]
        self.assertEqual(self.ids(rows, target_names=self.NAMES)[0], "d")
        self.assertEqual(self.ids(rows)[0], "a")


class PairRolePromptTests(unittest.TestCase):
    def test_pair_label_is_dynamic_not_in_cached_system(self) -> None:
        self.assertEqual(ROLE_LABELS["pair"], "Осы жауапта байланыстырылатын тақырып")
        self.assertNotIn(ROLE_LABELS["pair"], SYSTEM)
        block = _node_block([NodeLine("n2", "Ресей", "n2:U", "pair", "Көрші мемлекет")])
        self.assertEqual(block, "Осы жауапта байланыстырылатын тақырып: Ресей — Көрші мемлекет")


class AbylaiDB(FakeDB):
    def __init__(self) -> None:
        super().__init__()
        self.nodes = {
            ABYLAI: dict(node_id=ABYLAI, canonical_name="Абылай хан", entity_type="person",
                         description="XVIII ғасырдағы қазақ ханы", lightrag_entity_ids=["Абылай хан"], grade=7,
                         paragraph_no="7", topic_id="kazakh7.md#§7", order_key=70),
            RUSSIA: dict(node_id=RUSSIA, canonical_name="Ресей", entity_type="location", description="Көрші мемлекет",
                         lightrag_entity_ids=["Ресей"], grade=5, paragraph_no="3", topic_id="kazakh5.md#§3",
                         order_key=10),
        }
        self.prereqs = []
        self.aliases = [("абылай хан", ABYLAI), ("ресей", RUSSIA)]
        self.vector_entities = [dict(entity="Ресей", distance=0.1), dict(entity="Абылай хан", distance=0.2)]


class ServiceModeTests(unittest.IsolatedAsyncioTestCase):
    """Толық қадам: лексика [Абылай хан] = n1, вектор бойынша Ресей = n2; тегер (2026-12-09-дағыдай) focal=n2."""

    async def turn(self, mode: str | None) -> tuple[dict, str]:
        db = AbylaiDB()
        conv = str(uuid.uuid4())
        db.conversations[conv] = dict(student_id=STUDENT, subject_id=SUBJECT, state="{}")
        gw = FakeGateway(tag_schema(intent="FACT_LOOKUP", focal_node="n2", bridge_node="n1",
                                    hl_keywords=["Абылай хан"], ll_keywords=["Ресей"]))
        svc = S.TutorService(db, gateway=gw, clock=lambda: NOW)  # type: ignore[arg-type]
        env = {} if mode is None else {S.GAP_TARGETS_ENV: mode}
        with mock.patch.dict(os.environ, env, clear=False):
            if mode is None:
                os.environ.pop(S.GAP_TARGETS_ENV, None)
            req = SendMessageRequest(client_request_id=uuid.uuid4(), text=ABYLAI_TEXT)
            events = await collect(await svc.send(STUDENT, conv, req))
            await svc.close()
        self.assertEqual(events[-1][0], "done")
        reply = [m for m in db.messages if m["role"] == "tutor"][-1]
        return json.loads(reply["meta"]), "\n".join(m.content for m in gw.reply_messages)

    async def test_on_swaps_focus_and_adds_pair_role(self) -> None:
        meta, prompt = await self.turn("on")
        self.assertEqual(meta["focal"], ABYLAI)
        gap = meta["gap"]                              # Phase C: бір конверт (бұрынғы meta["gap_targets"])
        self.assertEqual(gap["decision"]["targets"], [ABYLAI, RUSSIA])
        self.assertEqual(gap["modes"]["targets"], "on")
        self.assertNotIn("targets", gap["shadow"])     # қолданылды
        self.assertEqual(gap["pack"], "history@1")
        system = {e["gap_subtype"]: e for e in gap["events"] if e["gap_class"] == "SYSTEM"}
        self.assertEqual(set(system), {"FOCUS_INVERSION", "LEXICAL_MISS"})
        self.assertEqual(system["FOCUS_INVERSION"]["action"], "SWAP_TARGETS")
        self.assertEqual(system["LEXICAL_MISS"]["evidence"], f"fuzzy:*->{RUSSIA}")   # оқушы сөзі trace-ке кірмейді
        self.assertIn("Негізгі тақырып: Абылай хан", prompt)
        self.assertIn("Осы жауапта байланыстырылатын тақырып: Ресей", prompt)

    async def test_shadow_default_logs_but_does_not_interfere(self) -> None:
        meta, prompt = await self.turn(None)          # жалау қойылмаған → shadow
        self.assertEqual(meta["focal"], RUSSIA)       # бұрынғы мінез-құлық
        self.assertEqual(meta["gap"]["modes"]["targets"], "shadow")
        self.assertEqual(meta["gap"]["shadow"]["targets"], [ABYLAI, RUSSIA])   # есептелді, қолданылмады
        self.assertNotIn(ROLE_LABELS["pair"], prompt)
        self.assertIn("Негізгі тақырып: Ресей", prompt)

    async def test_off_computes_nothing(self) -> None:
        meta, prompt = await self.turn("off")
        self.assertEqual(meta["focal"], RUSSIA)
        self.assertEqual(meta["gap"]["modes"]["targets"], "off")
        self.assertEqual([e for e in meta["gap"]["events"] if e["gap_class"] == "SYSTEM"], [])
        self.assertEqual(meta["gap"]["decision"]["targets"], [])


if __name__ == "__main__":
    unittest.main()
