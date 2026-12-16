"""Stop only the birth-identified final pilot, then start the unchanged V10."""
import argparse
import json
import os
from pathlib import Path
import select
import signal
from run_pilot_input_repair import ROOT, RUN, read, require, restore_original
from stop_candidate_a_dialogue_pilot_v1 import safe_pidfd_open, safe_pidfd_signal

def main(stop=False):
    record = read(RUN / 'worker_identity.json')
    pid = record['pid']
    proc = Path('/proc') / str(pid)
    require(record['boot_id'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip(), 'ROLLBACK_BOOT_MISMATCH')
    descriptor = safe_pidfd_open(pid)
    try:
        argv = [os.fsdecode(part) for part in (proc / 'cmdline').read_bytes().rstrip(b'\0').split(b'\0')]
        ticks = (proc / 'stat').read_text().rsplit(')', 1)[1].split()[19]
        require(argv == record['argv'] and ticks == record['start_ticks'], 'ROLLBACK_IDENTITY_MISMATCH')
        result = {'status': 'EXACT_PROCESS_VERIFIED', 'pid': pid, 'dry_run': not stop, 'unrelated_processes_signaled': False}
        if stop:
            safe_pidfd_signal(descriptor, signal.SIGTERM)
            ready, _, _ = select.select([descriptor], [], [], 45)
            require(bool(ready), 'ROLLBACK_PROCESS_STILL_EXITING')
            restore_original()
            result['status'] = 'V10_ROLLBACK_LAUNCHED'
        print(json.dumps(result))
    finally:
        os.close(descriptor)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stop', action='store_true')
    args = parser.parse_args()
    main(args.stop)
