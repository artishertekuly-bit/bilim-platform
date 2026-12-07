"""D101: RU translations merged onto the Kazakh question rows, and bilingual serving ($0, no embeddings).

No database: the merge runs against a fake repository; service paths use fake pools.
"""

from __future__ import annotations

import inspect
import random
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from app.examiner.bank import import_translations as M
from app.examiner.bank.import_json import parse_item
from app.examiner.session import retrieval as R
from app.examiner.session import service as S
from app.examiner.session.dto import StartMixedRequest, StartSessionRequest
from app.examiner.session.service import ExaminerService

SUBJECT = "00000000-0000-0000-0000-000000000001"
STUDENT = "00000000-0000-0000-0000-0000000000bb"


def kk_shape(fact_key: str, answer: str = "B", **kw: Any) -> dict[str, Any]:
    item = {"id": 7, "subtopic_order": 1, "exam_level": 1, "era": "Казахское ханство", "subtopic": "Абылай хан",
            "year_sort": 1711, "period_label": "1711 г.", "question": "В каком году родился Абылай хан?",
            "options": {"A": "1709", "B": "1711", "C": "1723", "D": "1781"}, "correct_answer": answer,
            "fact_key": fact_key, "explanation": "Абылай хан родился в 1711 году.", "verified_source": "Учебник 8"}
    item.update(kw)
    return item


def world_shape(fact_key: str, answer: str = "B", **kw: Any) -> dict[str, Any]:
    item = kk_shape(fact_key, answer, **kw)
    item["period"] = item.pop("period_label")
    item["answer"] = item.pop("correct_answer")
    return item


class FakeRepo:
    def __init__(self, parents: dict[str, M.Parent]) -> None:
        self._parents = parents
        self.rows: dict[tuple[str, str], M.Translation] = {}
        self.batches: list[int] = []

    async def parents(self, slug: str) -> dict[str, M.Parent]:
        return self._parents

    async def upsert(self, lang: str, rows) -> tuple[int, int]:
        self.batches.append(len(rows))
        inserted = updated = 0
        for row in rows:
            key = (row.question_id, lang)
            old = self.rows.get(key)
            if old is None:
                inserted += 1
            elif old != row:
                updated += 1
            else:
                continue
            self.rows[key] = row
        return inserted, updated


class NormalizationTests(unittest.TestCase):
    def test_period_and_answer_are_read_as_period_label_and_correct_answer(self) -> None:
        world = M.normalize(world_shape("w1"))
        self.assertEqual((world["period_label"], world["correct_answer"]), ("1711 г.", "B"))
        self.assertNotIn("period", world)
        self.assertEqual(parse_item(world), parse_item(M.normalize(kk_shape("w1"))))

    def test_canonical_keys_win_over_aliases(self) -> None:
        both = {**kk_shape("k1"), "answer": "D", "period": "x"}
        self.assertEqual(M.normalize(both)["correct_answer"], "B")


class MatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.parents = {"kz-1": M.Parent("q-1", "b"), "kz-2": M.Parent("q-2", "b"), "kz-3": M.Parent("q-3", "c")}

    def test_exact_join_and_every_guard(self) -> None:
        items = [
            kk_shape("kz-1"),                                    # matched
            world_shape("kz-2"),                                 # matched (aliases)
            kk_shape("kz-3"),                                    # parent's answer is C: letter mismatch
            kk_shape("kz-filtered"),                             # filtered out in Phase 1: no parent
            kk_shape("kz-1"),                                    # duplicate fact_key
            kk_shape("kz-bad", options={"A": "1", "B": " ", "C": "3", "D": "4"}),  # empty option
            kk_shape("kz-bad2", question=""),                    # empty stem
            "not an object",
        ]
        stats = M.Stats("history", "kz_history_full_ru.json")
        rows = M.match(items, self.parents, stats)
        self.assertEqual([r.question_id for r in rows], ["q-1", "q-2"])  # joined to the Kazakh question_id
        self.assertEqual((stats.total, stats.matched, stats.mismatched, stats.unmatched, stats.duplicate,
                          stats.invalid), (8, 2, 1, 1, 1, 3))
        first = rows[0]
        self.assertEqual(first.question_content["options"][1], {"id": "b", "text": "1711"})  # parent's option ids
        self.assertEqual((first.era, first.period_label, first.verified_source),
                         ("Казахское ханство", "1711 г.", "Учебник 8"))

    def test_answer_given_as_option_text_is_checked_too(self) -> None:
        stats = M.Stats("history", "x.json")
        self.assertEqual(len(M.match([kk_shape("kz-3", answer="1723")], self.parents, stats)), 1)


