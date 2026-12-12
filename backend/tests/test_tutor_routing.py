"""Бір диалог, бірнеше пән: хабарламаның пәнін анықтау (routing.py), пәнмен шектелген атаулар және сервис қадамы.

LLM де, база да жоқ: корпус — бірнеше қысқа «чанк», сервис — FakeDB/FakeGateway.
"""

from __future__ import annotations

import asyncio
import json
import unittest
import uuid
from datetime import timedelta
from typing import Any

from app.tutor import build_nodes
from app.tutor.aliases import AliasIndex
from app.tutor.domain import SubjectSlugs
from app.tutor.dto import SendMessageRequest
from app.tutor.routing import RouterCache, SubjectRouter, named_subject
from app.tutor.service import TutorService
from tests.test_tutor_service import NOW, STUDENT, SUBJECT, FakeDB, FakeGateway, collect, tags

KZ, WH = SUBJECT, str(uuid.uuid4())
CHUNKS = {
    KZ: ["[Оқулық: Қазақстан тарихы] Абылай хан жоңғарларға қарсы соғыс ашты. Қазақ хандығы нығайды."] * 12
        + ["Шоқай Түркістан автономиясын басқарды. Қазақ зиялылары."] * 12,
    WH: ["[Оқулық: Дүниежүзі тарихы] Наполеон Францияда билікке келді. Император соғыс ашты."] * 12
        + ["Рим империясы құлады. Ежелгі Рим мемлекеті."] * 12,
}
ALIASES = [("қазақ хандығы", 1, "kazakh6.md"), ("абылай хан", 3, "kazakh6.md"), ("соғыс", 2, "kazakh6.md"),
           ("наполеон", 11, "Dynia8.md"), ("соғыс", 12, "Dynia8.md"), ("рим империясы", 13, "Dynia5.md")]


class RouterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.router = SubjectRouter(CHUNKS)
        self.index = AliasIndex(ALIASES)
        books = {KZ: {"kazakh6.md"}, WH: {"Dynia5.md", "Dynia8.md"}}
        self.names = lambda text: lambda s: bool(self.index.match(text, limit=1, books=books[s]))

    def route(self, text: str, current: str | None) -> str | None:
        return self.router.route(text, current, self.names(text)).subject_id

    def test_named_topic_switches_both_ways(self) -> None:
        self.assertEqual(self.route("Наполеон кім болды?", KZ), WH)
        self.assertEqual(self.route("Абылай хан туралы айтшы", WH), KZ)
        self.assertEqual(self.route("Абылай хан туралы айтшы", KZ), KZ)

    def test_neutral_messages_keep_current_subject(self) -> None:
        for text in ("ол қай жылы болды?", "түсінбедім, қайта түсіндірші", "маған тест сұрағын қойшы",
                     "тағы бір қызық факт айтшы", "соғыс қашан болды?", ""):
            for current in (KZ, WH):
                self.assertEqual(self.route(text, current), current, (text, current))

    def test_anaphora_needs_stronger_evidence(self) -> None:
        # «империясы» WH-ке тән, бірақ «бұл» алдыңғы тақырыпқа сілтейді: бір сөздің айырмасы жеткіліксіз болса, қалады.
        router = SubjectRouter({KZ: ["империя хандық"] + ["хандық"] * 5, WH: ["империя"] * 6})
        always = lambda _: True  # noqa: E731
        self.assertEqual(router.route("империя қашан құлады", KZ, always).subject_id, WH)
        self.assertEqual(router.route("бұл империя қашан құлады", KZ, always).subject_id, KZ)

    def test_distinctive_word_without_a_node_name(self) -> None:
        self.assertEqual(self.route("Шоқай кім болған", WH), KZ)
        # Сирек сөз (DISTINCTIVE_CHUNKS-тан аз чанк) пәнді ауыстырмайды.
        rare = SubjectRouter({KZ: ["Шоқай"] * 3 + ["хан"] * 20, WH: ["Рим"] * 23})
        self.assertEqual(rare.route("Шоқай кім болған", WH).subject_id, WH)

    def test_textbook_header_is_not_evidence(self) -> None:
        self.assertNotIn("окулык", " ".join(self.router._logp))

    def test_single_subject_never_routes(self) -> None:
        self.assertEqual(SubjectRouter({KZ: CHUNKS[KZ]}).route("Наполеон", KZ).subject_id, KZ)

    def test_named_subject(self) -> None:
        self.assertEqual(named_subject("Дүниежүзі тарихынан сұрағым бар"), "world_history")
        self.assertEqual(named_subject("Қазақстан тарихына көшейік"), "history")
        self.assertIsNone(named_subject("Қазақстан тарихы мен дүниежүзі тарихы"))
        self.assertIsNone(named_subject("Қазақстандағы соғыс"))


