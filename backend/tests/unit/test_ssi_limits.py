import sqlite3
import time
import unittest
from datetime import datetime

import httpx
from scripts.market_parquet.limits import VN, Gate, Pause, download, next_due, reset_delay


class Limits(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.executescript("CREATE TABLE guard(until REAL); INSERT INTO guard VALUES(0);")
        self.gate = Gate(self.db)

    def tearDown(self):
        self.db.close()

    async def fake(self, code, headers, body=None):
        def reply(request):
            return httpx.Response(code, headers=headers, json=body or {})

        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as c:
            return await self.gate.get(c, "https://localhost/")

    def delay(self):
        return self.db.execute("SELECT until FROM guard").fetchone()[0] - time.time()

    async def test_429_retry_after(self):
        with self.assertRaises(Pause):
            await self.fake(429, {"retry-after": "900"})
        self.assertGreater(self.delay(), 899)
        with self.assertRaises(Pause):
            await Gate(self.db).wait()

    async def test_reset_epoch(self):
        self.assertEqual(reset_delay({"x-ratelimit-reset": "1900000800000"}, 1900000000), 800)
        self.assertEqual(reset_delay({"x-ratelimit-reset": "1900000500"}, 1900000000), 500)

    async def test_reserve(self):
        await self.fake(200, {"x-ratelimit-limit": "20", "x-ratelimit-remaining": "8"})
        self.assertGreater(self.delay(), 64)

    async def test_no_headers(self):
        await self.fake(200, {})
        self.assertGreater(self.delay(), 9)

    async def test_weekend(self):
        friday = datetime(2026, 12, 11, 19, tzinfo=VN)
        self.assertEqual(
            datetime.fromtimestamp(next_due(friday), VN), datetime(2026, 12, 14, 18, 15, tzinfo=VN)
        )

    async def test_no_daily_file(self):
        def handler(req):
            return httpx.Response(400, json={"code": 400, "msg": "No data in requested range"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            self.assertIsNone(await download(c, self.gate, "AAA"))
            self.assertEqual(self.gate.count, 1)

    async def test_other_bad_request(self):
        def handler(req):
            return httpx.Response(400, json={"code": 400, "msg": "Invalid parameters"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            with self.assertRaises(httpx.HTTPStatusError):
                await download(c, self.gate, "AAA")

    async def test_foreign_link(self):
        def handler(req):
            return httpx.Response(
                200, json={"files": [{"dataLink": "https://invalid.example/api/v3/data/download"}]}
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            with self.assertRaises(ValueError):
                await download(c, self.gate, "AAA")
            self.assertEqual(self.gate.count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)


def test_no_credentials_sent_to_docker(monkeypatch):
    from types import SimpleNamespace

    from scripts.market_parquet import ingest

    monkeypatch.setenv("SSI_FCDATA_PRIVATE_KEY", "temporary-marker")
    monkeypatch.setenv("SSI_PARQUET_DSN", "temporary-marker")

    def check(cmd, **kwargs):
        assert "temporary-marker" not in kwargs["env"].values()
        assert kwargs["creationflags"] == getattr(ingest.subprocess, "CREATE_NO_WINDOW", 0)
        assert kwargs["check"] and kwargs["timeout"]
        return SimpleNamespace(stdout=b"ok")

    monkeypatch.setattr(ingest.subprocess, "run", check)
    assert ingest.docker("info") == "ok"


def test_quarantine_final_day_and_bad_hash(tmp_path, monkeypatch):
    from scripts.market_parquet import pipeline

    path = tmp_path / "test"
    path.write_bytes(b"invalid test payload")
    monkeypatch.setenv("SSI_PARQUET_IMAGE", "offline")
    assert pipeline.decode_file(path, "AAA", "0" * 64) == {"error": "hash"}
    monkeypatch.setattr(
        pipeline,
        "docker",
        lambda *a, **kw: '{"rows":["AAA\\t2026-01-01"],"excluded":[["2026-01-02","ohlc"]]}',
    )
    result = pipeline.decode_file(path, "AAA", pipeline.digest(path.read_bytes()))
    assert result["error"] == "unverified_last_session"
