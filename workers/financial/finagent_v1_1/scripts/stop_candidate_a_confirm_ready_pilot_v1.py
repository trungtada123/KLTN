"""Inspect or gracefully stop only the exact registered local pilot command.

Standard library only. No port-based killing, WSL shutdown, model loading or API
calls. Linux pidfds bind signaling to the verified process rather than a PID
that could have been reused between inspection and the signal.
"""
from __future__ import annotations

import argparse
import ctypes
import errno
import json
import os
from pathlib import Path
import select
import signal
import sys
import time


ROOT = Path('/mnt/d/experiments/finagent_v1_1')
EXPECTED_ARGV = [str(ROOT / '.venv/bin/python'), '-B', '-m', 'finagent_pilot_confirm_ready',
                 '--config', str(ROOT / 'configs/pilot_a_confirm_ready.local.json'), '--local-demo']


def safe_pidfd_open(pid):
    if hasattr(os, 'pidfd_open'):
        return os.pidfd_open(pid, 0)
    library = ctypes.CDLL(None, use_errno=True)
    function = getattr(library, 'pidfd_open', None)
    if function is None:
        raise RuntimeError('Safe libc pidfd_open unavailable; no process signaled')
    function.argtypes, function.restype = [ctypes.c_int, ctypes.c_uint], ctypes.c_int
    result = function(pid, 0)
    if result < 0:
        code = ctypes.get_errno()
        if code == errno.ESRCH:
            raise ProcessLookupError(code, os.strerror(code))
        raise OSError(code, os.strerror(code))
    return result


def safe_pidfd_signal(descriptor, signum):
    if hasattr(signal, 'pidfd_send_signal'):
        return signal.pidfd_send_signal(descriptor, signum, None, 0)
    library = ctypes.CDLL(None, use_errno=True)
    function = getattr(library, 'pidfd_send_signal', None)
    if function is None:
        raise RuntimeError('Safe libc pidfd_send_signal unavailable; no process signaled')
    function.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint]
    function.restype = ctypes.c_int
    if function(descriptor, signum, None, 0) < 0:
        code = ctypes.get_errno()
        if code == errno.ESRCH:
            raise ProcessLookupError(code, os.strerror(code))
        raise OSError(code, os.strerror(code))


def identity(pid):
    """Return the exact argv, executable and kernel process birth identifier."""
    proc = Path('/proc') / str(pid)
    raw = (proc / 'cmdline').read_bytes()
    argv = [os.fsdecode(part) for part in raw.rstrip(b'\0').split(b'\0')] if raw else []
    if argv != EXPECTED_ARGV:
        return None
    if (proc / 'exe').resolve(strict=True) != (ROOT / '.venv/bin/python').resolve(strict=True):
        return None
    # A process name in parentheses may contain spaces or parentheses. Fields
    # following its final ')' start with field 3; field 22 is the start tick.
    stat = (proc / 'stat').read_text(encoding='utf8')
    tail = stat[stat.rfind(')') + 2:].split()
    if len(tail) < 20:
        return None
    return {'pid': pid, 'start_ticks': tail[19], 'argv': argv}


def candidates():
    matches = []
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            observed = identity(int(proc.name))
        except (OSError, ValueError):
            continue
        if observed is not None:
            matches.append(observed)
    return sorted(matches, key=lambda row: row['pid'])


def inspect_or_stop(*, stop=False, wait_seconds=30):
    if not sys.platform.startswith('linux') or not Path('/proc').is_dir():
        raise RuntimeError('Run this helper only inside the FinAgentFinalV1 WSL distribution')
    if Path(__file__).resolve().parents[1] != ROOT:
        raise RuntimeError('Pilot helper workspace differs from the registered workspace')
    matches = candidates()
    result = {'mode': 'CANDIDATE_A_LOCAL_PILOT_DRAFT',
              'status': 'MATCHES_ONLY' if matches else 'ALREADY_STOPPED',
              'dry_run': not stop, 'matched_pids': [row['pid'] for row in matches],
              'expected_argv': EXPECTED_ARGV, 'other_processes_signaled': False}
    if not stop or not matches:
        return result, 0

    handles = []
    try:
        # Pin and revalidate every candidate before the first signal. A process
        # that disappears or changes identity is skipped; it is never replaced
        # by a newly discovered process during this stop operation.
        for observed in matches:
            try:
                descriptor = safe_pidfd_open(observed['pid'])
            except ProcessLookupError:
                continue
            try:
                current = identity(observed['pid'])
            except (OSError, ValueError):
                current = None
            if current != observed:
                os.close(descriptor)
                continue
            handles.append((descriptor, observed))

        signaled = []
        for descriptor, observed in handles:
            try:
                safe_pidfd_signal(descriptor, signal.SIGTERM)
            except ProcessLookupError:
                continue
            signaled.append(observed['pid'])
        result['signaled_pids'] = signaled
        pending = {descriptor: observed['pid'] for descriptor, observed in handles}
        deadline = time.monotonic() + wait_seconds
        while pending:
            remaining = max(0.0, deadline - time.monotonic())
            ready, _, _ = select.select(list(pending), [], [], remaining)
            for descriptor in ready:
                pending.pop(descriptor, None)
            if not ready or time.monotonic() >= deadline:
                break
        result['still_exiting_pids'] = list(pending.values())
        result['status'] = 'STOP_REQUESTED_STILL_EXITING' if pending else 'STOPPED'
        result['force_kill_used'] = False
        return result, 2 if pending else 0
    finally:
        for descriptor, _ in handles:
            os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stop', action='store_true', help='send SIGTERM after exact identity checks')
    parser.add_argument('--legacy', action='store_true', help='explicitly target the registered old pilot during migration')
    parser.add_argument('--wait-seconds', type=int, default=30, choices=range(0, 61))
    args = parser.parse_args()
    if args.legacy:
        global EXPECTED_ARGV
        EXPECTED_ARGV = [str(ROOT / '.venv/bin/python'), '-B', '-m', 'finagent_pilot',
                         '--config', str(ROOT / 'configs/pilot_a.local.json'), '--local-demo']
    try:
        result, code = inspect_or_stop(stop=args.stop, wait_seconds=args.wait_seconds)
    except (OSError, RuntimeError, ValueError) as exc:
        print(json.dumps({'status': 'STOP_FAILED', 'error': str(exc),
                          'force_kill_used': False, 'other_processes_signaled': False}))
        return 1
    print(json.dumps(result))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
