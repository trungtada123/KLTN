"""Request-scoped public operation events, independent of the answer contract."""

from collections.abc import Callable
from contextvars import ContextVar

progress_sink: ContextVar[Callable[[dict], None] | None] = ContextVar(
    "query_progress_sink", default=None
)


def report_progress(
    stage: str,
    state: str,
    label: str,
    detail: str | None = None,
    *,
    agents: list[str] | None = None,
    counts: dict[str, int] | None = None,
) -> None:
    """Publish actual stage boundaries, never generated reasoning or credentials."""
    sink = progress_sink.get()
    if sink is None:
        return
    event: dict = {"stage": stage, "state": state, "label": label}
    if detail:
        event["detail"] = detail
    if agents is not None:
        event["agents"] = agents
    if counts is not None:
        event["counts"] = counts
    sink(event)
