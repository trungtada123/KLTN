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
from types import SimpleNamespace
from unittest.mock import patch

import manage
from bootstrap import config, digest
from launch import linux_artifacts
from releases import (
    ACTIVE,
    MANIFEST,
    catalog_matches,
    selected_releases,
    validate_release,
    write_json,
)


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


class PortChecks(unittest.TestCase):
    def test_legacy_machine_configuration_keeps_default_ports(self):
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            self.write_machine(runtime)
            settings = config(runtime)
        self.assertEqual((settings["frontend_port"], settings["backend_port"]), (5173, 8000))

    def test_distinct_integration_ports_and_invalid_aliases(self):
        with tempfile.TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            self.write_machine(runtime, frontend_port=15173, backend_port=18000)
            settings = config(runtime)
            self.assertEqual((settings["frontend_port"], settings["backend_port"]), (15173, 18000))
            self.write_machine(runtime, frontend_port=15173, backend_port=15173)
            with self.assertRaisesRegex(ValueError, "must be different"):
                config(runtime)

    def write_machine(self, runtime, **ports):
        machine = runtime / "local/machine.json"
        machine.parent.mkdir(exist_ok=True)
        write_json(machine, {"distro": "Ubuntu", "host_python": sys.executable,
                             "home": str(runtime), **ports})


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="kltn-r2-releases-")
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.state = self.home / "state"
        self.state.mkdir()
        self.config = {"home": self.home, "backend_port": 18000}
        self.smoke = self.home / "smoke.json"
        self.smoke.touch()

    def confirm(self, release, *_):
        return {"status": "serving_confirmed", "identity": manage.serving_identity(release),
                "smoke": {"status": "passed"}}

    def selected_pair(self):
        return {key: value for key, value in selected_releases(self.home).items()
                if key != "serving_receipt"}

    def make_release(self, name, *, include=None):
        bundle = self.home / name
        manifest = bundle / MANIFEST
        manifest.parent.mkdir(parents=True)
        client = bundle / "integration/client.py"
        client.parent.mkdir()
        client.touch()
        pdf = bundle / "assets/pdfs/report.pdf"
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(b"%PDF-" + name.encode())
        documents = {name: {"document_id": name, "pdf_sha256": digest(pdf)}}
        indexed = {name: {"sha256": digest(pdf), "pdf": "assets/pdfs/report.pdf"}}
        if include:
            base = Path(include["bundle"])
            base_docs = json.loads((base / MANIFEST).read_text())["documents"]
            documents.update(base_docs)
            for prior, data in json.loads(Path(include["exact_index"]).read_text())["documents"].items():
                previous = f"assets/pdfs/{prior}.pdf"
                (bundle / previous).write_bytes((base / data["pdf"]).read_bytes())
                indexed[prior] = {**data, "pdf": previous}
        write_json(manifest, {"documents": documents})
        index = self.home / f"{name}.json"
        write_json(index, {"source_manifest_sha256": digest(manifest), "documents": indexed})
        return {"bundle": str(bundle), "exact_index": str(index), "source_manifest_sha256": digest(manifest),
                "exact_index_sha256": digest(index)}

    def test_release_requires_all_pdf_pins_and_main_catalog_agreement(self):
        release = self.make_release("candidate")
        self.assertEqual(validate_release(release, self.home, verify_pdfs=True), release)
        pdf = Path(release["bundle"]) / "assets/pdfs/report.pdf"
        catalog = {"catalog_release": release, "documents": [{"document_id": "candidate", "sha256": digest(pdf)}]}
        self.assertTrue(catalog_matches(catalog, release))
        self.assertFalse(catalog_matches({**catalog, "documents": []}, release))
        pdf.write_bytes(b"%PDF-wrong")
        with self.assertRaisesRegex(ValueError, "PDF differs"):
            validate_release(release, self.home, verify_pdfs=True)

    def test_main_catalog_needs_a_ready_worker_for_a_new_release(self):
        release = self.make_release("candidate")
        pdf = Path(release["bundle"]) / "assets/pdfs/report.pdf"
        catalog = {"catalog_release": release, "worker_startup": "warming",
                   "documents": [{"document_id": "candidate", "sha256": digest(pdf)}]}
        with patch.object(manage.urllib.request, "urlopen") as urlopen, patch.object(
            manage.json, "load", return_value=catalog,
        ):
            self.assertFalse(manage.http_catalog(release, ready=True, port=18000))
            self.assertEqual(urlopen.call_args.args[0].full_url,
                             "http://127.0.0.1:18000/api/v1/financial-reports")
            catalog["worker_startup"] = "unavailable"
            with self.assertRaisesRegex(RuntimeError, "worker could not load"):
                manage.http_catalog(release, ready=True)
            catalog["worker_startup"] = "ready"
            self.assertTrue(manage.http_catalog(release, ready=True))

    def test_activation_failed_http_gate_restores_previous_selection(self):
        prior = self.make_release("prior")
        candidate = self.make_release("candidate", include=prior)
        previous = self.make_release("previous")
        write_json(self.state / ACTIVE, {"active": prior, "previous": previous})
        descriptor = self.home / "candidate-release.json"
        write_json(descriptor, candidate)
        args = SimpleNamespace(mode="activate", release=descriptor, smoke_case=self.smoke)
        with patch.object(manage, "preflight"), patch.object(manage, "stop_owned") as stop, patch.object(
            manage, "start_backend", side_effect=[RuntimeError("wrong catalog"), None],
        ) as start, patch.object(manage, "wait_for_catalog"), self.assertRaisesRegex(
            RuntimeError, "previous selection retained",
        ):
            manage.change_release(args, self.config, self.home, self.home, {"financial": True}, True)
        self.assertEqual(stop.call_count, 1)
        self.assertEqual(start.call_args_list[0].args[-1], candidate)
        self.assertEqual(start.call_args_list[1].kwargs["release"], prior)
        self.assertEqual(selected_releases(self.home), {"active": prior, "previous": previous})

    def test_activation_and_rollback_preserve_the_pair(self):
        first = self.make_release("first")
        second = self.make_release("second", include=first)
        write_json(self.state / ACTIVE, {"active": first, "previous": None})
        descriptor = self.home / "second-release.json"
        write_json(descriptor, second)
        with patch.object(manage, "preflight"), patch.object(
            manage, "confirm_release", side_effect=self.confirm,
        ), patch.object(manage, "start_backend") as start:
            manage.change_release(SimpleNamespace(mode="activate", release=descriptor,
                                                  smoke_case=self.smoke),
                                  self.config, self.home, self.home, {}, False)
            self.assertEqual(self.selected_pair(), {"active": second, "previous": first})
            # Corruption of the active pair cannot prevent validation of the rollback pair.
            Path(second["exact_index"]).write_text("{}")
            manage.change_release(SimpleNamespace(mode="rollback", smoke_case=self.smoke), self.config,
                                  self.home, self.home, {}, False)
            self.assertEqual(self.selected_pair(), {"active": first, "previous": second})
        self.assertEqual([call.args[-1] for call in start.call_args_list], [second, first])

    def test_unrelated_candidate_does_not_stop_existing_service(self):
        prior = self.make_release("prior")
        write_json(self.state / ACTIVE, {"active": prior, "previous": None})
        descriptor = self.home / "unrelated-release.json"
        write_json(descriptor, self.make_release("unrelated"))
        with patch.object(manage, "stop_owned") as stop, self.assertRaisesRegex(RuntimeError, "Candidate omits"):
            manage.change_release(SimpleNamespace(mode="activate", release=descriptor),
                                  self.config, self.home, self.home, {"financial": True}, True)
        stop.assert_not_called()

    def test_ready_candidate_is_committed_after_interruption_without_another_restart(self):
        prior = self.make_release("prior")
        candidate = self.make_release("candidate", include=prior)
        write_json(self.state / ACTIVE, {"active": prior, "previous": None})
        descriptor = self.home / "candidate-release.json"
        write_json(descriptor, candidate)
        with patch.object(manage, "default_release", return_value=prior), patch.object(
            manage, "http_catalog", return_value=True,
        ) as serving, patch.object(
            manage, "confirm_release", side_effect=self.confirm,
        ) as confirm, patch.object(manage, "stop_owned") as stop:
            manage.change_release(SimpleNamespace(mode="activate", release=descriptor,
                                                  smoke_case=self.smoke),
                                  self.config, self.home, self.home,
                                  {"financial": True}, True)
        serving.assert_called_once_with(candidate, port=18000)
        confirm.assert_called_once_with(candidate, "http://127.0.0.1:18000/api/v1", self.smoke)
        stop.assert_not_called()
        self.assertEqual(self.selected_pair(), {"active": candidate, "previous": prior})


if __name__ == "__main__":
    unittest.main(verbosity=2)
