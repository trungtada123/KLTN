"""Build private pool configuration; never log the serialized credentials."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from app.core.config import Settings


def pool_requested(settings: Settings) -> bool:
    return getattr(settings, "gemini_pool_enabled", False) and any(
        getattr(settings, f"gemini_pool_key_{i}").get_secret_value().strip() for i in range(1, 6)
    )


def pool_config(settings: Settings) -> str | None:
    if not pool_requested(settings):
        return None
    records = []
    limits = dict(
        rpm=settings.gemini_pool_requests_per_minute,
        rpd=settings.gemini_pool_requests_per_day,
        tpm=settings.gemini_pool_input_tokens_per_minute,
    )
    for index in range(1, 6):
        key = getattr(settings, f"gemini_pool_key_{index}").get_secret_value().strip()
        if key:
            records.append(
                dict(
                    alias=f"slot-{index}",
                    key=key,
                    project=getattr(settings, f"gemini_pool_project_{index}").strip(),
                    workloads=["main", "financial"],
                    **limits,
                )
            )
    # Opting in without filling a slot must not alter a working installation.
    if not records:
        return None
    if settings.gemini_pool_include_legacy:
        legacy = [
            (
                "legacy-main",
                settings.gemini_api_key.strip(),
                settings.gemini_pool_legacy_main_project.strip(),
                ["main"],
            ),
            (
                "legacy-financial",
                settings.financial_reports_gemini_api_key.get_secret_value().strip()
                or settings.gemini_api_key.strip(),
                settings.gemini_pool_legacy_financial_project.strip(),
                ["financial"],
            ),
        ]
        for alias, key, project, workloads in legacy:
            if not key:
                continue
            duplicate = next((r for r in records if r["key"] == key), None)
            if duplicate is not None:
                duplicate["workloads"] = sorted(set(duplicate["workloads"] + workloads))
                continue
            records.append(
                dict(alias=alias, key=key, project=project, workloads=workloads, **limits)
            )
    # Collapse explicitly repeated keys without letting inconsistent project
    # labels manufacture independent budgets for the same credential.
    unique = []
    for record in records:
        duplicate = next((r for r in unique if r["key"] == record["key"]), None)
        if duplicate is not None:
            if duplicate["project"] != record["project"]:
                raise ValueError("Repeated Gemini credential has inconsistent project labels")
            continue
        unique.append(record)
    return json.dumps(unique, separators=(",", ":"))


def pool_state_path(settings: Settings) -> Path:
    path = settings.gemini_pool_state_path.expanduser()
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[2] / path
    return path.resolve()


@lru_cache(maxsize=4)
def _pool(serialized: str, path: str):
    from app.core.gemini_pool import CredentialPool, parse_credentials

    return CredentialPool(parse_credentials(serialized), path)


def configured_pool(settings: Settings):
    config = pool_config(settings)
    return _pool(config, str(pool_state_path(settings))) if config else None


def worker_pool_environment(settings: Settings) -> dict[str, str]:
    config = pool_config(settings)
    if not config:
        return {}
    return {
        "FINAGENT_GEMINI_POOL_CONFIG": config,
        "FINAGENT_GEMINI_POOL_STATE": str(pool_state_path(settings)),
        "FINAGENT_GEMINI_POOL_MODULE": str(Path(__file__).with_name("gemini_pool.py")),
        "FINAGENT_GEMINI_POOL_TIMEOUT": str(settings.gemini_pool_request_timeout_seconds),
        "FINAGENT_GEMINI_POOL_SERVICE_MODE": "true",
    }
