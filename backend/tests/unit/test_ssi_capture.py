from __future__ import annotations

import json

from app.contexts.portfolio.infrastructure import ssi_capture


def test_redact_removes_nested_credentials() -> None:
    payload = {
        "data": {"accountNo": "S1", "cash": 10},
        "accessToken": "secret-token",
        "nested": [{"apiSecret": "secret", "otp": "123456"}],
    }
    safe = ssi_capture.redact(payload)
    assert safe["data"]["cash"] == 10
    assert safe["accessToken"] == "[REDACTED]"
    assert safe["nested"][0]["apiSecret"] == "[REDACTED]"
    assert safe["nested"][0]["otp"] == "[REDACTED]"


def test_capture_round_trip_and_compare(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SSI_CAPTURE_DIR", str(tmp_path))
    first = ssi_capture.write_capture(
        account_no="S1",
        requested_account="S1",
        responses={"accountBalance": {"cash": 10, "apiKey": "hidden"}},
    )
    second = ssi_capture.write_capture(
        account_no="S1",
        requested_account="S1",
        responses={"accountBalance": {"cash": 20, "apiKey": "hidden"}},
    )
    loaded = ssi_capture.read_capture(first["capture_id"])
    assert loaded["responses"]["accountBalance"]["apiKey"] == "[REDACTED]"
    assert len(ssi_capture.list_captures()) == 2
    diff = ssi_capture.compare_captures(first["capture_id"], second["capture_id"])
    assert diff["changed"]["accountBalance"]["left"]["cash"] == 10
    assert diff["changed"]["accountBalance"]["right"]["cash"] == 20


def test_capture_id_rejects_path_traversal(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SSI_CAPTURE_DIR", str(tmp_path))
    try:
        ssi_capture.read_capture("../secrets")
    except ValueError as exc:
        assert "invalid capture id" in str(exc)
    else:
        raise AssertionError("path traversal must be rejected")
