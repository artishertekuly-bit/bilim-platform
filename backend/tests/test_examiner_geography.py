"""Phase 3A: `subject='geography'` at parity with history / world_history.

No database and no LLM: importers run on fakes, retrieval and audit are pure, the games and tutor paths use fake pools.
"""

from __future__ import annotations

import asyncio
import random
import tempfile
import unittest
import json
from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from app.examiner.bank import import_translations as T
from app.examiner.bank.audit import BankQuestion, audit
from app.examiner.bank.import_json import CORPUS_KEY, DEFAULT_BATCH, Options, build_parser, parse_item, run, to_row
from app.examiner.session import retrieval as R
from app.games import provider as P
from app.tutor.errors import TutorError
from app.tutor.service import TutorService

from tests.test_examiner_import_json import KZ, WORLD, FakeEmbedder, FakeRepo

SECTIONS = [f"Бөлім {i}" for i in range(1, 8)]


def geo(n: int, **kw: Any) -> dict[str, Any]:
    item = {
        "id": n, "fact_key": f"geo-{n}", "question": f"Қай өзен №{n} аймақта ең ұзын?",
        "options": {"A": "Ертіс", "B": "Сырдария", "C": "Іле", "D": "Жайық"}, "answer": "A",
        "section": SECTIONS[n % 7], "subtopic": f"Өзендер {n % 3}", "region_scope": "Қазақстан",
        "skill_type": "факт", "exam_level": "базалық", "explanation": "Ертіс — ең ұзын өзен.",
        "verified_source": "x", "subtopic_order": 1, "order_in_subtopic": n,
    }
    item.update(kw)
    return item


class GeographyImportTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def _file(self, items: list[dict]) -> Path:
        path = Path(self._tmp.name) / "geography_full.json"
        path.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
        return path

    def test_geography_keys_map_and_year_is_null(self) -> None:
        item = parse_item(geo(1), require_year=False)
        self.assertIsNotNone(item)
        row = to_row(item, topic_id=None, embedding=None)
        self.assertEqual((row["era"], row["period_label"], row["year_sort"]), (SECTIONS[1], "Қазақстан", None))
        self.assertEqual(row["ecd_evidence"]["code_check_target"]["correct_option_id"], "a")
        self.assertEqual((row["ecd_evidence"]["skill_type"], row["ecd_evidence"]["exam_level"]), ("факт", "базалық"))
        self.assertEqual(row["ecd_evidence"]["support_quote"], "")

    def test_history_still_requires_year(self) -> None:
        self.assertIsNone(parse_item(geo(1)))
        self.assertIsNone(parse_item({**KZ, "year_sort": None}))
        self.assertIsNone(parse_item(geo(1, year_sort="1900"), require_year=False))  # present but not an int
        self.assertEqual(parse_item(KZ).year_sort, 1711)
        self.assertEqual(parse_item(WORLD).period_label, "Антика")

    def test_batch_default_is_50(self) -> None:
        self.assertEqual(DEFAULT_BATCH, 50)
        self.assertEqual(Options().batch_size, 50)
        self.assertEqual(build_parser().parse_args(["--input", "geography=x.json"]).batch_size, 50)

    def _run(self, path: Path, repo: FakeRepo, embedder: FakeEmbedder, write: bool = True) -> list[str]:
        return asyncio.run(run([("geography", path)], repo=repo, embedder=embedder,
                               options=Options(write=write, t6_mode="off")))

    def test_write_embeds_new_only_and_never_links(self) -> None:
        path = self._file([geo(n) for n in range(120)])
        repo, embedder = FakeRepo(), FakeEmbedder()
        self._run(path, repo, embedder)
        self.assertNotIn("topic_centroids", repo.calls)
        self.assertNotIn(CORPUS_KEY, {key for key, _ in embedder.calls})
        self.assertEqual([n for _, n in embedder.calls], [50, 50, 20])        # batch = 50
        self.assertEqual(repo.calls.count("insert_batch"), 3)
        self.assertTrue(all(r["topic_id"] is None and r["year_sort"] is None for r in repo.rows))

    def test_rerun_spends_nothing(self) -> None:
        path = self._file([geo(n) for n in range(60)])
        known = {f"geo-{n}" for n in range(60)}

        class Loaded(FakeRepo):
            async def load_subject(self, slug):
                state = await super().load_subject(slug)
                state.fact_keys |= known
                return state

        repo, embedder = Loaded(), FakeEmbedder()
        lines = self._run(path, repo, embedder)
        self.assertEqual(embedder.calls, [])
        self.assertNotIn("insert_batch", repo.calls)
        self.assertTrue(any("skipped_dup fact_key 60" in line for line in lines))
        self.assertTrue(any("est_embed_cost $0.0000" in line for line in lines))

    def test_dry_run_costs_small_embeddings_only(self) -> None:
        path = self._file([geo(n) for n in range(10)])
        repo, embedder = FakeRepo(), FakeEmbedder()
        lines = self._run(path, repo, embedder, write=False)
        self.assertEqual(embedder.calls, [])
        chars = sum(len(parse_item(geo(n), require_year=False).embed_text()) for n in range(10))
        self.assertTrue(any(f"est_embed_cost ${chars * 1e-6:.4f}" in line for line in lines))


