"""Check the Compose release transaction independently of container start time."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import compose_release as compose
import pytest
import release_transition as gate


def fake_compose(tmp_path, monkeypatch):
    options = SimpleNamespace(
        repo=tmp_path, state_dir=tmp_path / "selection", url="http://127.0.0.1:18000/api/v1",
        smoke_case=tmp_path / "cases.json", project_name="financial-staging",
        env_file=tmp_path / ".env.stack",
    )
    options.smoke_case.touch()
    options.env_file.touch()
    flow = compose.ComposeRelease(options)
    flow.state.mkdir(parents=True)
    a = {"serving": {"release_id": "a"}}
    b = {"serving": {"release_id": "b"}}
    flow.configure = Mock(side_effect=lambda release: release["serving"]["release_id"])
    flow.switch = Mock()
    flow.mounts_match = Mock(return_value=True)
    monkeypatch.setattr(compose, "selected_releases", lambda root: {
        "active": a, "previous": None, "serving_receipt": {"keep": True},
    })
    monkeypatch.setattr(compose, "release_at", lambda path: b)
    monkeypatch.setattr(compose, "document_pins", lambda release: {"pdf": "same"})
    monkeypatch.setattr(compose, "read_catalog", lambda url: {"candidate_live": False})
    monkeypatch.setattr(compose, "catalog_matches", lambda body, release: body["candidate_live"])
    monkeypatch.setattr(compose, "record_selection", Mock())
    monkeypatch.setattr(compose, "wait_for_catalog", Mock())
    return flow, a, b


def test_compose_checks_live_candidate_even_if_already_mounted(tmp_path, monkeypatch):
    flow, a, b = fake_compose(tmp_path, monkeypatch)
    monkeypatch.setattr(compose, "read_catalog", lambda url: {"candidate_live": True})
    receipt = {"status": "serving_confirmed"}
    smoke = Mock(return_value=receipt)
    monkeypatch.setattr(compose, "confirm_release", smoke)
    flow.transition("activate", Path("release.json"))
    flow.switch.assert_not_called()
    smoke.assert_called_once_with(b, flow.base_url, flow.case)
    compose.record_selection.assert_called_once_with(flow.state / compose.ACTIVE, b, a, receipt)


def test_compose_restores_previous_mount_on_failure(tmp_path, monkeypatch):
    flow, a, _ = fake_compose(tmp_path, monkeypatch)
    monkeypatch.setattr(compose, "confirm_release", Mock(side_effect=ValueError("wrong bbox")))
    with pytest.raises(RuntimeError, match="restored the active mounts"):
        flow.transition("activate", Path("release.json"))
    assert [call.args[0] for call in flow.switch.call_args_list] == ["b", "a"]
    compose.record_selection.assert_not_called()
    compose.wait_for_catalog.assert_called_once_with(a, flow.base_url, allow_cold=True)


def test_confirmation_rejects_api_restart_during_smoke(monkeypatch, tmp_path):
    expected = {"serving_sha256": "expected"}
    monkeypatch.setattr(gate, "serving_identity", lambda release: expected)
    monkeypatch.setattr(gate, "wait_for_catalog", lambda *args, **kwargs: {
        "catalog_release": {**expected, "serving_instance": "before"},
    })
    monkeypatch.setattr(gate, "catalog_matches", lambda *args: True)
    monkeypatch.setattr(gate, "read_catalog", lambda url: {
        "catalog_release": {**expected, "serving_instance": "after"},
        "worker_startup": "ready",
    })
    monkeypatch.setattr(gate, "run_release_smoke", lambda *args, **kwargs: {
        "status": "passed", "serving_sha256": "expected",
    })
    with pytest.raises(RuntimeError, match="changed during"):
        gate.confirm_release({}, "http://127.0.0.1:18000/api/v1", tmp_path / "cases.json")
