"""D105: Tutor-дың мәтіндік сурет үміткерлері (0 vision token) және $0 импорт/байлау.

Тексерілетіні: md_anchor мен entity_overlap байлауы, жоқ .webp өткізілуі, kz_history / world_history оқшаулауы,
≤ 2 үміткер және ≤ 1 сурет, диалог ішіндегі қайталанбау (shown_visuals), ойдан шыққан [[VISUAL:…]] өшірілуі,
LLM-ге image_url / base64 мүлде бармауы. База мен gateway жалған, OpenAI шақырылмайды.
"""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any
from unittest import mock

from app import visual_assets as VA
from app.tutor import visuals as V
from app.tutor.service import TutorService, _message
from tests.test_tutor_service import NOW, STUDENT, SUBJECT, FakeDB, FakeGateway, collect, tags
from app.tutor.dto import SendMessageRequest

ROOT = Path(__file__).resolve().parents[2]
WORLD = str(uuid.uuid4())


def load_ingest_script():
    spec = importlib.util.spec_from_file_location("ingest_visual_assets", ROOT / "scripts" / "ingest_visual_assets.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def asset(**kw: Any) -> VA.Asset:
    base = dict(id="a1", subject="kz_history", book="kazakh6.md", page=10, chapter=None, paragraph="12",
                asset_type="map", pedagogical_value="essential", title="Қазақ хандығы", md_anchor=None,
                entities=[], webp_rel_path="kz_history/kazakh6/a1.webp", width=800, height=600)
    base.update(kw)
    return VA.Asset(**base)


# ------------------------------------------------------------------ $0 байлау

class LinkerTests(unittest.TestCase):
    def test_paragraph_normalization(self) -> None:
        self.assertEqual(VA.paragraph_no("§53. Қазақстанның ежелгі тарихы"), "53")
        self.assertEqual(VA.paragraph_no("§12-13."), "12–13")
        self.assertIsNone(VA.paragraph_no(""))
        self.assertTrue(VA.para_match("12", "12–13"))
        self.assertFalse(VA.para_match("14", "12–13"))

    def test_anchor_exact_prefers_same_paragraph(self) -> None:
        text = "Геродоттың бізге жеткен «Тарих» атты еңбегінде сақтар туралы айтылады."
        chunks = [
            VA.make_chunk("c_other", "kazakh6.md", "3", 0, "Кіріспе. " + text),
            VA.make_chunk("c_para", "kazakh6.md", "12", 1, "§12 мәтіні. Геродоттың бізге жет-\nкен «Тарих» атты еңбегі."),
        ]
        a = asset(md_anchor="Геродоттың бізге жеткен «Тарих» атты")
        self.assertEqual(VA.link(a, chunks), ("c_para", "anchor_exact"))
        # § сәйкес келмесе — сол кітаптың кез келген чанкы.
        self.assertEqual(VA.link(asset(md_anchor=a.md_anchor, paragraph="40"), chunks), ("c_other", "anchor_exact"))

    def test_entity_overlap_when_anchor_absent(self) -> None:
        chunks = [
            VA.make_chunk("c1", "kazakh6.md", "12", 0, "Жалпы шолу: көшпелі мал шаруашылығы."),
            VA.make_chunk("c2", "kazakh6.md", "12", 1, "Абылай хан жоңғар шапқыншылығына қарсы күресті басқарды."),
        ]
        a = asset(title="Абылай хан", md_anchor="Мүлде басқа сөйлем мұнда жоқ", entities=["абылай хан", "жоңғар"])
        self.assertEqual(VA.link(a, chunks), ("c2", "entity_overlap"))
        weak = asset(title="Ою-өрнек", md_anchor="Жоқ мәтін тұр", entities=["кілем"])
        self.assertEqual(VA.link(weak, chunks), (None, None))

    def test_book_resolution_tolerates_one_letter_corpus_typo(self) -> None:
        kz = ["kazakn5.md", "kazakh6.md", "kazakh7.md"]
        self.assertEqual(VA.resolve_book("kazakh5", kz), "kazakn5.md")   # corpus typo, same grade number
        self.assertEqual(VA.resolve_book("kazakh6", kz), "kazakh6.md")
        self.assertIsNone(VA.resolve_book("kazakh8", kz))                 # grade must match exactly
        world = ["Dynia10-1.md", "Dynia10-2.md"]
        self.assertEqual(VA.resolve_book("Dynia10-1", world), "Dynia10-1.md")
        self.assertIsNone(VA.resolve_book("Dynia10-3", world))
        self.assertIsNone(VA.resolve_book("kazakh5", ["kazakn5.md", "kazakx5.md"]))  # ambiguous → none


class ImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "kazakh6").mkdir()
        (self.root / "kazakh6" / "kazakh6_p010_h01.webp").write_bytes(b"RIFF0000WEBP")
        self.script = load_ingest_script()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def record(self, **kw: Any) -> dict[str, Any]:
        base = {"id": "kazakh6_p010_h01", "subject": "kz_history", "book": "kazakh6.pdf", "page": "10",
                "chapter": "ХАНДЫҚ", "paragraph": "§12. Қазақ хандығының құрылуы", "type": "map",
                "pedagogical_value": "essential", "title": "Қазақ хандығы", "md_anchor": "Керей мен Жәнібек",
                "entities": "['Керей', 'Жәнібек', 'Қазақ хандығы']", "width": "800", "height": "600",
                "webp_path": "hybrid_images/kazakh6/kazakh6_p010_h01.webp"}
        base.update(kw)
        return base

    def test_missing_webp_is_skipped(self) -> None:
        records = [self.record(), self.record(id="kazakh6_p011_h01", webp_path="hybrid_images/kazakh6/nope.webp")]
        assets, stats = self.script.build_assets(records, "kz_history", self.root)
        self.assertEqual((stats["total"], stats["disk_verified"], stats["missing_webp"]), (2, 1, 1))
        only = assets[0]
        self.assertEqual(only.webp_rel_path, "kz_history/kazakh6/kazakh6_p010_h01.webp")
        self.assertEqual((only.paragraph, only.page, only.book), ("12", 10, "kazakh6"))
        self.assertEqual(only.entities, ["керей", "жәнібек", "қазақ хандығы"])

    def test_subject_isolation_on_import(self) -> None:
        records = [self.record(), self.record(id="Dynia5_p003_h01", subject="world_history")]
        assets, stats = self.script.build_assets(records, "kz_history", self.root)
        self.assertEqual(([a.id for a in assets], stats["subject_mismatch"]), (["kazakh6_p010_h01"], 1))
        self.assertIn("s.slug = $1", self.script.CHUNKS_SQL)      # чанктар тек сол пәннен оқылады
        self.assertIn("where corpus.visual_assets.subject = excluded.subject", self.script.UPSERT_SQL)
        rows = [{"chunk_id": "k1", "book": "kazakh6.md", "paragraph_no": "12",
                 "content": "Керей мен Жәнібек хандықты құрды."}]
        self.script.link_assets(assets, rows, stats)
        self.assertEqual((assets[0].book, assets[0].chunk_id, assets[0].match_method),
                         ("kazakh6.md", "k1", "anchor_exact"))
        self.assertEqual(stats["linked_anchor"], 1)

    def test_repeated_book_paragraph_is_ignored_and_backfilled_from_chunk(self) -> None:
        # kazakh5: суреттердің > 50%-ы бір «§53» белгісінде — манифест қатесі. § сүзгісі өшеді, байланған
        # суреттің paragraph/chapter мәні сол чанктың chunk_meta жолынан алынады. kazakh6 (белгілері әртүрлі) — өзгеріссіз.
        broken = [asset(id=f"k5_{i}", book="kazakh5", paragraph="53", title="Есік обасы",
                        entities=["есік обасы", "алтын адам"],
                        chapter="ҚАЗАҚСТАН ТАРИХЫ") for i in range(4)]
        broken.append(asset(id="k5_x", book="kazakh5", paragraph="2"))
        healthy = [asset(id=f"k6_{p}", book="kazakh6", paragraph=p, title="Хан", md_anchor="Керей мен Жәнібек")
                   for p in ("12", "13")]
        self.assertEqual(self.script.corrupt_paragraph_books([*broken, *healthy]), {"kazakh5"})
        rows = [
            {"chunk_id": "c53", "book": "kazakn5.md", "paragraph_no": "53", "chapter": "Қорытынды",
             "content": "Есік обасы туралы қысқа еске салу."},
            {"chunk_id": "c7", "book": "kazakn5.md", "paragraph_no": "7", "chapter": "ІІ ТАРАУ. САҚТАР",
             "content": "Есік обасы — сақ көсемінің қорымы; Есік обасынан «Алтын адам» табылды, Есік обасы зерттелді."},
            {"chunk_id": "c13", "book": "kazakh6.md", "paragraph_no": "13", "chapter": "ХАНДЫҚ",
             "content": "Керей мен Жәнібек хандықты құрды."},
            {"chunk_id": "c12", "book": "kazakh6.md", "paragraph_no": "12", "chapter": "ХАНДЫҚ",
             "content": "Керей мен Жәнібек көшіп келді."},
        ]
        # Сол чанктар § сүзгісімен «c53»-ті таңдар еді (ұпайы ≥ 3); сүзгісіз — ең жоғары ұпайлы «c7».
        self.assertEqual(VA.link(broken[0], [VA.make_chunk(r["chunk_id"], r["book"], r["paragraph_no"], i, r["content"])
                                            for i, r in enumerate(rows[:2])])[0], "c53")
        stats = self.script.Counter()
        assets = [*broken, *healthy]
        self.assertEqual(self.script.link_assets(assets, rows, stats), {"kazakh5"})
        self.assertEqual(stats["paragraph_ignored"], 5)
        first = assets[0]
        self.assertEqual((first.chunk_id, first.match_method, first.paragraph, first.chapter, first.book),
                         ("c7", "entity_overlap", "7", "ІІ ТАРАУ. САҚТАР", "kazakn5.md"))
        self.assertEqual([(a.chunk_id, a.paragraph) for a in healthy], [("c12", "12"), ("c13", "13")])

    def test_embed_fallback_is_opt_in_with_estimate(self) -> None:
        args = self.script.parse_args(["--manifest", "m.json", "--assets-root", ".", "--subject", "kz_history"])
        self.assertFalse(args.embed_fallback)
        self.assertEqual(args.max_usd, 0.0)
        tokens, usd = self.script.embed_estimate([asset(title="x" * 250)])
        self.assertGreater(tokens, 0)
        self.assertLess(usd, 0.001)