class GeographyTranslationTest(unittest.TestCase):
    def test_ru_links_by_fact_key_with_answer_parity(self) -> None:
        parents = {"geo-1": T.Parent("q1", "a"), "geo-2": T.Parent("q2", "b")}
        ru = [geo(1, question="Какая река самая длинная?", section="Раздел", region_scope="Казахстан"),
              geo(2), geo(3), geo(1)]
        stats = T.Stats("geography", "ru.json")
        rows = T.match(ru, parents, stats)
        self.assertEqual([r.question_id for r in rows], ["q1"])
        self.assertEqual((rows[0].era, rows[0].period_label), ("Раздел", "Казахстан"))
        self.assertEqual((stats.mismatched, stats.unmatched, stats.duplicate, stats.invalid), (1, 1, 1, 0))

    def test_history_translation_still_requires_year(self) -> None:
        stats = T.Stats("history", "ru.json")
        T.match([geo(1)], {"geo-1": T.Parent("q1", "a")}, stats)
        self.assertEqual(stats.invalid, 1)


def bank(n: int, **kw: Any) -> R.BankMcq:
    fields = dict(question_id=f"q{n}", origin="imported", topic_id=None, tier="X1", era=SECTIONS[n % 7],
                  subtopic=f"Тақырып {n % 3}", period_label="Қазақстан", year_sort=None, fact_key=f"geo-{n}")
    fields.update(kw)
    return R.BankMcq(**fields)


class GeographyRetrievalTest(unittest.TestCase):
    def test_subject_name_is_broad_in_both_languages(self) -> None:
        self.assertTrue(R.parse_query("География", "География").broad)
        self.assertTrue(R.parse_query("география пәні бойынша", "").broad)

    def test_broad_stratifies_evenly_across_seven_sections(self) -> None:
        items = [bank(n) for n in range(140)]
        chosen = R.select(items, R.parse_query("", "География"), 21, random.Random(1))
        self.assertEqual(Counter(i.era for i in chosen), Counter({s: 3 for s in SECTIONS}))
        self.assertEqual(len({i.fact_key for i in chosen}), 21)
        for section in SECTIONS:                      # each section cycles its subtopics
            self.assertEqual(len({i.subtopic for i in chosen if i.era == section}), 3)

    def test_max_one_per_fact_key(self) -> None:
        items = [bank(n, fact_key="geo-same") for n in range(10)] + [bank(99)]
        chosen = R.select(items, R.parse_query(""), 5, random.Random(2))
        self.assertEqual(len(chosen), 2)

    def test_narrow_matches_metadata_or_cosine_without_years(self) -> None:
        query = R.parse_query("Өзендер")
        hit = bank(1, subtopic="Өзендер мен көлдер")
        ru_hit = bank(2, subtopic="x", era="y", period_label="z", alt_meta="Өзендер")
        close = bank(3, subtopic="x", era="y", period_label="z", similarity=0.76)
        far = bank(4, subtopic="x", era="y", period_label="z", similarity=0.75)
        chosen = {i.question_id for i in R.select([hit, ru_hit, close, far], query, 10, random.Random(3))}
        self.assertEqual(chosen, {"q1", "q2", "q3"})

    def test_deficit_only(self) -> None:
        self.assertEqual((R.deficit(20, 20), R.deficit(20, 14)), (0, 6))


class GeographyAuditTest(unittest.TestCase):
    def test_imported_geography_row_is_not_flagged(self) -> None:
        row = to_row(parse_item(geo(1), require_year=False), topic_id=None, embedding=None)
        evidence = row["ecd_evidence"]
        question = BankQuestion(
            question_id="g1", topic_id=None, level=1, format="mcq", x_tier="X1",
            created_at=datetime(2026, 12, 10, tzinfo=timezone.utc), content=row["question_content"],
            key=evidence["code_check_target"], ecd_skill=row["ecd_skill"], evidence=evidence["evidence"],
            support_quote=evidence["support_quote"], reference_text=row["reference_context"]["text"],
            embedding=None, origin="imported", subject="geography",
        )
        self.assertEqual(audit([question]), [])


class FakeConn:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    async def fetch(self, sql: str, *args: Any) -> list[dict]:
        return self._rows if "bank_subjects" in sql else []


class FakePool:
    def __init__(self, rows: list[dict]) -> None:
        self._conn = FakeConn(rows)

    @asynccontextmanager
    async def acquire(self):
        yield self._conn

    async def fetch(self, sql: str, *args: Any) -> list[dict]:
        return []


class FakeRag:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    async def fetch(self, sql: str, *args: Any) -> list[dict]:
        return self._rows


class GamesLoaderTest(unittest.TestCase):
    def test_bank_only_geography_is_listed_without_generation(self) -> None:
        pool = FakePool([{"subject_id": "geo", "title": "География", "mcq": 5462},
                         {"subject_id": "hist", "title": "Қазақстан тарихы", "mcq": 900}])
        rag = FakeRag([{"subject_id": "hist", "title": "Қазақстан тарихы"}])
        qb = P.QuestionBank(pool, rag=rag, rng=random.Random(0), examiner=None)
        with mock.patch.object(P, "on_demand_enabled", return_value=True):
            found = {s.subject_id: s for s in asyncio.run(qb.subjects("ru"))}
        self.assertEqual(found["geo"].title, "География")
        self.assertEqual(found["geo"].mcq, 5462)
        self.assertFalse(found["geo"].can_generate)
        self.assertTrue(found["hist"].can_generate)


class TutorGateTest(unittest.TestCase):
    def test_geography_without_indexed_chunks_is_a_clean_404(self) -> None:
        fake = mock.Mock()

        async def subjects(lang: str = "kk") -> list:
            return []   # geography has no tutor nodes / textbook chunks

        fake.subjects = subjects
        with self.assertRaises(TutorError) as caught:
            asyncio.run(TutorService.current_conversation(fake, "student", "geo"))
        self.assertEqual((caught.exception.status, caught.exception.code), (404, "NOT_FOUND"))


if __name__ == "__main__":
    unittest.main()
