"""Continue registered B epochs only after a confirmed live child's clean exit.

Windows process handles, exit codes and durable audit receipts are authoritative.
This controller never reads answers/Gold or changes generation/runtime policy.
"""
import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/m2_source_decimal_20261101_a'
OUT = ROOT / 'runs/m1_m2_20261031_a/m2_generation_audit/b_supervision_20261101_a'

def require(ok, message):
    if not ok:
        raise RuntimeError('M2_B_SUPERVISION: ' + message)

def emit(event, **fields):
    row = {'event': event, 'at': datetime.now(timezone.utc).isoformat(), **fields}
    print(json.dumps(row), flush=True)
    with (OUT / 'events.jsonl').open('a', encoding='utf8') as stream:
        stream.write(json.dumps(row) + '\n')
        stream.flush()

def wait_pid(pid):
    require(sys.platform == 'win32' and pid > 0, 'Windows live process required')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x100000 | 0x1000, False, pid)
    require(bool(handle), 'cannot claim a missing/unobservable process is live')
    try:
        code = wintypes.DWORD()
        require(kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259,
                'expected process is not currently live')
        emit('CONFIRMED_LIVE_EXISTING_PROCESS', pid=pid)
        while True:
            status = kernel.WaitForSingleObject(handle, 30000)
            if status == 0:
                require(kernel.GetExitCodeProcess(handle, ctypes.byref(code)), 'cannot read child exit code')
                emit('EXISTING_PROCESS_EXITED', pid=pid, exit_code=code.value)
                require(code.value == 0, 'prior process did not exit cleanly; no automatic requery')
                return
            require(status == 258, 'process observation failed; no restart')
    finally:
        kernel.CloseHandle(handle)

def assert_closed_audits():
    sys.path[:0] = [str(ROOT), str(ROOT / 'scripts'), str(ROOT / 'src')]
    from m2_source_decimal_audit_v1 import verify_journal
    receipts = sorted((RUN / 'access_logs').glob('*.json'))
    journals = sorted((RUN / 'access_journals').glob('*.jsonl'))
    require(bool(receipts) and len(receipts) == len(journals), 'unclosed/missing invocation audit; stop')
    seen = set()
    for path in receipts:
        r = json.loads(path.read_text(encoding='utf8'))
        require(r.get('error') is None, 'previous invocation error; stop for reconciliation')
        journal = (RUN / r['journal_path']).resolve()
        require(journal.is_relative_to(RUN) and journal not in seen, 'invalid audit identity')
        seen.add(journal)
        verify_journal(journal, r)
    require(seen == {p.resolve() for p in journals}, 'orphan access journal; stop')

def checkpoints():
    # Count immutable filenames only: no answer contents, Gold or evaluation.
    return len(list((RUN / 'checkpoints').glob('*.json')))

def call(args, name):
    with (OUT / name).open('x', encoding='utf8') as log:
        child = subprocess.Popen([sys.executable, '-X', 'utf8', '-B', *args], cwd=ROOT,
                                 stdout=log, stderr=subprocess.STDOUT)
        emit('STARTED_REGISTERED_COMMAND', pid=child.pid, script=args[0], log=name)
        rc = child.wait()
    emit('REGISTERED_COMMAND_EXITED', exit_code=rc, log=name, checkpoints=checkpoints())
    require(rc == 0, 'registered command stopped; preserve state, no automatic retry')

def main(pid):
    require(not OUT.exists(), 'append-only supervision directory')
    require(not (RUN / 'prediction_lock.json').exists(), 'B already locked; no generation')
    OUT.mkdir()
    registration = {'created_at': datetime.now(timezone.utc).isoformat(), 'existing_process_pid': pid,
        'controller_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'only_registered_commands': True, 'max_additional_epoch_commands': 3,
        'generation_registration_sha256': hashlib.sha256((RUN / 'registration_lock.json').read_bytes()).hexdigest(),
        'B_already_started_before_controller': True, 'controller_changes_scientific_policy': False,
        'reads_answer_or_Gold_contents': False, 'FPT_opened': False, 'human_acceptance': False}
    (OUT / 'registration.json').write_text(json.dumps(registration, indent=2) + '\n', encoding='utf8')
    wait_pid(pid)
    assert_closed_audits()
    for i in range(1, 4):
        before = checkpoints()
        if before == 150:
            break
        require(before < 150, 'too many checkpoints')
        call(['scripts/run_m2_source_decimal_v1.py', '--output', str(RUN), '--live', '--limit', '50'], f'continuation_{i}.log')
        assert_closed_audits()
        require(checkpoints() > before, 'no generation progress; stop')
    require(checkpoints() == 150, 'not all150 completed; no lock or evaluation')
    call(['scripts/m2_source_decimal_finalizer_v1.py', '--output', str(RUN), '--joint-lock'], 'joint_lock.log')
    call(['scripts/m2_source_decimal_finalizer_v1.py', '--output', str(RUN), '--verify'], 'verify.log')
    emit('ALL150_LOCKED_NO_GOLD_REVIEW_BY_SUPERVISOR', checkpoints=150)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--wait-pid', type=int, required=True)
    main(parser.parse_args().wait_pid)
