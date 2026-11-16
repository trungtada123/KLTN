"""Standalone Telegram worker and token-safe offline configuration preflight."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging

from app.core.config import Settings
from app.integrations.telegram.security import valid_bot_token


def configuration_report(settings: Settings) -> dict[str, object]:
    from app.integrations.telegram.presentation import safe_web_base_url

    allowed = [
        item.strip() for item in settings.telegram_allowed_chat_ids.split(",") if item.strip()
    ]
    return {
        "enabled": settings.telegram_enabled,
        "token_configured": bool(settings.telegram_bot_token.strip()),
        "token_format_valid": valid_bot_token(settings.telegram_bot_token),
        "runtime_mode": settings.telegram_runtime_mode,
        "private_chats_only": True,
        "allowlist_valid": all(
            item.isascii() and item.isdigit() and int(item) > 0 for item in allowed
        ),
        "allowlist_count": len(allowed),
        "web_url_valid": bool(safe_web_base_url(settings.telegram_web_url)),
        "backend_port": settings.api_port,
        "concurrency": settings.telegram_concurrency,
        "queue_size": settings.telegram_queue_size,
        "state_path_configured": bool(settings.telegram_state_path.strip()),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Offline check; no Telegram requests")
    parser.add_argument(
        "--env-file", help="Explicit local environment file for a separate bot runtime"
    )
    args = parser.parse_args()
    try:
        settings = Settings(_env_file=args.env_file) if args.env_file else Settings()
        report = configuration_report(settings)
    except Exception as exc:
        print(json.dumps({"state": "invalid_configuration", "error_type": type(exc).__name__}))
        raise SystemExit(2) from None
    if args.check:
        print(json.dumps(report))
        return
    if not all(
        report[key]
        for key in (
            "enabled",
            "token_format_valid",
            "allowlist_valid",
            "web_url_valid",
            "state_path_configured",
        )
    ):
        print(json.dumps({"state": "configuration_required", **report}))
        raise SystemExit(2)
    if settings.telegram_runtime_mode != "worker":
        print(json.dumps({"state": "worker_mode_required"}))
        raise SystemExit(2)
    logging.basicConfig(level=logging.INFO)
    from app.integrations.telegram_bot import run_telegram_bot

    try:
        asyncio.run(run_telegram_bot(settings))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
