"""D104: ойынға аралас деңгейлі жинақ — салмақ, банк бірінші, генерация тек тапшылыққа және `cap`-қа дейін."""

from __future__ import annotations

import asyncio
import random
import unittest
import uuid
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

from app.examiner.session import tasks as T
from app.examiner.session.retrieval import McqAssembly

HISTORY = [f for f in T.GAME_FORMATS if f not in ("formula_builder", "slider")]


def refs(fmt: str, tier: str, n: int, level: int | None = None) -> list[T.TaskRef]:
    return [T.TaskRef(str(uuid.uuid4()), level or T.FORMAT_LEVEL[fmt], fmt, tier, "kazakh8.md#§3") for _ in range(n)]


class PureTests(unittest.TestCase):
    def test_apportion_is_exact_and_fair(self) -> None:
        self.assertEqual(T.apportion(10, {"a": 0.5, "b": 0.35, "c": 0.15}), {"a": 5, "b": 4, "c": 1})
        for total in range(0, 60):
            self.assertEqual(sum(T.apportion(total, {"a": 0.4, "b": 0.45, "c": 0.15}).values()), total)
        self.assertEqual(T.apportion(3, {}), {})

    def test_mix_follows_level_and_tier_weights(self) -> None:
        plan = T.plan_mix(30, HISTORY, random.Random(1))
        self.assertEqual(sum(plan.values()), 30)
        levels, tiers = Counter(), Counter()
        for (lvl, fmt, tier), n in plan.items():
            self.assertEqual(T.FORMAT_LEVEL[fmt], lvl)
            levels[lvl] += n
            tiers[tier] += n
        self.assertEqual((levels[1], levels[2], levels[4]), (15, 10, 5))       # 50 / 35 / 15 %
        self.assertEqual((tiers["X1"], tiers["X2"], tiers["X3"]), (12, 14, 4))  # 40 / 45 / 15 %
        self.assertEqual({fmt for (_, fmt, _) in plan}, set(HISTORY))           # әр формат кемінде бір рет

    def test_missing_level_gives_its_weight_to_the_others(self) -> None:
        plan = T.plan_mix(20, ["mcq", "true_false_fix"], random.Random(2))
        levels = Counter()
        for (lvl, _, _), n in plan.items():
            levels[lvl] += n
        self.assertEqual(sum(levels.values()), 20)
        self.assertEqual(set(levels), {1, 2})
        self.assertGreater(levels[1], levels[2])                               # 50 : 35

    def test_formats_follow_the_subject(self) -> None:
        self.assertEqual(T.game_formats(T.GAME_FORMATS, {"formula_builder": False, "slider": False}), HISTORY)
        self.assertEqual(T.game_formats(["mcq", "socratic", "short_answer", "mcq"], {}), ["mcq"])   # ЖИ форматы жоқ

    def test_take_then_fill_gaps_in_order(self) -> None:
        pools = {("sequence", "X2"): refs("sequence", "X2", 1), ("sequence", "X1"): refs("sequence", "X1", 1),
                 ("error_step", "X2"): refs("error_step", "X2", 5), ("mcq", "X1"): refs("mcq", "X1", 9)}
        chosen: list[T.TaskRef] = []
        short = T.take({(2, "sequence", "X2"): 4}, pools, chosen)
        self.assertEqual((len(chosen), short), (1, {(2, "sequence", "X2"): 3}))
        left = T.fill_gaps(short, pools, chosen)
        self.assertEqual(left, 0)
        self.assertEqual([r.format for r in chosen], ["sequence", "sequence", "error_step", "error_step"])

    def test_cap_limits_generation(self) -> None:
        short = {(1, "matching", "X2"): 5, (2, "sequence", "X2"): 9, (4, "priority", "X1"): 6}
        capped = T.cap_deficit(short, 12)
        self.assertEqual(sum(capped.values()), 12)
        self.assertEqual(T.cap_deficit({(1, "mcq", "X1"): 3}, 12), {(1, "mcq", "X1"): 3})


class FakeConn:
    def __init__(self, rows) -> None:
        self.rows = rows
        self.calls: list[tuple] = []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        formats, tiers, topics = args[2], args[3], args[4]
        return [{"question_id": r.question_id, "level": r.level, "format": r.format, "tier": r.tier,
                 "topic_id": r.topic_id} for r in self.rows
                if r.format in formats and r.tier in tiers and (topics is None or r.topic_id in topics)]


class FakePool:
    def __init__(self, rows) -> None:
        self.conn = FakeConn(rows)

    @asynccontextmanager
    async def acquire(self):
        yield self.conn

    async def fetchval(self, sql, *args):
        return "Қазақстан тарихы" if "corpus.subjects" in sql else datetime.now(timezone.utc)


