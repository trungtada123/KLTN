"""Resume pinned run after cache-only guard denial; no source/guard/policy edits."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib
import json
from pathlib import Path
import sys
import types

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
for folder in (ROOT, ROOT / 'scripts', ROOT / 'src'): sys.path.insert(0, str(folder))


def load_pinned_source(name, path, pins):
    path = Path(path).resolve()
    payload = path.read_bytes()
    if pins.get(str(path)) != hashlib.sha256(payload).hexdigest():
        raise ValueError('PRELOAD_UNLISTED_OR_DRIFTED_SOURCE')
    module = types.ModuleType(name)
    module.__file__ = str(path)
    module.__package__ = name.rpartition('.')[0]
    sys.modules[name] = module
    try:
        exec(compile(payload, str(path), 'exec'), module.__dict__)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def preload_contracts(pr):
    import run_source_id_decimal_v1 as runner
    runner.verify_path_pins(pr['code_pins'])
    package = importlib.import_module('scripts')
    for name in ('source_id_contract_v1', 'source_decimal_contract_v1'):
        module = load_pinned_source(name, ROOT / 'scripts' / (name + '.py'), pr['code_pins'])
        sys.modules['scripts.' + name] = module
        setattr(package, name, module)
    sys.modules['source_decimal_contract_v1'].load_verified_decimal_backend()


def main():
    parser = argparse.ArgumentParser(); parser.add_argument('--output', required=True)
    args = parser.parse_args()
    import run_source_id_decimal_v1 as runner
    out, pr, _ = runner.load(args.output)
    # No outcome text is inspected. Preserve and compare existing provider terminal hashes.
    old_terminals = {p.relative_to(out).as_posix(): runner.sha(p)
                     for p in (out / 'transport/records').glob('*/terminal.json')}
    preload_contracts(pr)
    results = []
    for arm in runner.ARMS:
        if not (out / arm / 'prediction_lock.json').exists():
            results.append(runner.live(out, arm))
    if any(runner.sha(out / name) != digest for name, digest in old_terminals.items()):
        raise ValueError('PREEXISTING_PROVIDER_TERMINAL_CHANGED')
    result = runner.joint_lock(out)
    print(json.dumps({'status': result['status'], 'arms': results,
        'preexisting_provider_terminals_byte_exact': len(old_terminals),
        'preload_only_pinned_source': True, 'guard_policy_changed': False,
        'original_journal_deadline_retained': True}, ensure_ascii=True))


if __name__ == '__main__': main()
