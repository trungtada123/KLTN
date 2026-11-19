"""Fresh SSI-session evidence excludes replayed and off-session frames."""

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path

import pytest

path = Path(__file__).resolve().parents[3] / "scripts/qa/measure_live_market.py"
spec = importlib.util.spec_from_file_location("live_market_measurement", path)
measurement = importlib.util.module_from_spec(spec)
spec.loader.exec_module(measurement)


@pytest.mark.parametrize("stamp,age,expected", [
    ("2026-11-17T09:00:00+07:00", 1, True),
    ("2026-11-17T11:30:00+07:00", 1, True),
    ("2026-11-17T13:00:00+07:00", 1, True),
    ("2026-11-17T15:15:00+07:00", 1, True),
    ("2026-11-17T08:59:00+07:00", 1, False),
    ("2026-11-17T11:31:00+07:00", 1, False),
    ("2026-11-17T15:16:00+07:00", 1, False),
    ("2026-11-14T10:00:00+07:00", 1, False),
    ("2026-11-17T10:00:00+07:00", 120, False),
    ("2026-11-17T10:00:00+07:00", 86400, False),
    ("2026-11-17T10:00:00+07:00", -6, False),
])
def test_live_evidence_requires_fresh_in_session_timestamp(stamp, age, expected):
    event = datetime.fromisoformat(stamp)
    assert measurement.is_fresh_session_trade(event, event+timedelta(seconds=age)) is expected
