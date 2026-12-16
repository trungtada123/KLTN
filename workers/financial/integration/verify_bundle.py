"""Verify every packaged file without importing models or contacting a provider."""
import argparse
import hashlib
import json
from pathlib import Path
import re


def verify(root):
    root = Path(root).resolve()
    manifest = json.loads((root / 'BUNDLE_MANIFEST.json').read_text(encoding='utf8'))
    checked = 0
    errors = []
    for record in manifest['files']:
        path = (root / record['path']).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            errors.append(record['path'] + ':MISSING_OR_EXTERNAL')
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != record['sha256']:
            errors.append(record['path'] + ':HASH_MISMATCH')
        if path.name == '.env' or path.name in ('demo_access.json', 'access.json'):
            errors.append(record['path'] + ':PRIVATE_FILE')
        if path.suffix.lower() in ('.py', '.json', '.jsonl', '.ipynb', '.md', '.txt', '.js', '.yaml'):
            if re.search(rb'(?:AQ\.[A-Za-z0-9_-]{30,}|AIza[A-Za-z0-9_-]{25,})', path.read_bytes()):
                errors.append(record['path'] + ':POSSIBLE_PROVIDER_SECRET')
        checked += 1
    return {'status': 'PASS' if not errors else 'FAIL', 'files_checked': checked,
        'errors': errors, 'provider_calls': 0, 'model_loaded': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle-root', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    result = verify(args.bundle_root)
    print(json.dumps(result))
    raise SystemExit(0 if result['status'] == 'PASS' else 1)
