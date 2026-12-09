"""Confirm what the running financial API serves before publishing its selection."""

from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from release_smoke import run_release_smoke
from releases import catalog_matches, serving_identity, write_json


def read_catalog(base_url: str) -> dict:
    url = urlsplit(base_url)
    if (
        url.scheme != "http"
        or url.hostname not in {"127.0.0.1", "::1", "localhost"}
        or url.username is not None
        or url.query
        or url.fragment
        or url.path.rstrip("/") != "/api/v1"
    ):
        raise ValueError("A release gate requires a loopback financial API")
    request = urllib.request.Request(
        base_url.rstrip("/") + "/financial-reports",
        headers={"X-Conversation-Key": uuid4().hex},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=4) as response:
        return json.load(response)


def wait_for_catalog(
    release: dict, base_url: str, *, timeout: float = 210, allow_cold: bool = False
) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            catalog = read_catalog(base_url)
        except OSError:
            pass
        else:
            if catalog_matches(catalog, release):
                status = catalog.get("worker_startup")
                if status == "ready" or (allow_cold and status == "cold"):
                    return catalog
                if status == "unavailable":
                    raise RuntimeError("Financial worker is unavailable for the requested release")
        time.sleep(0.5)
    raise RuntimeError("The financial API did not become ready with the exact release identity")


def confirm_release(
    release: dict, base_url: str, case_path: Path, *, conversation_key: str | None = None
) -> dict:
    before = wait_for_catalog(release, base_url, allow_cold=True)
    live = before["catalog_release"]
    expected = serving_identity(release)
    instance = live.get("serving_instance")
    if not isinstance(instance, str) or not instance or live.get("serving_sha256") != expected[
        "serving_sha256"
    ]:
        raise RuntimeError("Financial API cannot attest its live serving identity")
    smoke = run_release_smoke(
        release, base_url=base_url, case_path=case_path, conversation_key=conversation_key,
    )
    if smoke.get("status") != "passed" or smoke.get("serving_sha256") not in {
        None, expected["serving_sha256"],
    }:
        raise RuntimeError("Financial release smoke did not pass")
    after = read_catalog(base_url)
    if (
        not catalog_matches(after, release)
        or after.get("worker_startup") != "ready"
        or after.get("catalog_release", {}).get("serving_instance") != instance
    ):
        raise RuntimeError("Financial API changed during release smoke verification")
    return {
        "schema_version": 1,
        "status": "serving_confirmed",
        "identity": expected,
        "serving_instance": instance,
        "confirmed_at": datetime.now(timezone.utc).isoformat(),
        "document_count": len(after["documents"]),
        "smoke": smoke,
    }


def record_selection(path: Path, desired: dict, previous: dict | None, receipt: dict) -> None:
    # Persist the selection and its proof in a single atomic replace.
    if (
        receipt.get("status") != "serving_confirmed"
        or receipt.get("identity") != serving_identity(desired)
        or receipt.get("smoke", {}).get("status") != "passed"
    ):
        raise ValueError("Cannot record a selection without its verified serving receipt")
    write_json(path, {"active": desired, "previous": previous, "serving_receipt": receipt})
