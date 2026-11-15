"""Exercise stop isolation with disposable processes, never the running API/DB."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import manage
from launch import linux_artifacts


@unittest.skipUnless(sys.platform == "linux", "Lifecycle ownership uses Linux /proc")
class StopGroupChecks(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="kltn-r2-lifecycle-")
        self.root = Path(self.temporary.name)
        self.processes = []

    def tearDown(self):
        for process, pid, ticks in self.processes:
            info = manage.process_info(pid)
            # Only a process created by this test with the same identity/group.
            if info and info["start_ticks"] == ticks and info["pgid"] == pid and info["session"] == pid:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        self.temporary.cleanup()

    def spawn(self, name):
        repo, runtime = self.root / name, self.root / (name + "-runtime")
        (repo / "backend").mkdir(parents=True)
        runtime.mkdir()
        ready = runtime / "child-ready.json"
        child_code = (
            "import os,signal,time,json; from pathlib import Path; "
            "signal.signal(signal.SIGTERM,signal.SIG_IGN); "
            f"Path({str(ready)!r}).write_text(json.dumps({{'pid':os.getpid()}})); "
            "time.sleep(60)"
        )
        (runtime / "launch.py").write_text(
            "import subprocess,sys,time\n"
            f"subprocess.Popen([sys.executable,'-c',{child_code!r}])\n"
            "time.sleep(60)\n"
        )
        parent = subprocess.Popen([sys.executable, str(runtime / "launch.py"), "serve"],
                                  cwd=repo / "backend", start_new_session=True,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ticks = manage.start_ticks(parent.pid)
        self.processes.append((parent, parent.pid, ticks))
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            if parent.poll() is not None:
                self.fail("Disposable parent exited before child became ready")
            time.sleep(0.02)
        self.assertTrue(ready.exists())
        child = json.loads(ready.read_text())["pid"]
        return repo, runtime, parent, child, {"pid": parent.pid, "start_ticks": ticks}

    def test_kills_term_ignoring_worker_even_after_leader_exits(self):
        repo, runtime, parent, child, record = self.spawn("owned")
        self.assertTrue(manage.owned(record, repo, runtime))
        child_ticks = manage.start_ticks(child)
        manage.stop_owned(record, repo, runtime, grace_seconds=0.15, kill_seconds=2)
        parent.wait(timeout=2)
        self.assertEqual(manage.live_group(parent.pid), {})
        info = manage.process_info(child)
        self.assertTrue(info is None or info["state"] in {"Z", "X"})
        if info:
            self.assertEqual(info["start_ticks"], child_ticks)

    def test_stale_pid_identity_does_not_signal_live_processes(self):
        repo, runtime, parent, child, record = self.spawn("stale")
        record["start_ticks"] = "not-the-created-process"
        with self.assertRaises(RuntimeError):
            manage.stop_owned(record, repo, runtime, grace_seconds=0.05, kill_seconds=1)
        self.assertIsNone(parent.poll())
        self.assertNotIn(manage.process_info(child)["state"], {"Z", "X"})

    def test_other_process_group_survives(self):
        repo, runtime, parent, child, record = self.spawn("target")
        other_repo, other_runtime, other, other_child, other_record = self.spawn("unrelated")
        manage.stop_owned(record, repo, runtime, grace_seconds=0.1, kill_seconds=2)
        parent.wait(timeout=2)
        self.assertEqual(manage.live_group(parent.pid), {})
        self.assertTrue(manage.owned(other_record, other_repo, other_runtime))
        self.assertIsNone(other.poll())
        self.assertNotIn(manage.process_info(other_child)["state"], {"Z", "X"})
        manage.stop_owned(other_record, other_repo, other_runtime, grace_seconds=0.1, kill_seconds=2)
        other.wait(timeout=2)


class ArtifactPathChecks(unittest.TestCase):
    def test_same_distro_is_translated(self):
        self.assertEqual(linux_artifacts(r"\\wsl.localhost\FinAgentFinalV1\var\tmp\news", "FinAgentFinalV1"), "/var/tmp/news")
        self.assertEqual(linux_artifacts(r"D:\KLTN\data\news", "FinAgentFinalV1"), "/mnt/d/KLTN/data/news")

    def test_other_distro_and_unknown_unc_are_rejected(self):
        with self.assertRaises(ValueError):
            linux_artifacts(r"\\wsl.localhost\OtherDistro\var\tmp\news", "FinAgentFinalV1")
        with self.assertRaises(ValueError):
            linux_artifacts(r"\\fileserver\shared\news", "FinAgentFinalV1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
