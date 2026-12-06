from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.api.v1 import market_full


class StatusDB:
    def __init__(self, heartbeat):
        self.record = SimpleNamespace(heartbeat_at=heartbeat, data={"phase": "running"})
        self.dialect = SimpleNamespace(name="postgresql")

    def get(self, model, key):
        return self.record

    def get_bind(self):
        return SimpleNamespace(dialect=self.dialect)

    def scalar(self, statement, params):
        return True


@pytest.mark.parametrize("age,expected", [(0, True), (29, True), (30, False), (-120, False)])
def test_runtime_worker_requires_heartbeat_inside_nonfuture_freshness_window(
    monkeypatch, age, expected,
):
    now = datetime(2026, 12, 6, 8, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(market_full, "datetime", Clock)
    monkeypatch.setattr(
        market_full,
        "get_settings",
        lambda: SimpleNamespace(market_auto_enabled=True, market_data_mode="live"),
    )
    status = market_full.read_market_status(StatusDB(now - timedelta(seconds=age)))
    assert status["heartbeat_age_seconds"] == round(age, 1)
    assert status["worker_running"] is expected
