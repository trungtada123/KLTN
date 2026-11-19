"""Setup must preserve private configuration and provision only a fresh checkout."""

import importlib.util
import json
from pathlib import Path


def module():
    path = Path(__file__).resolve().parents[3] / "scripts/market-etl/setup.py"
    spec = importlib.util.spec_from_file_location("market_setup", path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def test_existing_configuration_is_preserved_without_database_provisioning(tmp_path, monkeypatch):
    setup = module()
    config = tmp_path / "scripts/financial-r2/local/machine.json"
    config.parent.mkdir(parents=True)
    venv = tmp_path / "backend-venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text("home = dedicated-test\n")
    text = json.dumps(
        {"distro": "Ubuntu", "host_python": str(venv / "bin/python"), "home": "/private/runtime"}
    )
    config.write_text(text)
    env = tmp_path / ".env"
    env.write_text("DATABASE_URL=private-existing-value\n")
    calls = []
    monkeypatch.setattr(setup, "run", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(setup.shutil, "which", lambda name: "/usr/bin/uv")
    setup.setup(tmp_path, "Ubuntu")
    assert config.read_text() == text
    assert env.read_text() == "DATABASE_URL=private-existing-value\n"
    assert len(calls) == 1 and calls[0][0][1] == "sync"
    assert Path(calls[0][1]["env"]["UV_PROJECT_ENVIRONMENT"]) == venv


def test_fresh_setup_creates_dedicated_live_config_and_keeps_password_out_of_args(
    tmp_path, monkeypatch, capsys
):
    setup = module()
    (tmp_path / ".env.example").write_text(
        "DATABASE_URL=example\nMARKET_DATA_MODE=fixture\nSSI_LIVE_ENABLED=false\n"
    )
    calls = []
    monkeypatch.setattr(setup, "run", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(setup.shutil, "which", lambda name: "/usr/bin/uv")
    monkeypatch.setattr(setup.secrets, "token_hex", lambda n: "private-generated-password")
    setup.setup(tmp_path, "Ubuntu")
    content = (tmp_path / ".env").read_text()
    assert "MARKET_DATA_MODE=live" in content and "SSI_LIVE_ENABLED=true" in content
    assert "private-generated-password" in content
    assert (tmp_path / ".runtime/managed-postgres.json").exists()
    assert all("private-generated-password" not in str(args) for args, _ in calls)
    assert "private-generated-password" not in capsys.readouterr().out
