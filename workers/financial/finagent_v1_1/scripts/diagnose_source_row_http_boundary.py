"""Probe request preparation with the HTTP adapter blocked before any network."""

import argparse
import importlib
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_source_row_verbalization as runner


class NoNetworkProbe(BaseException):
    pass


def run(output):
    output = Path(output).resolve()
    runner.require(output.parent == runner.OWN / "runs" and not output.exists(), "new diagnostic output")
    output.mkdir()
    backend = runner.load_locked_backend()
    pins = runner.merge_pins(backend["inputs"], backend["implementation_pins"], runner.implementation_pins())
    pins[str(Path(__file__).resolve())] = runner.digest(__file__)
    requests = importlib.import_module("requests")
    guard = runner.GenerationGuard(runner.OWN.parent, pins, output,
        read_roots=[Path(sys.prefix), Path(sys.base_prefix), runner.OWN / ".venv", backend["frozen_root"] / ".venv"])
    original = requests.adapters.HTTPAdapter.send
    def stop(*args, **kwargs):
        raise NoNetworkProbe()
    requests.adapters.HTTPAdapter.send = stop
    guard.install()
    guard.active_http = True
    result = {"classification": "DIAGNOSTIC_ONLY_NO_NETWORK_NO_SECRET_NO_MODEL",
        "gold_content_reads": 0, "model_calls": 0, "network_calls": 0}
    try:
        requests.get("https://generativelanguage.googleapis.com/v1beta/models",
            params={"pageSize": 1000}, timeout=120)
    except NoNetworkProbe:
        result["status"] = "REQUEST_PREPARATION_REACHED_DISABLED_HTTP_ADAPTER"
    except Exception as error:
        result.update(status="REQUEST_PREPARATION_FAILED", error_type=type(error).__name__)
    finally:
        guard.active_http = guard.active = False
        requests.adapters.HTTPAdapter.send = original
    result.update(denied_events=guard.denied, network_events=guard.network_events,
        python_runtime_root=str(Path(sys.base_prefix).resolve()))
    runner.write_json(output / "diagnostic.json", result)
    print(__import__("json").dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    run(parser.parse_args().output)