class MergeRunTests(unittest.IsolatedAsyncioTestCase):
    async def test_batches_of_fifty_and_idempotent_rerun(self) -> None:
        parents = {f"kz-{i}": M.Parent(f"q-{i}", "b") for i in range(120)}
        items = [kk_shape(f"kz-{i}") for i in range(120)] + [kk_shape("kz-orphan")]
        repo = FakeRepo(parents)
        inputs = [("history", Path("ru.json"))]
        dry = await M.run(inputs, repo=repo, lang="ru", write=False, load=lambda _: items)
        self.assertEqual((dry[0].matched, dry[0].unmatched, repo.batches, repo.rows), (120, 1, [], {}))
        [first] = await M.run(inputs, repo=repo, lang="ru", write=True, load=lambda _: items)
        self.assertEqual(repo.batches, [50, 50, 20])
        self.assertEqual((first.inserted, first.updated, first.unchanged), (120, 0, 0))
        [again] = await M.run(inputs, repo=repo, lang="ru", write=True, load=lambda _: items)
        self.assertEqual((again.inserted, again.updated, again.unchanged), (0, 0, 120))
        self.assertEqual(len(repo.rows), 120)  # no duplicates, no orphan
        edited = [kk_shape("kz-0", explanation="Новое пояснение.")] + items[1:]
        [third] = await M.run(inputs, repo=repo, lang="ru", write=True, load=lambda _: edited)
        self.assertEqual((third.inserted, third.updated), (0, 1))

    async def test_kazakh_is_never_a_translation(self) -> None:
        with self.assertRaises(ValueError):
            await M.run([("history", Path("x"))], repo=FakeRepo({}), lang="kk", write=True, load=lambda _: [])

    def test_upsert_is_conflict_safe_and_skips_unchanged_rows(self) -> None:
        source = inspect.getsource(M.PgTranslationRepo.upsert)
        self.assertIn("on conflict (question_id, lang) do update", source)
        self.assertIn("is distinct from", source)


class RussianRetrievalTests(unittest.TestCase):
    def test_russian_metadata_matches_without_reembedding(self) -> None:
        row = R.BankMcq(question_id="q", origin="imported", topic_id=None, tier="X1",
                        era="Моңғол дәуірі", subtopic="Алтын Орда", alt_meta="Золотая Орда Монгольская эпоха")
        query = R.parse_query("Золотая", "Қазақстан тарихы История Казахстана")
        self.assertTrue(R.word_hit(row, query))
        kk_only = R.BankMcq(**{**row.__dict__, "alt_meta": None})
        self.assertFalse(R.word_hit(kk_only, query))

    def test_russian_subject_name_is_broad_and_centuries_parse(self) -> None:
        self.assertTrue(R.parse_query("История Казахстана", "Қазақстан тарихы История Казахстана").broad)
        self.assertEqual(R.parse_query("XV век").years, (1401, 1500))


class FakeConn:
    def __init__(self, pool: "FakePool") -> None:
        self.pool = pool

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        if "cross join lateral" in sql:
            self.pool.bank_calls.append((sql, args))
            return [dict(r) for r in self.pool.bank]
        if "format_applicability" in sql:
            return []
        if "q.concept_key, case when l.question_id" in sql:  # _mixed_non_mcq
            return []
        raise AssertionError(f"unexpected fetch: {sql[:80]}")

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        if "from corpus.subjects" in sql:
            return {"name_kk": "Қазақстан тарихы", "name_ru": "История Казахстана", "slug": "history"}
        raise AssertionError(f"unexpected fetchrow: {sql[:80]}")

    async def fetchval(self, sql: str, *args: Any) -> Any:
        if "from corpus.textbooks" in sql:
            return "kz7"
        raise AssertionError(f"unexpected fetchval: {sql[:80]}")


class FakePool:
    def __init__(self, bank: list[dict[str, Any]]) -> None:
        self.bank = bank
        self.bank_calls: list[tuple[str, tuple]] = []
        self.title_sql: list[str] = []

    @asynccontextmanager
    async def acquire(self):
        yield FakeConn(self)

    async def fetchval(self, sql: str, *args: Any) -> Any:
        self.title_sql.append(sql)
        return "Қазақстан тарихы История Казахстана" if "name_ru" in sql else "Қазақстан тарихы"


