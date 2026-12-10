"""Check the Compose release transaction independently of container start time."""

import json
from hashlib import sha256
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
    flow.configure = Mock(side_effect=lambda release: compose.ReleaseMounts(
        {"BCTC_RELEASE_DIR": release["serving"]["release_id"]}, ["api"],
    ))
    flow.switch = Mock()
    flow.mounts_match = Mock(return_value=True)
    flow.running_api_cache = Mock(return_value=None)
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
    assert [call.args[0].env["BCTC_RELEASE_DIR"] for call in flow.switch.call_args_list] == ["b", "a"]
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


@pytest.mark.parametrize("mode", ["activate", "rollback"])
@pytest.mark.parametrize("cache_state", ["valid", "missing", "corrupt", "legacy"])
def test_switch_requires_both_releases_in_the_api_cache(tmp_path, monkeypatch, mode, cache_state):
    flow, a, b = fake_compose(tmp_path, monkeypatch)
    cache = tmp_path / "actual-api-cache"
    cache.mkdir()
    wrong_cache = tmp_path / "wrong-cache"
    wrong_cache.mkdir()
    monkeypatch.setenv("BCTC_PDF_CACHE_DIR", str(wrong_cache))
    retained, introduced = b"%PDF-a", b"%PDF-b"
    retained_sha, introduced_sha = [sha256(body).hexdigest() for body in (retained, introduced)]
    monkeypatch.setattr(compose, "document_pins", lambda release: (
        {"retained": retained_sha} if release is a
        else {"retained": retained_sha, "introduced": introduced_sha}
    ))
    current, target = (a, b) if mode == "activate" else (b, a)
    monkeypatch.setattr(compose, "selected_releases", lambda root: {
        "active": current, "previous": None if mode == "activate" else a,
        "serving_receipt": {"keep": True},
    })
    monkeypatch.setattr(compose, "validate_release", lambda release, *args, **kwargs: release)
    compose_config = {
        "api": {
            "environment": {compose.PDF_CACHE: "/verified"},
            "volumes": [{
                "type": "bind", "source": str(cache), "read_only": True, "target": "/verified",
            }],
        },
        "financial-minio": {},
    } if cache_state != "legacy" else {"api": {}}
    flow.configure = Mock(side_effect=lambda release: compose.ReleaseMounts(
        {"BCTC_RELEASE_DIR": release["serving"]["release_id"]}, ["api"],
        compose.configured_cache(compose_config),
    ))
    (cache / f"{retained_sha}.pdf").write_bytes(retained)
    (wrong_cache / f"{introduced_sha}.pdf").write_bytes(introduced)
    if cache_state == "corrupt":
        (cache / f"{introduced_sha}.pdf").write_bytes(b"%PDF-wrong")
    elif cache_state == "valid":
        (cache / f"{introduced_sha}.pdf").write_bytes(introduced)
    active = flow.state / compose.ACTIVE
    original = {"active": current, "previous": a if mode == "rollback" else None}
    active.write_text(json.dumps(original), encoding="utf-8")
    original_bytes = active.read_bytes()
    smoke = Mock(return_value={"status": "serving_confirmed"})
    monkeypatch.setattr(compose, "confirm_release", smoke)
    if cache_state in {"missing", "corrupt"}:
        with pytest.raises(ValueError, match="hydrate-cache") as error:
            flow.transition(mode, Path("release.json") if mode == "activate" else None)
        assert str(cache / f"{introduced_sha}.pdf") in str(error.value)
        assert "introduced" in str(error.value)
        assert ("missing" if cache_state == "missing" else "SHA-256 mismatch") in str(error.value)
        flow.switch.assert_not_called()
        smoke.assert_not_called()
        compose.record_selection.assert_not_called()
        assert active.read_bytes() == original_bytes
    else:
        flow.transition(mode, Path("release.json") if mode == "activate" else None)
        flow.switch.assert_called_once()
        smoke.assert_called_once_with(target, flow.base_url, flow.case)
        compose.record_selection.assert_called_once_with(active, target, current, smoke.return_value)


def test_minio_requires_a_read_only_api_cache_mount(tmp_path):
    services = {
        "api": {
            "environment": {compose.PDF_CACHE: "/verified"},
            "volumes": [{"type": "bind", "source": str(tmp_path), "target": "/verified"}],
        },
        "financial-minio": {},
    }
    with pytest.raises(ValueError, match="bind-mount"):
        compose.configured_cache(services)


