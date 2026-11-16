import json
import subprocess
import sys
from pathlib import Path

import pytest
from scripts import publish_financial_report as cli


@pytest.mark.parametrize("second_status", ["INDEX_READY", "BUILD_FAILED"])
def test_cuda_allocation_failure_reuses_pinned_ocr_in_fresh_cpu_staging(
    tmp_path, monkeypatch, capsys, second_status
):
    saved_ocr = tmp_path / "preparation" / "preparation_receipt.json"
    digest = "a" * 64
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    arguments = [
        "publish_financial_report", "--pdf-sha256", digest, "--resume-preparation", "--run-parser",
    ]
    for name in (
        "verified-manifest", "workspace-root", "artifact-root", "base-bundle",
        "releases-root", "research-python", "preparation-root",
    ):
        arguments.extend((f"--{name}", str(tmp_path / name)))
    monkeypatch.setattr(sys, "argv", arguments)
    stages = []
    attempts = []

    def publish(**options):
        staging = tmp_path / f"staging-{len(stages)}"
        stages.append(staging)
        index = options["build"](staging, tmp_path / "verified.pdf", digest, {})
        return {"status": "PUBLISHED", "index": index}

    def run(command, *, env, **options):
        request = json.loads(Path(command[-2]).read_bytes())
        attempts.append((request, env["CUDA_VISIBLE_DEVICES"]))
        if len(attempts) == 1:
            result = {
                "status": "BUILD_FAILED",
                "code": "EMBEDDING_CUDA_OUT_OF_MEMORY",
                "embedding_device": "cuda",
                "parser_calls_this_run": 1,
                "source_preparation_receipt": str(saved_ocr),
            }
        else:
            result = {
                "status": second_status, "embedding_device": "cpu", "parser_calls_this_run": 0,
                "parser_calls": 0,
            }
        Path(command[-1]).write_text(json.dumps(result), encoding="utf-8")
        return subprocess.CompletedProcess(command, int(result["status"] != "INDEX_READY"))

    monkeypatch.setattr(cli, "publish_report_version", publish)
    monkeypatch.setattr(cli.subprocess, "run", run)
    if second_status == "INDEX_READY":
        cli.main()
    else:
        with pytest.raises(SystemExit, match="1"):
            cli.main()

    [(first, gpu), (second, cpu)] = attempts
    assert gpu == "0" and cpu == "-1"
    assert first["staging"] != second["staging"]
    assert first["run_parser"] is True and "prepared_receipt" not in first
    assert second["run_parser"] is second["resume_preparation"] is False
    assert second["prepared_receipt"] == str(saved_ocr)
    result = json.loads(capsys.readouterr().out)
    assert result["parser_calls_this_run"] == 1
    assert (result.get("index") or result)["embedding_retry_from"] == "cuda"
    assert (result.get("index") or result)["parser_calls"] == 1