class FakeService:
    def __init__(self, bank: list[T.TaskRef], mcqs: list[tuple[str, str]]) -> None:
        self._pool = FakePool(bank)
        self.mcqs = mcqs
        self.mcq_calls: list[dict] = []
        self._rag = SimpleNamespace(fetch=self._rag_fetch)

    async def _rag_fetch(self, sql, *args):
        return [{"topic_id": "kazakh8.md#§3"}, {"topic_id": "kazakh8.md#§4"}]

    async def _applicability(self, conn, subject_id):
        return {"formula_builder": False, "slider": False}

    async def _rank_topics(self, subject_id, text, limit):
        return [SimpleNamespace(paragraph=SimpleNamespace(topic_id="kazakh8.md#§3"))]

    async def assemble_mcqs(self, student_id, subject_id, query_text, count, *, bank_only, tiers, lang):
        self.mcq_calls.append({"count": count, "bank_only": bank_only, "tiers": tiers})
        rows = [m for m in self.mcqs if m[1] in tiers][:count]
        return McqAssembly(tuple(r[0] for r in rows), len(rows), 0, True, tuple(r[1] for r in rows))


class AssemblerTests(unittest.TestCase):
    def assembler(self, bank, mcqs, generated=None):
        service = FakeService(bank, mcqs)
        assembler = T.TaskAssembler(service, random.Random(5))
        asked: list[tuple] = []

        async def fake_level(subject_id, topic_id, level, need, lang):
            asked.append((topic_id, level, dict(need)))
            return [ref for (fmt, tier), n in need.items() for ref in refs(fmt, tier, n)]

        assembler._generate_level = generated or fake_level
        return service, assembler, asked

    def test_full_bank_is_zero_cost(self) -> None:
        bank = [r for fmt in HISTORY if fmt != "mcq" for tier in T.TIERS for r in refs(fmt, tier, 6)]
        mcqs = [(str(uuid.uuid4()), tier) for tier in T.TIERS for _ in range(40)]
        _, assembler, asked = self.assembler(bank, mcqs)
        result = asyncio.run(assembler.assemble("u", "s", None, 30))
        self.assertEqual((len(result.items), result.generated, result.from_bank, asked), (30, 0, 30, []))
        self.assertEqual(len(set(result.question_ids)), 30)
        levels = Counter(r.level for r in result.items)
        self.assertEqual((levels[1], levels[2], levels[4]), (15, 10, 5))

    def test_short_bank_generates_only_the_gap_up_to_the_cap(self) -> None:
        mcqs = [(str(uuid.uuid4()), "X1") for _ in range(60)]                 # банкте тек X1 тест
        _, assembler, asked = self.assembler([], mcqs)
        result = asyncio.run(assembler.assemble("u", "s", None, 30, cap=12))
        self.assertEqual(len(result.items), 30)
        self.assertEqual(result.generated, 12)
        self.assertEqual(sum(n for _, _, need in asked for n in need.values()), 12)
        self.assertEqual({topic for topic, _, _ in asked} <= {"kazakh8.md#§3", "kazakh8.md#§4"}, True)
        self.assertEqual(result.from_bank, 18)                                 # қалғаны — банктегі тест

    def test_preview_never_generates(self) -> None:
        _, assembler, asked = self.assembler([], [(str(uuid.uuid4()), "X1") for _ in range(60)])
        result = asyncio.run(assembler.assemble("u", "s", None, 30, bank_only=True))
        self.assertEqual((asked, result.generated, result.deficit), ([], 0, 12))

    def test_no_generation_when_turned_off(self) -> None:
        _, assembler, asked = self.assembler([], [(str(uuid.uuid4()), "X1") for _ in range(60)])
        result = asyncio.run(assembler.assemble("u", "s", None, 30, generate=False))
        self.assertEqual((asked, result.generated, len(result.items)), ([], 0, 30))

    def test_narrow_topic_filters_bank_by_paragraph(self) -> None:
        bank = refs("sequence", "X2", 3) + [T.TaskRef(str(uuid.uuid4()), 2, "sequence", "X2", "kazakh9.md#§1")]
        service, assembler, _ = self.assembler(bank, [(str(uuid.uuid4()), "X1") for _ in range(30)])
        asyncio.run(assembler.assemble("u", "s", "Абылай хан", 20, generate=False))
        sql, args = service._pool.conn.calls[0]
        self.assertEqual(args[4], ["kazakh8.md#§3"])

    def test_generation_failure_still_fills_the_set(self) -> None:
        async def broken(*args):
            raise RuntimeError("llm down")

        _, assembler, _ = self.assembler([], [(str(uuid.uuid4()), "X1") for _ in range(60)], generated=broken)
        result = asyncio.run(assembler.assemble("u", "s", None, 30))
        self.assertEqual((len(result.items), result.generated), (30, 0))


if __name__ == "__main__":
    unittest.main()