@pytest.mark.parametrize(
    ("mode", "signal", "missing_role", "message"),
    [
        ("rollback", "running", "both", "destination would omit"),
        ("rollback", "current_descriptor", "both", "destination would omit"),
        ("activate", "desired_descriptor", "both", "destination would omit"),
        ("rollback", "running", "recovery", "recovery would omit"),
        ("activate", "running", None, "destination must retain"),
    ],
)
def test_switch_rejects_config_that_drops_a_required_cache(
    tmp_path, monkeypatch, mode, signal, missing_role, message,
):
    flow, a, b = fake_compose(tmp_path, monkeypatch)
    current, desired = (b, a) if mode == "rollback" else (a, b)
    cache = ("/verified", tmp_path / "cache")
    if signal == "running":
        flow.running_api_cache.return_value = cache
    elif signal == "current_descriptor":
        current["pdf_storage"] = {"backend": "minio"}
    else:
        desired["pdf_storage"] = {"backend": "minio"}

    def launch(release):
        key = release["serving"]["release_id"]
        role = "recovery" if release is current else "destination"
        mount = None if missing_role in {"both", role} else cache
        if missing_role is None and role == "destination":
            mount = ("/verified", tmp_path / "another-cache")
        return compose.ReleaseMounts({"BCTC_RELEASE_DIR": str(tmp_path / key)}, ["api"], mount)

    flow.configure = Mock(side_effect=launch)
    original = {"active": current, "previous": desired if mode == "rollback" else None}
    active = flow.state / compose.ACTIVE
    active.write_text(json.dumps(original), encoding="utf-8")
    original_bytes = active.read_bytes()
    monkeypatch.setattr(compose, "selected_releases", lambda root: original)
    monkeypatch.setattr(compose, "validate_release", lambda release, *args, **kwargs: release)
    monkeypatch.setattr(compose, "confirm_release", Mock())
    with pytest.raises(ValueError, match=message):
        flow.transition(mode, Path("release.json") if mode == "activate" else None)
    flow.switch.assert_not_called()
    compose.confirm_release.assert_not_called()
    compose.record_selection.assert_not_called()
    assert active.read_bytes() == original_bytes


@pytest.mark.parametrize("state", ["mounted", "legacy", "writable", "missing-setting", "stopped"])
def test_running_api_cache_reads_live_environment_and_mounts(tmp_path, monkeypatch, state):
    flow, _, _ = fake_compose(tmp_path, monkeypatch)
    launch = compose.ReleaseMounts({"BCTC_RELEASE_DIR": str(tmp_path / "release")}, ["api"])
    target = compose.PDF_CACHE_TARGET if state == "missing-setting" else "/custom-cache"
    source = tmp_path / "cache"
    env = [] if state in {"legacy", "missing-setting"} else [f"{compose.PDF_CACHE}={target}"]
    mounts = [] if state == "legacy" else [
        {"Destination": target, "Source": str(source), "Type": "bind", "RW": state == "writable"},
    ]
    inspect = json.dumps(mounts) + "\n" + json.dumps(env)
    command = Mock(side_effect=[b"" if state == "stopped" else b"api-id", inspect.encode()])
    monkeypatch.setattr(compose.subprocess, "check_output", command)
    if state in {"writable", "missing-setting"}:
        with pytest.raises(ValueError, match="running API must bind-mount"):
            compose.ComposeRelease.running_api_cache(flow, launch)
    else:
        result = compose.ComposeRelease.running_api_cache(flow, launch)
        assert result == ((target, source.resolve()) if state == "mounted" else None)
    assert command.call_args_list[0].args[0][-5:] == ["ps", "--status", "running", "-q", "api"]
    assert command.call_count == (1 if state == "stopped" else 2)


def test_running_api_mount_check_rejects_wrong_cache(tmp_path, monkeypatch):
    flow, _, _ = fake_compose(tmp_path, monkeypatch)
    cache, other = tmp_path / "expected", tmp_path / "other"
    launch = compose.ReleaseMounts(
        {"BCTC_RELEASE_DIR": str(tmp_path / "release")}, ["api"], ("/verified", cache),
    )
    mounts = [
        {"Destination": compose.TARGET, "Source": launch.env["BCTC_RELEASE_DIR"],
         "Type": "bind", "RW": False},
        {"Destination": "/verified", "Source": str(other), "Type": "bind", "RW": False},
    ]
    monkeypatch.setattr(compose.subprocess, "check_output", lambda command, **kwargs: (
        json.dumps(mounts).encode() if command[1] == "inspect" else b"container"
    ))
    assert not compose.ComposeRelease.mounts_match(flow, launch)
    mounts[1]["Source"] = str(cache)
    assert compose.ComposeRelease.mounts_match(flow, launch)


def test_record_selection_replaces_the_existing_receipt(tmp_path, monkeypatch):
    active = tmp_path / compose.ACTIVE
    a, b = {"release_id": "a"}, {"release_id": "b"}
    monkeypatch.setattr(gate, "serving_identity", lambda release: release)
    for current, previous in ((a, None), (b, a)):
        receipt = {"status": "serving_confirmed", "identity": current, "smoke": {"status": "passed"}}
        gate.record_selection(active, current, previous, receipt)
    assert compose.read_json(active) == {"active": b, "previous": a, "serving_receipt": receipt}
    assert list(tmp_path.iterdir()) == [active]
