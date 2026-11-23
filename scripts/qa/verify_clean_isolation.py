"""Check the clean installation did not reuse the original venv, DB or private config."""

import json
from pathlib import Path

from dotenv import dotenv_values

repo = Path(__file__).resolve().parents[2]
output = repo / "artifacts/qa/etl-handoff"
stage = json.loads((output / "staging.json").read_text(encoding="utf-8"))
target = Path(stage["checkout"]).resolve()
assert target.is_relative_to((repo / ".runtime").resolve())
original_machine = json.loads(
    (repo / "scripts/financial-r2/local/machine.json").read_text(encoding="utf-8-sig")
)
clean_machine = json.loads(
    (target / "scripts/financial-r2/local/machine.json").read_text(encoding="utf-8-sig")
)
original = dotenv_values(repo / ".env", interpolate=False)
clean = dotenv_values(target / ".env", interpolate=False)
result = {
    "different_backend_venv": original_machine["host_python"]
    != clean_machine["host_python"],
    "different_runtime_home": original_machine["home"] != clean_machine["home"],
    "different_database": original["DATABASE_URL"] != clean["DATABASE_URL"],
    "different_frontend_dependency_tree": (repo / "node_modules").resolve()
    != (target / "node_modules").resolve(),
    "financial_assets_not_required": not clean_machine.get("assets_release"),
    "gemini_credentials_not_copied": not clean.get("GEMINI_API_KEY")
    and clean.get("LLM_ENABLED") == "false",
    "managed_database_provisioned": (
        target / ".runtime/managed-postgres.json"
    ).is_file(),
    "OS_and_package_cache_shared": True,
}
assert all(result.values())
(output / "clean-isolation.json").write_text(
    json.dumps(result, indent=2), encoding="utf-8"
)
print(json.dumps(result))
