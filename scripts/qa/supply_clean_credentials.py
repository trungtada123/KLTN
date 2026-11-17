"""Supply only the two user-provided SSI inputs to the isolated acceptance checkout."""

import json
import argparse
from pathlib import Path

from dotenv import dotenv_values

repo = Path(__file__).resolve().parents[2]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--staging",type=Path,default=Path("artifacts/qa/etl-handoff/staging.json"))
args = parser.parse_args()
receipt = (repo / args.staging).resolve()
assert receipt.is_relative_to((repo / "artifacts/qa").resolve())
staged = json.loads(receipt.read_text(encoding="utf-8"))
target = Path(staged["checkout"]).resolve()
assert target.is_relative_to((repo / ".runtime").resolve())
values = dotenv_values(repo / ".env", interpolate=False)
fields = ("SSI_FCDATA_API_KEY", "SSI_FCDATA_API_SECRET")
assert all(values.get(k) for k in fields), "Required SSI inputs are missing"
path = target / ".env"
lines = path.read_text(encoding="utf-8").splitlines()
for key in fields:
    matches = [i for i, line in enumerate(lines) if line.startswith(key + "=")]
    assert len(matches) == 1
    lines[matches[0]] = key + "=" + json.dumps(values[key])
path.write_text("\n".join(lines) + "\n", encoding="utf-8")
path.chmod(0o600)
(receipt.parent / "credential-inputs.json").write_text(
    json.dumps(
        {
            "supplied_fields": list(fields),
            "existing_database_config_preserved": True,
            "llm_or_financial_credentials_copied": False,
        },
        indent=2,
    )
)
print("Supplied the two SSI inputs; no other configuration or data was copied.")
