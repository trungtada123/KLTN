from uuid import uuid4


class QueryService:
    """Deterministic vertical slice used before provider integrations exist."""

    def answer(self, request: object) -> dict[str, object]:
        question = request.question  # type: ignore[attr-defined]
        snapshot_id = request.dataset_snapshot_id or "fixture-core-v0"  # type: ignore[attr-defined]
        return {
            "trace_id": f"tr_{uuid4().hex[:12]}",
            "status": "success",
            "answer": f"Fixture mode: received '{question}'. Domain agents are being wired.",
            "claims": [],
            "warnings": ["fixture_mode", "no_provider_called"],
            "dataset_snapshot_id": snapshot_id,
        }
