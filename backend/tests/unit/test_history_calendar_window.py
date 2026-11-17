import pytest
from app.contexts.query.application.query_plan import QueryPlan
from app.contexts.query.infrastructure.query_interpreter import _bind_history_calendar_window


@pytest.mark.parametrize(
    "unit,count,end,start",
    [
        ("years", 1, "2026-11-15", "2025-11-16"),
        ("months", 1, "2024-03-31", "2024-03-01"),
        ("years", 1, "2024-02-29", "2023-03-01"),
        ("quarters", 1, "2026-05-31", "2026-03-01"),
        ("weeks", 2, "2026-11-15", "2026-11-02"),
    ],
)
def test_history_calendar_window_has_inclusive_bounds(unit, count, end, start):
    plan = QueryPlan.model_validate({
        "action": "execute", "original_question": "Lịch sử giá FPT",
        "tasks": [{
            "task_id": "history", "service": "market", "operation": "history",
            "interpreted_question": "Lịch sử giá FPT", "metrics": ["price_bars.close"],
            "time_scope": {"kind": "rolling", "unit": unit, "count": count, "end": end},
        }],
    })
    actual = _bind_history_calendar_window(plan, {}).tasks[0].time_scope
    assert actual.kind == "date_range"
    assert actual.start.isoformat() == start
    assert actual.end.isoformat() == end
