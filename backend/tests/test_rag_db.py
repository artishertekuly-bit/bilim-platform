"""RAG_DATABASE_URL пулы: SSL, өлшем, fallback және /health көрсеткіші. Нақты базасыз."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app import rag_db


class SettingsTests(unittest.TestCase):
    def test_ssl_is_off_unless_the_url_asks(self) -> None:
        self.assertIs(rag_db.ssl_setting("postgresql://u:p@127.0.0.1:5433/db"), False)
        self.assertIsNone(rag_db.ssl_setting("postgresql://u:p@db.example:5432/db?sslmode=require"))
        self.assertIsNone(rag_db.ssl_setting("postgresql://u:p@db.example:5432/db?ssl=true"))

    def test_max_connections_default_and_override(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(rag_db.MAX_CONNECTIONS_ENV, None)
            self.assertEqual(rag_db.max_connections(), 10)
        with mock.patch.dict(os.environ, {rag_db.MAX_CONNECTIONS_ENV: "4"}):
            self.assertEqual(rag_db.max_connections(), 4)
        with mock.patch.dict(os.environ, {rag_db.MAX_CONNECTIONS_ENV: "many"}):
            self.assertEqual(rag_db.max_connections(), 10)

    def test_describe_hides_credentials(self) -> None:
        text = rag_db.describe("postgresql://portgres:s3cret@127.0.0.1:5433/portgres")
        self.assertEqual(text, "127.0.0.1:5433/portgres")
        self.assertNotIn("s3cret", text)


class PoolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self) -> None:
        await rag_db.close_pool()

    async def test_unset_url_means_no_pool_and_fallback_health(self) -> None:
        with mock.patch.dict(os.environ, {rag_db.DATABASE_URL_ENV: ""}):
            self.assertIsNone(await rag_db.get_pool())
            self.assertEqual((await rag_db.health())["configured"], False)

    async def test_pool_is_shared_and_gets_rag_settings(self) -> None:
        created = []

        async def fake_create_pool(dsn, **kwargs):
            created.append(kwargs)
            return mock.AsyncMock()

        env = {rag_db.DATABASE_URL_ENV: "postgresql://u:p@127.0.0.1:5433/db", rag_db.MAX_CONNECTIONS_ENV: "",
               rag_db.STATEMENT_TIMEOUT_ENV: ""}
        with mock.patch.dict(os.environ, env), mock.patch.object(rag_db.asyncpg, "create_pool", fake_create_pool):
            first = await rag_db.get_pool()
            self.assertIs(await rag_db.get_pool(), first)
        self.assertEqual(len(created), 1)
        self.assertIs(created[0]["ssl"], False)
        self.assertEqual(created[0]["max_size"], 10)
        self.assertEqual(created[0]["server_settings"]["statement_timeout"], "30000")

    async def test_health_reports_vector_and_chunks(self) -> None:
        pool = mock.AsyncMock()
        pool.fetchrow.return_value = {"vector": "0.8.0", "vector_schema": "extensions", "chunks": 1234}
        with mock.patch.dict(os.environ, {rag_db.DATABASE_URL_ENV: "postgresql://u:p@127.0.0.1:5433/db"}), \
                mock.patch.object(rag_db, "get_pool", mock.AsyncMock(return_value=pool)):
            state = await rag_db.health()
        self.assertEqual(state, {"configured": True, "ok": True, "vector": True, "vector_version": "0.8.0",
                                 "vector_schema": "extensions", "chunks": 1234})

    async def test_default_subject_is_history_and_cached(self) -> None:
        rag_db._subject_ids.clear()
        db = mock.Mock()
        db.fetchval = mock.AsyncMock(return_value="hist-id")
        self.assertEqual(await rag_db.subject_id_for(db), "hist-id")
        self.assertEqual(await rag_db.subject_id_for(db), "hist-id")
        db.fetchval.assert_awaited_once()
        self.assertEqual(db.fetchval.call_args.args[1], "history")
        rag_db._subject_ids.clear()

    async def test_health_never_raises(self) -> None:
        with mock.patch.dict(os.environ, {rag_db.DATABASE_URL_ENV: "postgresql://u:p@127.0.0.1:5433/db"}), \
                mock.patch.object(rag_db, "get_pool", mock.AsyncMock(side_effect=ConnectionRefusedError())):
            state = await rag_db.health()
        self.assertEqual((state["ok"], state["error"]), (False, "ConnectionRefusedError"))


if __name__ == "__main__":
    unittest.main()
