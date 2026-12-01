"""D103: пән атауы сұраныстың тілінде (app/subject_names.py).

Дерекқор жалған. Басты талап: атаулар оқылмаса (мысалы name_en әлі көші-қонсыз) тізім бұзылмайды — бұрынғы атау қалады.
"""

from __future__ import annotations

import asyncio
import unittest

from app.subject_names import NAMES_SQL, pick_name, subject_titles

HISTORY = {"id": "h", "name_kk": "Қазақстан тарихы", "name_ru": "История Казахстана", "name_en": "History of Kazakhstan"}
WORLD = {"id": "w", "name_kk": "Дүниежүзі тарихы", "name_ru": "Всемирная история", "name_en": None}


class FakeDb:
    def __init__(self, rows=None, error: Exception | None = None):
        self.rows = rows or []
        self.error = error
        self.calls: list[tuple[str, list[str]]] = []

    async def fetch(self, sql, ids):
        self.calls.append((sql, ids))
        if self.error is not None:
            raise self.error
        return [row for row in self.rows if row["id"] in ids]


def run(coro):
    return asyncio.run(coro)


class SubjectNamesTests(unittest.TestCase):
    def test_pick_name_by_language_with_kazakh_fallback(self):
        self.assertEqual(pick_name(HISTORY, "kk"), "Қазақстан тарихы")
        self.assertEqual(pick_name(HISTORY, "ru"), "История Казахстана")
        self.assertEqual(pick_name(HISTORY, "en"), "History of Kazakhstan")
        self.assertEqual(pick_name(WORLD, "en"), "Дүниежүзі тарихы")  # name_en бос — қазақша

    def test_titles_read_once_for_unique_ids(self):
        db = FakeDb([HISTORY, WORLD])
        titles = run(subject_titles(db, ["h", "w", "h", None, ""], "ru"))
        self.assertEqual(titles, {"h": "История Казахстана", "w": "Всемирная история"})
        self.assertEqual(db.calls, [(NAMES_SQL, ["h", "w"])])

    def test_no_ids_no_query(self):
        db = FakeDb([HISTORY])
        self.assertEqual(run(subject_titles(db, [], "en")), {})
        self.assertEqual(db.calls, [])

    def test_database_error_keeps_stored_titles(self):
        db = FakeDb(error=RuntimeError('column "name_en" does not exist'))
        with self.assertLogs("bilim.subject_names", level="WARNING"):
            self.assertEqual(run(subject_titles(db, ["h"], "en")), {})


if __name__ == "__main__":
    unittest.main()
