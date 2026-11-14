"""Print non-secret effective pool status without calling any provider."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from launch import configure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    args = parser.parse_args()
    configure(args.repo.resolve(), Path(__file__).resolve().parent, True)
    from app.core.config import Settings
    from app.core.gemini_pool_config import configured_pool

    settings = Settings()
    pool = configured_pool(settings)
    if pool is None:
        result = {
            "pool_active": False,
            "reason": "disabled_or_empty_slots",
            "existing_credentials_preserved": True,
        }
    else:
        result = {"pool_active": True, **pool.snapshot(), "provider_calls": 0}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - configuration errors must never echo secret values
        print(
            json.dumps(
                {
                    "pool_active": False,
                    "error": "Check pool configuration and local runtime paths",
                }
            )
        )
        raise SystemExit(1) from None