class AliasScopeTests(unittest.TestCase):
    def test_match_limited_to_books(self) -> None:
        index = AliasIndex(ALIASES)
        self.assertEqual([m.node_id for m in index.match("соғыс", books={"Dynia8.md"})], [12])
        self.assertEqual({m.node_id for m in index.match("соғыс")}, {2, 12})
        self.assertEqual(index.books, frozenset({"kazakh6.md", "Dynia8.md", "Dynia5.md"}))

    def test_function_words_and_letters(self) -> None:
        index = AliasIndex([("мен", 1), ("үш", 2), ("катар", 3), ("аңырақай", 4), ("алтын орда", 5)])
        self.assertEqual(index.match("Абылай мен Ресей үш рет"), [])
        self.assertEqual(index.match("қатар тұрған екі ел"), [])            # «қатар» — Катар емес
        self.assertEqual([m.node_id for m in index.match("Аныракай туралы")], [4])
        self.assertEqual([m.node_id for m in index.match("алтын орданы кім құрды")], [5])


class RouterCacheTests(unittest.IsolatedAsyncioTestCase):
    class Rag:
        def __init__(self, fail: bool = False) -> None:
            self.calls, self.fail = 0, fail

        async def fetch(self, sql: str, subject_id: str) -> list[dict[str, Any]]:
            self.calls += 1
            if self.fail:
                raise OSError("down")
            return [dict(content=c) for c in CHUNKS[subject_id]]

    async def test_loads_in_background_once(self) -> None:
        rag = self.Rag()
        cache = RouterCache(rag)
        self.assertIsNone(cache.get([KZ, WH]))        # күтпейді
        await cache.warm([WH, KZ])
        self.assertEqual(set(cache.get([KZ, WH]).subjects), {KZ, WH})
        self.assertEqual(rag.calls, 2)
        self.assertIsNone(cache.get([KZ]))            # бір пән — бағыттау жоқ
        await cache.close()

    async def test_failure_backs_off(self) -> None:
        now = [0.0]
        rag = self.Rag(fail=True)
        cache = RouterCache(rag, clock=lambda: now[0])
        await cache.warm([KZ, WH])
        self.assertIsNone(cache.get([KZ, WH]))
        self.assertEqual(rag.calls, 1)
        rag.fail, now[0] = False, 61.0
        await cache.warm([KZ, WH])
        self.assertIsNotNone(cache.get([KZ, WH]))
        await cache.close()


class TwoSubjectDB(FakeDB):
    def __init__(self) -> None:
        super().__init__()
        self.nodes[11] = dict(node_id=11, canonical_name="Наполеон", entity_type="person", description="Император",
                              lightrag_entity_ids=["Наполеон"], grade=8, paragraph_no="1", topic_id="Dynia8.md#§1",
                              order_key=10)
        self.book_of = {1: "kazakh6.md", 2: "kazakh6.md", 3: "kazakh6.md", 11: "Dynia8.md"}
        self.vector_subjects: list[str] = []

    async def fetch(self, sql: str, *args: Any):
        if sql.startswith("/* tutor:alias_page */"):
            self._name(sql)
            rows = sorted((n, a) for a, n in [*self.aliases, ("наполеон", 11)])
            return [dict(node_id=n, alias=a, book=self.book_of[n]) for n, a in rows if (n, a) > (args[0], args[1])]
        if sql.startswith("/* tutor:domain_subjects */"):
            return [dict(id=KZ, slug="history", books=["kazakh6.md"]), dict(id=WH, slug="world_history", books=["Dynia8.md"])]
        if sql.startswith("/* tutor:routing_chunks */"):
            return [dict(content=c) for c in CHUNKS[args[0]]]
        return await super().fetch(sql, *args)

    def _vector_hits(self, args: tuple):
        self.vector_subjects.append(args[3])
        return super()._vector_hits((*args[:3], SUBJECT))

    def _candidates(self, args: tuple):
        out = super()._candidates(args[:6])
        if len(args) == 7:
            ok = {n for n, b in self.book_of.items() if b in args[6]}
            out = dict(ranked=[r for r in out["ranked"] if r["node_id"] in ok],
                       nodes=[n for n in out["nodes"] if n["node_id"] in ok],
                       prev_prereqs=[i for i in out["prev_prereqs"] if i in ok])
        return out


class ServiceRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = TwoSubjectDB()
        self.conv = str(uuid.uuid4())
        self.db.conversations[self.conv] = dict(student_id=STUDENT, subject_id=KZ, state="{}")
        self.clock = NOW
        self.svc = TutorService(self.db, gateway=FakeGateway(tags()), clock=lambda: self.clock)  # type: ignore[arg-type]
        await self.svc.warm()
        self.db.queries.clear()

    async def asyncTearDown(self) -> None:
        await self.svc.close()

    async def send(self, text: str) -> dict[str, Any]:
        events = await collect(await self.svc.send(STUDENT, self.conv, SendMessageRequest(
            client_request_id=uuid.uuid4(), text=text)))
        self.assertEqual(events[-1][0], "done")
        self.clock += timedelta(minutes=2)
        return json.loads([m for m in self.db.messages if m["role"] == "tutor"][-1]["meta"])

    def state(self) -> dict[str, Any]:
        return json.loads(self.db.conversations[self.conv]["state"])

    async def test_question_moves_to_its_subject_and_stays(self) -> None:
        meta = await self.send("Наполеон кім болды?")
        self.assertEqual((meta["subject_route"]["from"], meta["subject_route"]["to"]), ("history", "world_history"))
        self.assertEqual(meta["lexical"], [11])
        self.assertEqual(meta["candidates"], ["Наполеон"])            # Қазақстан тарихының түйіндері араласпайды
        self.assertEqual(set(self.db.vector_subjects), {WH})
        self.assertEqual((self.state()["subject"], self.state()["focus"]), (WH, 11))
        again = await self.send("ол қай жылы билікке келді?")
        self.assertEqual(again["subject_route"]["to"], "world_history")
        self.assertEqual(self.db.conversations[self.conv]["subject_id"], KZ)   # диалог біреу, кілті өзгермейді

    async def test_returns_to_kazakhstan(self) -> None:
        await self.send("Наполеон кім болды?")
        meta = await self.send("Қазақ хандығы қашан құрылды, Абылай хан ше?")
        self.assertEqual(meta["subject_route"]["to"], "history")
        self.assertEqual(self.state()["subject"], KZ)
        self.assertNotIn("Наполеон", meta["candidates"])

    async def test_no_extra_queries_per_turn(self) -> None:
        await self.send("Наполеон кім болды?")
        self.assertFalse({"routing_chunks", "domain_subjects", "alias_page"} & set(self.db.queries))

    async def test_one_subject_behaves_as_before(self) -> None:
        svc = TutorService(FakeDB(), gateway=FakeGateway(tags()), clock=lambda: NOW)  # type: ignore[arg-type]
        svc._subjects = SubjectSlugs()
        turn = type("T", (), dict(state={}, subject_id=KZ))()
        lexical, route = svc._route(turn, "Қазақ хандығы", AliasIndex(ALIASES))
        self.assertEqual((lexical, route, turn.subject_id), ([1], None, KZ))
        await svc.close()


class BuildNodesScopeTests(unittest.TestCase):
    def test_every_write_is_limited_to_the_subject(self) -> None:
        calls: list[tuple[str, tuple]] = []

        class Conn:
            def transaction(self):
                class T:
                    async def __aenter__(self): return None
                    async def __aexit__(self, *_): return False
                return T()

            async def execute(self, sql, *args): calls.append((" ".join(sql.split()), args))
            async def executemany(self, sql, rows): calls.append((" ".join(sql.split()), tuple(rows)))
            async def fetch(self, sql, *args): calls.append((" ".join(sql.split()), args)); return []
            async def fetchval(self, sql, *args): calls.append((" ".join(sql.split()), args)); return 0
            async def copy_records_to_table(self, *a, **k): calls.append(("copy", ()))

        asyncio.run(build_nodes.write(Conn(), WH, [], {}))
        scoped = [(s, a) for s, a in calls if s.startswith(("delete", "with", "update", "select"))]
        self.assertGreaterEqual(len(scoped), 4)
        for sql, args in scoped:
            self.assertIn("subject_id = $1::uuid", sql)
            self.assertEqual(args[0], WH)


if __name__ == "__main__":
    unittest.main()