# ------------------------------------------------------------------ runtime

class FakeVisualRag:
    """corpus.subjects + corpus.visual_assets: VISUAL_CANDIDATES семантикасы Python-да."""

    def __init__(self, assets: list[dict[str, Any]]) -> None:
        self.assets = assets
        self.calls: list[tuple] = []
        self.fail = False

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        if "tutor:visual_subjects" in sql:
            return [{"id": SUBJECT, "slug": "history"}, {"id": WORLD, "slug": "world_history"}]
        assert "tutor:visual_candidates" in sql, sql[:60]
        if self.fail:
            raise RuntimeError("relation corpus.visual_assets does not exist")
        self.calls.append(args)
        key, chunk_ids, terms, shown, limit, _types = args
        pool = [a for a in self.assets if a["subject"] == key and a["id"] not in shown]
        hits = [a for a in pool if a["chunk_id"] in chunk_ids]
        rows = hits or [a for a in pool if set(a["entities"]) & set(terms)]
        rank = {cid: i for i, cid in enumerate(chunk_ids)}
        rows.sort(key=lambda a: (a["pedagogical_value"] != "essential", rank.get(a["chunk_id"], 99), a["id"]))
        return [dict(a, book="Қазақстан тарихы 6") for a in rows[:limit]]


def row(id_: str, subject: str = "kz_history", chunk_id: str | None = "n1", value: str = "essential",
        asset_type: str = "map", entities: tuple[str, ...] = ("қазақ хандығы",)) -> dict[str, Any]:
    folder = "kazakh6" if subject == "kz_history" else "Dynia6"
    return {"id": id_, "subject": subject, "chunk_id": chunk_id, "pedagogical_value": value, "asset_type": asset_type,
            "title": f"Сурет {id_}", "entities": list(entities), "page": 10, "width": 800, "height": 600,
            "webp_rel_path": f"{subject}/{folder}/{id_}.webp"}


