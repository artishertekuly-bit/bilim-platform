"""link_topics: the dollar cap, resuming from the plan file and the choice of §. No DB, no network."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.examiner.bank.import_json import VectorIndex
from app.examiner.bank.link_topics import CapReached, choose, cited, embed_plan, nearest, read_plan

CENTROIDS = VectorIndex([[1.0, 0.0], [0.0, 1.0]], ["b.md#§1", "b.md#§2"])
ROWS = [{"question_id": f"q{i}", "text": "х" * 100} for i in range(4)]
RATE = 1e-5     # worst case of one 2-row batch: 200 chars × 2 tokens × 1e-5 × 1 attempt = $0.004


class LinkTopicsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "plan.jsonl"
        self.calls: list[int] = []

    async def embed(self, texts):
        self.calls.append(len(texts))
        return [[0.9, 0.1]] * len(texts), 0.001

    async def run_plan(self, *, max_usd: float, embed=None) -> float:
        return await embed_plan(ROWS, centroids=CENTROIDS, path=self.path, max_usd=max_usd, embed=embed or self.embed,
                                usd_per_token=RATE, attempts=1, batch_size=2)

    async def test_spends_reported_cost_and_never_repeats(self) -> None:
        self.assertAlmostEqual(await self.run_plan(max_usd=1), 0.002)
        self.assertAlmostEqual(await self.run_plan(max_usd=1), 0.002)
        self.assertEqual(self.calls, [2, 2])
        links, spent = read_plan(self.path)
        self.assertEqual((set(links), round(spent, 4)), ({"q0", "q1", "q2", "q3"}, 0.002))
        self.assertEqual(links["q0"][0][0], "b.md#§1")

    async def test_cap_stops_before_the_call_and_covers_earlier_runs(self) -> None:
        with self.assertRaises(CapReached):
            await self.run_plan(max_usd=0.003)
        self.assertEqual(self.calls, [])
        with self.assertRaises(CapReached):
            await self.run_plan(max_usd=0.0045)      # batch 1 spends 0.001, batch 2 could reach 0.005
        self.assertEqual(self.calls, [2])
        with self.assertRaises(CapReached):
            await self.run_plan(max_usd=0.0045)
        self.assertEqual(self.calls, [2])

    async def test_failed_or_unreported_call_counts_the_worst_case(self) -> None:
        async def broken(texts):
            raise OSError("down")

        with self.assertRaises(OSError):
            await self.run_plan(max_usd=1, embed=broken)
        links, spent = read_plan(self.path)
        self.assertEqual((links, round(spent, 6)), ({}, 0.004))

        async def silent(texts):
            return [[1.0, 0.0]] * len(texts), 0.0

        self.assertAlmostEqual(await self.run_plan(max_usd=1, embed=silent), 0.012)

    async def test_torn_last_line_is_ignored(self) -> None:
        self.path.write_text(json.dumps({"usd": 0.1, "links": {"q0": [["b.md#§1", 0.7]]}}) + '\n{"usd": 0.', "utf-8")
        self.assertEqual(read_plan(self.path), ({"q0": [["b.md#§1", 0.7]]}, 0.1))

    def test_choose_needs_threshold_and_existing_paragraph(self) -> None:
        links = {"a": [["b.md#§1", 0.5]], "b": [["b.md#§1", 0.49]], "c": [["gone#§9", 0.9]], "d": []}
        self.assertEqual(choose(links, {"b.md#§1"}, 0.5), {"a": "b.md#§1"})

    def test_cited_paragraph_wins_over_the_nearest(self) -> None:
        paragraphs = [dict(topic_id="d7#§10", grade=7, paragraph_no="10"), dict(topic_id="d6#§16–17", grade=6, paragraph_no="16–17"),
                      dict(topic_id="a#§3", grade=10, paragraph_no="3"), dict(topic_id="b#§3", grade=10, paragraph_no="3")]
        rows = [dict(question_id="a", stem="7-сынып оқулығына сәйкес (§10), кім?", explanation=""),
                dict(question_id="b", stem="Кім?", explanation="6-сынып оқулығы, §17 бойынша."),
                dict(question_id="c", stem="10-сынып оқулығында (§3) не айтылған?", explanation=""),   # екі бөлім: белгісіз
                dict(question_id="d", stem="Кім?", explanation=""), dict(question_id="e", stem="7-сынып (§99)", explanation="")]
        named = cited(rows, paragraphs)
        self.assertEqual(named, {"a": "d7#§10", "b": "d6#§16–17"})
        self.assertEqual(choose({"a": [["x", 0.9]], "d": [["x", 0.6]]}, {"x"}, 0.5, named),
                         {"a": "d7#§10", "b": "d6#§16–17", "d": "x"})

    def test_nearest_is_sorted(self) -> None:
        [[first, second]] = nearest(CENTROIDS, [[0.2, 0.8]])
        self.assertEqual((first[0], second[0]), ("b.md#§2", "b.md#§1"))
        self.assertGreater(first[1], second[1])


if __name__ == "__main__":
    unittest.main()
