"""Giữ tiến trình resume độc lập với phiên PTY; không đổi runner hoặc budget."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_new(path, value):
    with Path(path).open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True)
    parser.add_argument('--receipt-root', required=True)
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[1]
    suite = Path(args.output).resolve()
    receipt_root = Path(args.receipt_root).resolve()
    receipt_root.mkdir(parents=False, exist_ok=False)
    bootstrap = project / 'scripts/resume_source_contracts_preloaded_v1.py'
    expected = '4b4f0f898aa5729ba09f138b3a92bc266a739f83c17e903ce8260d79506b3152'
    if sha(bootstrap) != expected:
        raise ValueError('PINNED_RESUME_BOOTSTRAP_DRIFT')
    states = sorted((suite / 'transport/states').glob('state_*.json'))
    state_path = states[-1]
    state = json.loads(state_path.read_text(encoding='utf-8'))['state']
    terminals = {p.relative_to(suite).as_posix(): sha(p)
                 for p in (suite / 'transport/records').glob('*/terminal.json')}
    incomplete = [p.parent.name for p in (suite / 'transport/records').glob('*/attempt_01_started.json')
                  if not (p.parent / 'terminal.json').exists()]
    write_new(receipt_root / 'resume_receipt.json', {
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'suite': str(suite), 'bootstrap_sha256': expected,
        'supervisor_sha256': sha(__file__),
        'latest_state': str(state_path), 'latest_state_sha256': sha(state_path),
        'original_deadline_epoch': state['deadline_epoch'],
        'preexisting_terminals': terminals,
        'incomplete_record_ids': incomplete,
        'incomplete_policy': 'KEEP_INTERRUPTED_INFLIGHT_WITHOUT_REQUERY',
        'guard_policy_modified': False, 'request_bodies_modified': False,
        'Gold_content_reads': 0, 'new_budget_or_deadline': False,
    })
    with (receipt_root / 'stdout.log').open('xb') as stdout, (receipt_root / 'stderr.log').open('xb') as stderr:
        completed = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(bootstrap), '--output', str(suite)],
            cwd=project, stdout=stdout, stderr=stderr, check=False)
    preserved = all((suite / name).is_file() and sha(suite / name) == digest
                    for name, digest in terminals.items())
    write_new(receipt_root / 'exit_receipt.json', {
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'returncode': completed.returncode,
        'preexisting_provider_terminals_byte_exact': preserved,
        'preexisting_provider_terminal_count': len(terminals),
        'joint_lock_exists': (suite / 'prediction_lock.json').is_file(),
        'stdout_sha256': sha(receipt_root / 'stdout.log'),
        'stderr_sha256': sha(receipt_root / 'stderr.log'),
        'Gold_content_reads': 0,
    })
    return completed.returncode if preserved else 2


if __name__ == '__main__':
    raise SystemExit(main())