ASSETS = [
    row("kz1"), row("kz3", asset_type="artifact"), row("kz2", chunk_id="v1", value="supporting", asset_type="portrait"),
    row("kz4", chunk_id="n9"), row("kz5", chunk_id="n1", value="supporting"),
    row("w1", subject="world_history"),
]


class RuntimeUnitTests(unittest.IsolatedAsyncioTestCase):
    def test_tag_filter_strips_tags_split_across_pieces(self) -> None:
        f = V.VisualTagFilter()
        out = "".join(f.feed(p) for p in ["Карта: [[VIS", "UAL:kz1]] міне ", "[[VISUAL:fake]]", ". [сілтеме]"])
        out += f.finish()
        self.assertEqual(out, "Карта: міне . [сілтеме]")
        self.assertEqual(f.text, out)
        self.assertEqual(f.ids, ["kz1", "fake"])
        tail = V.VisualTagFilter()
        self.assertEqual(tail.feed("Соңы [[VISUAL:kz"), "Соңы ")
        self.assertEqual(tail.finish(), "")          # аяқталмаған белгі клиентке шықпайды

    def test_visuals_enabled_only_when_assets_are_served(self) -> None:
        from app.tutor import api as tutor_api

        with tempfile.TemporaryDirectory() as folder:
            cases = [
                ({"VISUAL_ASSETS_DIR": "", "VISUAL_ASSETS_BASE_URL": ""}, False),          # прод: 404 карточка болмасын
                ({"VISUAL_ASSETS_DIR": folder, "VISUAL_ASSETS_BASE_URL": ""}, True),
                ({"VISUAL_ASSETS_DIR": "", "VISUAL_ASSETS_BASE_URL": "https://cdn.example.test/v"}, True),
                ({"VISUAL_ASSETS_DIR": folder, "VISUAL_ASSETS_BASE_URL": "", "TUTOR_VISUALS": "0"}, False),
            ]
            for env, expected in cases:
                with mock.patch.dict(os.environ, {"TUTOR_VISUALS": "1", **env}):
                    self.assertEqual(tutor_api.visuals_enabled(), expected, env)

    def test_visual_request_detection(self) -> None:
        for text in ("Картасын көрсетші", "Абылайдың суреті бар ма?", "Покажи карту", "Есть картинка?",
                     "Show me a map", "any pictures?"):
            self.assertTrue(V.wants_visual(text), text)
        for text in ("Абылай хан кім?", "Шайқасты суреттеп берші", "Тарих қалай басталды?"):
            self.assertFalse(V.wants_visual(text), text)

    def test_pacing_counter(self) -> None:
        self.assertEqual([V.pace_allows(s) for s in (None, 0, 1, 2, 5)], [True, False, False, True, True])
        self.assertEqual([V.next_since(None, False), V.next_since(None, True), V.next_since(0, False),
                          V.next_since(3, True)], [None, 0, 1, 0])

    def test_informative_check(self) -> None:
        def cand(**kw: Any) -> V.VisualCandidate:
            base = dict(row("c", chunk_id="n1", entities=("басқа",)), book="b", title="Т")
            base.update(kw)
            return V.VisualCandidate.from_row(base)

        self.assertTrue(V.informative(cand(), ["n1"], []))                                   # байланған essential карта
        self.assertFalse(V.informative(cand(pedagogical_value="supporting"), ["n1"], []))
        self.assertTrue(V.informative(cand(asset_type="portrait", pedagogical_value="supporting", chunk_id=None,
                                           entities=["абылай хан"]), [], ["абылай хан"]))    # оқушы атаған
        self.assertFalse(V.informative(cand(asset_type="scene", entities=["абылай хан"]), ["n1"], ["абылай хан"]))
        self.assertFalse(V.informative(cand(chunk_id="n9"), ["n1"], []))                     # промптағы чанк емес

    def test_tag_on_its_own_line_leaves_no_blank_line(self) -> None:
        f = V.VisualTagFilter()
        out = f.feed("Мәтін.\n") + f.feed("[[VISUAL:a]]") + f.feed("\nСоңы") + f.finish()
        self.assertEqual(out, "Мәтін.\nСоңы")
        g = V.VisualTagFilter()
        self.assertEqual(g.feed("Кіріспе:\n\n[[VISUAL:a]]\n\nБұл") + g.finish(), "Кіріспе:\n\nБұл")

    def test_prompt_line_context_names_the_period_without_paragraph_numbers(self) -> None:
        cand = V.VisualCandidate.from_row(dict(
            row("kazakh7_p017_h01", asset_type="portrait", entities=("әбілқайыр хан",)), book="b",
            title="Әбілқайыр хан", context="§7–8. XVIII ҒАСЫРДЫҢ БАСЫНДАҒЫ ҚАЗАҚ-ОРЫС ҚАРЫМ-ҚАТЫНАСЫ"))
        line = cand.prompt_line()
        self.assertIn('context="XVIII ғасырдың басындағы қазақ-орыс', line)
        self.assertNotIn("§", line)
        self.assertLess(len(line) / 2.5, 70)

    def test_reply_prompt_has_no_grade_or_paragraph_references(self) -> None:
        from app.tutor.prompts import SYSTEM, NodeLine, build_reply_messages

        self.assertIn("never mention the grade, the paragraph (§)", SYSTEM)
        self.assertIn("add the [[VISUAL:<id>]] marker ONCE at the very end of the reply", SYSTEM)
        messages = build_reply_messages(
            scenario="2", style="CLEAR_EXPLAINER", episodic=[], student_text="Әбілқайыр кім?",
            nodes=[NodeLine("n1", "Әбілқайыр хан", "U", "focal", "Кіші жүз ханы", grade=7, paragraph_no="7–8")],
            chunks=["[Оқулық: Қазақстан тарихы, 7-сынып | Тақырып: §7–8. XVIII ғасырдың басы | Тармақ: 1. Ант] "
                    "Әбілқайыр хан 1731 жылы..."],
        )
        context = messages[1].content
        self.assertNotIn("сынып", context)
        self.assertNotIn("§", context)
        self.assertIn("[Тақырып: XVIII ғасырдың басы | Тармақ: 1. Ант] Әбілқайыр хан 1731", context)

    def test_pick_only_whitelisted_and_at_most_one(self) -> None:
        cands = [V.VisualCandidate.from_row(dict(r, book="b")) for r in ASSETS[:2]]
        self.assertIsNone(V.pick(["fake", "w1"], cands))
        self.assertEqual(V.pick(["fake", "kz3", "kz1"], cands).id, "kz3")

    def test_prompt_line_is_compact_text(self) -> None:
        cand = V.VisualCandidate.from_row(dict(row("kz1", entities=("а1", "б2", "в3", "г4", "д5")), book="b",
                                               title='Карта "]] [[VISUAL:x]]\n ұзын ' + "ата" * 40))
        line = cand.prompt_line()
        self.assertTrue(line.startswith("[VISUAL_CANDIDATE id=kz1 type=map title=\""))
        self.assertNotIn("\n", line)
        self.assertNotIn("д5", line)                 # ≤ 4 entity
        self.assertNotIn("[[", line[1:])              # тақырыптан белгі не жақша кірмейді
        self.assertLess(len(line) / 2.5, 70)          # ~≤ 70 токен

    async def test_finder_caps_and_isolates_subjects(self) -> None:
        rag = FakeVisualRag(ASSETS)
        finder = V.VisualFinder(rag, limit=5)        # шек 2-ден аспайды
        kz = await finder.find(SUBJECT, ["n1", "v1"], [], [])
        self.assertEqual([c.id for c in kz], ["kz1", "kz3"])
        self.assertEqual(rag.calls[-1][0], "kz_history")
        self.assertEqual(rag.calls[-1][4], 2)
        world = await finder.find(WORLD, ["n1"], [], [])
        self.assertEqual([c.id for c in world], ["w1"])
        self.assertEqual(await finder.find(str(uuid.uuid4()), ["n1"], [], []), [])
        self.assertEqual(len(rag.calls), 2)          # белгісіз пәнге сұрау жіберілмейді
        fallback = await finder.find(SUBJECT, ["zz"], ["қазақ хандығы"], ["kz1", "kz3", "kz4"])
        self.assertEqual([c.id for c in fallback], ["kz2", "kz5"])

    def test_history_message_carries_visuals(self) -> None:
        meta = [{"id": "kz1", "rel": "kz_history/kazakh6/kz1.webp", "title": "Карта", "asset_type": "map",
                 "book": "Қазақстан тарихы 6", "page": 10}]
        with mock.patch.dict(os.environ, {"VISUAL_ASSETS_BASE_URL": "https://cdn.example.test/v/"}):
            msg = _message({"message_id": "m", "role": "tutor", "text": "x", "created_at": NOW,
                            "visuals": json.dumps(meta)})
        self.assertEqual(msg.visuals[0].url, "https://cdn.example.test/v/kz_history/kazakh6/kz1.webp")
        self.assertEqual(_message({"message_id": "m", "role": "tutor", "text": "x", "created_at": NOW}).visuals, [])


class ServiceVisualTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.db = FakeDB()
        self.conv = str(uuid.uuid4())
        self.db.conversations[self.conv] = dict(student_id=STUDENT, subject_id=SUBJECT, state="{}")
        self.rag = FakeVisualRag(ASSETS)
        env = mock.patch.dict(os.environ, {"VISUAL_ASSETS_BASE_URL": ""})
        env.start()
        self.addCleanup(env.stop)

    async def send(self, pieces: list[str], text: str = "Қазақ хандығы туралы айтшы"
                   ) -> tuple[list[tuple[str, dict]], FakeGateway]:
        gw = FakeGateway(tags(), pieces)
        svc = TutorService(self.db, gateway=gw, clock=lambda: NOW, visuals=V.VisualFinder(self.rag))  # type: ignore
        req = SendMessageRequest(client_request_id=uuid.uuid4(), text=text)
        events = await collect(await svc.send(STUDENT, self.conv, req))
        await svc.close()
        return events, gw

    def last_reply(self) -> dict[str, Any]:
        return [m for m in self.db.messages if m["role"] == "tutor"][-1]

    def state(self) -> dict[str, Any]:
        return json.loads(self.db.conversations[self.conv]["state"])

    def set_state(self, **kw: Any) -> None:
        self.db.conversations[self.conv]["state"] = json.dumps({**self.state(), **kw})

    @staticmethod
    def prompt(gw: FakeGateway) -> str:
        return "\n".join(m.content for m in gw.reply_messages)

    async def test_pacing_skips_the_two_replies_after_a_visual(self) -> None:
        # 70/30 (мәнерлердегідей): сурет шыққан соң 2 жауапта үміткер мүлде берілмейді, сұрау да жіберілмейді.
        await self.send(["Карта [[VISUAL:kz1]]."])
        self.assertEqual(self.state()["since_visual"], 0)
        calls = len(self.rag.calls)
        for expected in (1, 2):
            events, gw = await self.send(["Жалғасы [[VISUAL:kz3]]."])
            self.assertEqual(len(self.rag.calls), calls)
            self.assertNotIn("[VISUAL_CANDIDATE id=", self.prompt(gw))
            self.assertEqual(events[-1][1]["visuals"], [])
            self.assertTrue(json.loads(self.last_reply()["meta"])["visual_paced"])
            self.assertEqual(self.state()["since_visual"], expected)
        events, _ = await self.send(["Тағы [[VISUAL:kz3]]."])
        self.assertEqual(len(self.rag.calls), calls + 1)
        self.assertEqual([v["id"] for v in events[-1][1]["visuals"]], ["kz3"])
        self.assertEqual(self.state()["since_visual"], 0)

    async def test_request_bypasses_pacing_but_only_with_informative_visuals(self) -> None:
        # Оқушы суретті өзі сұрады: ырғақ шетке қойылады, бірақ алдымен сурет нақты дерек бере ме тексеріледі.
        self.rag.assets = [*ASSETS, row("sc1", asset_type="scene")]           # сахна — безендіру, өтпейді
        await self.send(["Карта [[VISUAL:kz1]]."])
        events, gw = await self.send(["Міне [[VISUAL:kz3]]."], text="Қазақ хандығының картасын көрсетші")
        self.assertEqual(self.rag.calls[-1][4], V.REQUEST_POOL)
        prompt = self.prompt(gw)
        self.assertIn(V.REQUEST_NOTE, prompt)
        self.assertNotIn("id=sc1 ", prompt)
        self.assertLessEqual(prompt.count("[VISUAL_CANDIDATE id="), 2)
        self.assertEqual([v["id"] for v in events[-1][1]["visuals"]], ["kz3"])
        self.assertTrue(json.loads(self.last_reply()["meta"])["visual_request"])
        self.assertEqual(self.state()["since_visual"], 0)

    async def test_request_without_informative_visual_says_so(self) -> None:
        self.rag.assets = [row("s1", asset_type="scene"), row("p1", asset_type="photo"),
                           row("m1", value="supporting", entities=("басқа",))]  # байланған, бірақ supporting әрі аталмаған
        events, gw = await self.send(["Сурет [[VISUAL:m1]] жоқ."], text="Суреті бар ма?")
        prompt = self.prompt(gw)
        self.assertIn(V.NO_VISUAL_NOTE, prompt)
        self.assertNotIn("[VISUAL_CANDIDATE id=", prompt)
        self.assertEqual(events[-1][1]["visuals"], [])                        # m1 тізімде жоқ — өшеді

    async def test_one_valid_visual_then_session_dedup(self) -> None:
        events, gw = await self.send(["Міне карта ", "[[VISUAL:kz1]]", " және [[VISUAL:kz3]]", " соңы."])
        tokens = "".join(p["text"] for e, p in events if e == "token")
        self.assertNotIn("[[", tokens)
        done = events[-1][1]
        self.assertEqual([v["id"] for v in done["visuals"]], ["kz1"])          # ≤ 1 сурет
        self.assertEqual(done["visuals"][0]["url"], "/static/visuals/kz_history/kazakh6/kz1.webp")
        self.assertEqual(done["visuals"][0]["book"], "Қазақстан тарихы 6")
        self.assertNotIn("[[", self.last_reply()["text"])
        prompt = "\n".join(m.content for m in gw.reply_messages)
        self.assertEqual(prompt.count("[VISUAL_CANDIDATE id="), 2)              # ≤ 2 үміткер
        self.assertIn('[VISUAL_CANDIDATE id=kz1 type=map title="Сурет kz1" entities="қазақ хандығы"]', prompt)
        self.assertNotIn("w1", prompt)                                        # басқа пән кірмейді
        self.assertEqual(self.rag.calls[-1][0], "kz_history")
        # Промптағы чанктар бірінші, граф қашықтығы ретімен: v1 фокусты («Қазақ хандығы») атайды → алда (D105).
        self.assertEqual(self.rag.calls[-1][1][:2], ["v1", "n1"])
        state = json.loads(self.db.conversations[self.conv]["state"])
        self.assertEqual(state["shown_visuals"], ["kz1"])
        meta = json.loads(self.last_reply()["meta"])
        self.assertEqual((meta["visual_candidates"], meta["visuals"][0]["id"]), (["kz1", "kz3"], "kz1"))

        self.set_state(since_visual=2)                                        # ырғақ: 2 жауап өтті
        events, gw = await self.send(["Тағы бір сурет [[VISUAL:kz1]] бар."])
        self.assertEqual(self.rag.calls[-1][3], ["kz1"])                      # көрсетілгені шығарылады
        prompt = "\n".join(m.content for m in gw.reply_messages)
        self.assertNotIn("id=kz1 ", prompt)
        self.assertEqual(events[-1][1]["visuals"], [])                        # ескі id енді жарамсыз
        self.assertEqual(json.loads(self.db.conversations[self.conv]["state"])["shown_visuals"], ["kz1"])

    async def test_hallucinated_tag_is_stripped(self) -> None:
        events, _ = await self.send(["Жауап ", "[[VISUAL:fake_99]]", " осы."])
        self.assertEqual("".join(p["text"] for e, p in events if e == "token"), "Жауап осы.")
        self.assertEqual(events[-1][1]["visuals"], [])
        self.assertEqual(self.last_reply()["text"], "Жауап осы.")
        self.assertNotIn("shown_visuals", json.loads(self.db.conversations[self.conv]["state"]))

    async def test_no_image_payload_reaches_the_llm(self) -> None:
        _, gw = await self.send(["Иә [[VISUAL:kz1]]."])
        for message in [*gw.reply_messages, *gw.tag_messages]:
            self.assertIsInstance(message.content, str)
            self.assertFalse({k for k in vars(message) if k not in {"role", "content"}} if hasattr(message, "__dict__")
                             else set())
        dumped = json.dumps([m.content for m in [*gw.reply_messages, *gw.tag_messages]], ensure_ascii=False)
        for needle in ("image_url", "base64", "data:image", ".webp"):
            self.assertNotIn(needle, dumped)

    async def test_no_candidates_means_no_block_and_lookup_errors_are_silent(self) -> None:
        self.rag.assets = []
        events, gw = await self.send(["Жай жауап."])
        self.assertNotIn("[VISUAL_CANDIDATE id=", "\n".join(m.content for m in gw.reply_messages))
        self.assertEqual(events[-1][1]["visuals"], [])
        self.rag.fail = True
        events, _ = await self.send(["Тағы жауап."])
        self.assertEqual(events[-1][0], "done")


if __name__ == "__main__":
    unittest.main()