def bank_row(qid: str, **kw: Any) -> dict[str, Any]:
    row = dict(question_id=qid, origin="imported", topic_id=None, tier="X1", era="Қазақ хандығы дәуірі",
               subtopic="Абылай хан", period_label="1711 ж.", year_sort=1711, fact_key=f"fk-{qid}", concept_key=None,
               similarity=None, leased_at=None, alt_meta=None)
    row.update(kw)
    return row


class BilingualServiceTests(unittest.IsolatedAsyncioTestCase):
    def service(self, pool: FakePool) -> ExaminerService:
        return ExaminerService(pool, rng=random.Random(2))  # type: ignore[arg-type]

    async def test_ru_assembly_matches_russian_metadata(self) -> None:
        pool = FakePool([bank_row(f"q{i}", alt_meta="Хан Абылай Золотой век") for i in range(5)])
        result = await self.service(pool).assemble_mcqs(STUDENT, SUBJECT, "Золотой", 5, bank_only=True,
                                                        lang="ru")
        self.assertEqual(len(result.question_ids), 5)
        sql, args = pool.bank_calls[0]
        self.assertEqual(args[11], "ru")
        self.assertIn("question_translations", sql)
        self.assertIn("name_ru", pool.title_sql[0])

    async def test_kk_assembly_is_unchanged(self) -> None:
        pool = FakePool([bank_row(f"q{i}", alt_meta=None) for i in range(5)])
        result = await self.service(pool).assemble_mcqs(STUDENT, SUBJECT, "Абылай хан", 3, bank_only=True)
        self.assertEqual(len(result.question_ids), 3)
        self.assertIsNone(pool.bank_calls[0][1][11])  # no translation join match
        self.assertEqual(pool.title_sql, ["select name_kk from corpus.subjects where id = $1::uuid"])
        # Russian words do not hit Kazakh-only metadata.
        none = await self.service(FakePool([bank_row("x")])).assemble_mcqs(STUDENT, SUBJECT, "Золотой", 3,
                                                                           bank_only=True)
        self.assertEqual(none.question_ids, ())

    async def test_ru_mixed_session_records_lang_and_russian_title(self) -> None:
        pool = FakePool([bank_row(f"q{i}") for i in range(10)])
        _, snapshot, _ = await self.service(pool)._plan_mixed(STUDENT, SUBJECT, 10, None, lang="ru")
        self.assertEqual((snapshot["lang"], snapshot["scope"]["title"]), ("ru", "История Казахстана"))
        _, kk_snapshot, _ = await self.service(pool)._plan_mixed(STUDENT, SUBJECT, 10, None)
        self.assertNotIn("lang", kk_snapshot)
        self.assertEqual(kk_snapshot["scope"]["title"], "Қазақстан тарихы")

    def test_serving_and_explanation_sql_follow_the_session_language(self) -> None:
        items_sql = inspect.getsource(ExaminerService._items)
        self.assertIn("coalesce(t.question_content, q.question_content)", items_sql)
        current_sql = inspect.getsource(ExaminerService._fetch_open_current_item)
        self.assertIn("coalesce(nullif(btrim(t.explanation), ''), q.explanation)", current_sql)
        for source in (items_sql, current_sql):
            # D104: kk сессия да аударманы алады (ru/en-де құрылған тапсырманың қазақшасы)
            self.assertIn("t.lang = coalesce(ss.composition ->> 'lang', 'kk')", source)


class KazakhRegressionTests(unittest.TestCase):
    def test_kk_requests_hash_and_snapshot_as_before(self) -> None:
        import uuid

        request = StartSessionRequest(client_request_id=uuid.uuid4(), scope_type="topic", scope_id="kz7#§1", level=1)
        self.assertEqual(request.lang, "kk")
        payload = request.model_dump(mode="json")
        # D107: `all_grades` әдепкіде (false) хэшке кірмейді — D107-ге дейінгі сұраныс та сол хэшпен.
        before = {k: v for k, v in payload.items() if k not in ("client_request_id", "lang", "all_grades")}
        self.assertEqual(S._start_fields(payload), before)
        self.assertEqual(S._lang_extra("kk"), {})
        ru = StartMixedRequest(client_request_id=uuid.uuid4(), subject_id=uuid.uuid4(), count=10, lang="ru")
        self.assertEqual(S._start_fields(ru.model_dump(mode="json"))["lang"], "ru")
        self.assertEqual(S._lang_extra("ru"), {"lang": "ru"})

    def test_audit_never_reads_translations(self) -> None:
        from app.examiner.bank.repository import PgBankRepository

        source = inspect.getsource(PgBankRepository.active_questions) + inspect.getsource(PgBankRepository.retire)
        self.assertNotIn("question_translations", source)


if __name__ == "__main__":
    unittest.main()
