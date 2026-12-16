"""Append-only lab artifacts and saved, hash-verified parser boundaries."""

from pathlib import Path
import hashlib
import json
import os
import sys

from .models import Fact

ROOT = Path(__file__).resolve().parents[2]


def audit_path(path, dir_fd=None):
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    target = Path(path)
    if target.is_absolute() or dir_fd in (None, -1):
        return target
    if type(dir_fd) is not int or dir_fd < 0 or os.name != "posix":
        raise PermissionError("unsupported relative audit file descriptor")
    try:
        directory = Path(os.readlink(f"/proc/self/fd/{dir_fd}"))
    except OSError as error:
        raise PermissionError("unresolved audit file descriptor") from error
    if not directory.is_absolute():
        raise PermissionError("noncanonical audit file descriptor")
    return directory / target


def digest(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_jsonl(path):
    with Path(path).open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")


def write_jsonl(path, rows):
    with Path(path).open("x", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")


def load_facts(path):
    return [Fact.from_dict(row) for row in read_jsonl(path)]


def resolve_sources(project_root, dataset):
    project_root = Path(project_root).resolve()
    registration = read_json(ROOT / "configs/datasets.json")
    if dataset not in registration["datasets"]:
        raise ValueError("unregistered development dataset")
    config = registration["datasets"][dataset]
    source_root = project_root / config["source_root"]
    registry_root = source_root / "phase8/source_registry"
    sources = {"tables": source_root / "output/tables_reconstructed.json",
               "registry": registry_root / "source_registry.jsonl",
               "manifest": registry_root / "document_manifest.json"}
    manifest = read_json(sources["manifest"])
    expected = manifest["pdf"]["sha256"]
    candidates = list(source_root.glob("*.pdf")) + list((source_root / "input").glob("*.pdf"))
    matched = [path for path in candidates if digest(path) == expected]
    if not matched:
        raise ValueError("canonical PDF missing or SHA-256 drift")
    sources["pdf"] = sorted(matched)[0]
    doc_id = manifest["source_document_id"]
    if doc_id != "doc_" + expected[:24]:
        raise ValueError("source_document_id/PDF mismatch")
    return {"config": config, "manifest": manifest, "sources": sources,
            "source_hashes": {name: digest(path) for name, path in sources.items()},
            "source_document_id": doc_id}


class DevelopmentAccessGuard:
    def __init__(self, project_root, allowed_sources, gold_path=None):
        self.project = Path(project_root).resolve()
        self.own = (self.project / "finagent_v1_1").resolve()
        self.allowed = {str(Path(p).resolve()) for p in allowed_sources}
        self.gold = str(Path(gold_path).resolve()) if gold_path else None
        self.predictions_locked = False
        self.events = []
        self.gold_reads_before_lock = 0
        registration = self.own / "datasets/unseen/fpt_registration.json"
        self.reserved = set()
        if registration.exists():
            record = read_json(registration)
            reserved_path = record["input_pdf"].replace("\\", "/")
            if os.name == "posix" and len(reserved_path) > 2 and reserved_path[1:3] == ":/":
                reserved_path = "/mnt/" + reserved_path[0].lower() + reserved_path[2:]
            self.reserved.add(str(Path(reserved_path).resolve()))

    def check(self, path, writing=False):
        try:
            if isinstance(path, bytes):
                path = os.fsdecode(path)
            resolved = Path(path).resolve()
        except (TypeError, ValueError):
            return
        value = str(resolved)
        if value in self.reserved:
            raise PermissionError("reserved unseen PDF cannot be opened in development")
        if writing and value in self.allowed:
            raise PermissionError("registered source is read-only")
        if not resolved.is_relative_to(self.project):
            return
        if not writing and value == self.gold and not self.predictions_locked:
            self.gold_reads_before_lock += 1
            raise PermissionError("Gold read before prediction lock")
        if writing:
            if not resolved.is_relative_to(self.own):
                raise PermissionError("v1/original artifacts are read-only")
        elif not resolved.is_relative_to(self.own) and value not in self.allowed:
            if value == self.gold and self.predictions_locked:
                pass
            else:
                if value == self.gold:
                    self.gold_reads_before_lock += 1
                raise PermissionError("unregistered source or Gold read before prediction lock")
        self.events.append({"path": value, "access": "write" if writing else "read",
                            "predictions_locked": self.predictions_locked})

    def install(self):
        def audit(event, args):
            if event == "open" and args and not isinstance(args[0], int):
                mode = args[1]
                flags = args[2] if len(args) > 2 else 0
                import os
                writing = any(c in str(mode or "") for c in "wax+") or bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))
                self.check(args[0], writing)
            elif event in {"os.remove", "os.rmdir", "os.mkdir"}:
                index = 2 if event == "os.mkdir" else 1
                directory = args[index] if len(args) > index else None
                self.check(audit_path(args[0], directory), True)
            elif event == "os.rename":
                for index in (0, 1):
                    directory = args[index + 2] if len(args) > index + 2 else None
                    self.check(audit_path(args[index], directory), True)
            elif event == "os.link":
                self.check(audit_path(args[0], args[2] if len(args) > 2 else None), False)
                self.check(audit_path(args[1], args[3] if len(args) > 3 else None), True)
            elif event == "os.symlink":
                self.check(audit_path(args[1], args[2] if len(args) > 2 else None), True)
        sys.addaudithook(audit)


def verify_v1_integrity(project_root):
    base = Path(project_root) / "finagent_final"
    registry = read_json(base / "FINAL_RUN_MANIFEST.json")
    manifest = read_json(base / "FINAL_PIPELINE_MANIFEST.json")
    failures = []
    for item in registry["artifacts"]:
        path = base / item["path"]
        if digest(path) != item["sha256"] or path.stat().st_size != item["size_bytes"]:
            failures.append(item["path"])
    for name, expected in manifest["package_hashes"].items():
        if digest(base / name) != expected:
            failures.append(name)
    if failures:
        raise ValueError("Frozen v1 drift: " + ", ".join(failures))
    return {"passed": True, "run_artifacts": len(registry["artifacts"]),
            "scientific_pins": len(manifest["package_hashes"]),
            "manifest_sha256": digest(base / "FINAL_PIPELINE_MANIFEST.json")}
