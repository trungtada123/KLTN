"""Switch only the financial release mounts in a named Docker Compose project."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from release_transition import (
    confirm_release,
    read_catalog,
    record_selection,
    wait_for_catalog,
)
from releases import (
    ACTIVE,
    catalog_matches,
    document_pins,
    read_json,
    selected_releases,
    validate_release,
)

from app.contexts.ingestion.infrastructure.financial_pdf_store import pdf_cache_problem


TARGET = "/srv/financial/release"
PDF_CACHE = "FINANCIAL_REPORTS_PDF_CACHE_DIR"


@dataclass(frozen=True)
class ReleaseMounts:
    env: dict[str, str]
    services: list[str]
    pdf_cache: tuple[str, Path] | None = None


def configured_cache(services: dict) -> tuple[str, Path] | None:
    api = services["api"]
    target = api.get("environment", {}).get(PDF_CACHE)
    if not target and "financial-minio" not in services:
        return None
    mounts = [mount for mount in api.get("volumes", []) if mount["target"] == target]
    if (
        not target or not target.startswith("/") or len(mounts) != 1
        or mounts[0].get("type") != "bind" or not mounts[0].get("read_only")
        or not mounts[0].get("source") or not Path(mounts[0]["source"]).is_absolute()
    ):
        raise ValueError(f"Compose API must bind-mount {PDF_CACHE} read-only on this host")
    return target, Path(mounts[0]["source"]).resolve()


def check_pdf_caches(
    current: dict, desired: dict, recovery: ReleaseMounts, destination: ReleaseMounts,
) -> None:
    caches = {launch.pdf_cache[1] for launch in (recovery, destination) if launch.pdf_cache}
    if not caches:
        return

    documents: dict[str, set[str]] = {}
    for release in (current, desired):
        for document_id, sha in document_pins(release).items():
            documents.setdefault(sha, set()).add(document_id)
    errors = []
    for cache in sorted(caches):
        for sha, ids in sorted(documents.items()):
            if problem := pdf_cache_problem(cache, sha):
                errors.append(f"  {cache / (sha + '.pdf')} ({', '.join(sorted(ids))}): {problem}")
    if errors:
        raise ValueError(
            "Financial release PDF cache verification failed. "
            "Use financial_pdf_minio hydrate-cache for both releases in the API cache:\n"
            + "\n".join(errors)
        )


def host_mount_path(source: str, expected: Path) -> Path:
    desktop = re.fullmatch(r"/run/desktop/mnt/host/([a-z])(/.*)", source)
    if desktop and os.name == "nt":
        source = f"{desktop[1]}:{desktop[2]}"
    elif desktop and expected.as_posix().startswith("/mnt/"):
        source = "/mnt/" + "".join(desktop.groups())
    return Path(source).resolve()


@contextmanager
def release_lock(path: Path):
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
            yield


def release_at(path: Path) -> dict:
    if path.name != "release.json":
        raise ValueError("A Compose release must be a directory containing release.json")
    release = validate_release(read_json(path), path.parent, verify_pdfs=True)
    if (
        Path(release["bundle"]) != path.parent / "bundle"
        or Path(release["exact_index"]) != path.parent / "exact-lookup.json"
    ):
        raise ValueError("A Compose release must contain bundle/ and exact-lookup.json")
    return release


class ComposeRelease:
    def __init__(self, config: argparse.Namespace):
        self.repo = config.repo.resolve(strict=True)
        self.home = config.state_dir.resolve()
        self.state = self.home / "state"
        self.base_url = config.url
        self.case = config.smoke_case.resolve(strict=True)
        self.command = [
            "docker", "compose", "--project-name", config.project_name,
            "--env-file", str(config.env_file.resolve(strict=True)),
        ]

    def configure(self, release: dict) -> ReleaseMounts:
        root = Path(release["bundle"]).parent
        env = {**os.environ, "BCTC_RELEASE_DIR": str(root)}
        resolved = subprocess.check_output(
            [*self.command, "config", "--format", "json"], cwd=self.repo, env=env, timeout=45,
        )
        services = json.loads(resolved)["services"]
        targets = []
        for service, definition in services.items():
            if service not in {"api", "admin-api", "financial-etl"}:
                continue
            mounts = [mount for mount in definition.get("volumes", []) if mount["target"] == TARGET]
            if not mounts and service != "api":
                continue
            if (
                len(mounts) != 1 or mounts[0].get("type") != "bind"
                or not mounts[0].get("read_only")
                or Path(mounts[0]["source"]).resolve() != root
            ):
                raise ValueError(f"Compose {service} must mount the pinned release read-only")
            targets.append(service)
        if "api" not in targets:
            raise ValueError("The financial Compose overlay must be enabled")
        return ReleaseMounts(env, targets, configured_cache(services))

    def switch(self, launch: ReleaseMounts) -> None:
        subprocess.run(
            [*self.command, "up", "-d", "--no-deps", "--force-recreate", *launch.services],
            cwd=self.repo, env=launch.env, check=True, timeout=240,
        )

    def mounts_match(self, launch: ReleaseMounts) -> bool:
        release_root = Path(launch.env["BCTC_RELEASE_DIR"]).resolve()
        for service in launch.services:
            containers = subprocess.check_output(
                [*self.command, "ps", "-q", service], cwd=self.repo, env=launch.env, timeout=20,
            ).decode().split()
            if len(containers) != 1:
                return False
            result = subprocess.check_output(
                ["docker", "inspect", "--format", "{{json .Mounts}}", containers[0]],
                cwd=self.repo, env=launch.env, timeout=20,
            )
            all_mounts = json.loads(result)
            expected = [(TARGET, release_root)]
            if service == "api" and launch.pdf_cache is not None:
                expected.append(launch.pdf_cache)
            for target, source in expected:
                mounts = [mount for mount in all_mounts if mount["Destination"] == target]
                if (
                    len(mounts) != 1 or mounts[0]["Type"] != "bind" or mounts[0]["RW"]
                    or host_mount_path(mounts[0]["Source"], source) != source
                ):
                    return False
        return True

    def transition(self, mode: str, descriptor: Path | None) -> None:
        pair = selected_releases(self.home)
        current = pair["active"]
        if mode == "confirm":
            desired = release_at(descriptor)
            if not self.mounts_match(self.configure(desired)):
                raise RuntimeError("The running Compose project does not mount this baseline")
            if current and current != desired:
                raise ValueError("Use activate or rollback to switch the selected release")
            receipt = confirm_release(desired, self.base_url, self.case)
            record_selection(self.state / ACTIVE, desired, pair["previous"], receipt)
            return
        if current is None:
            raise ValueError("Confirm the live baseline before switching a Compose release")
        if mode == "rollback":
            if pair["previous"] is None:
                raise ValueError("No previous Compose release has been selected")
            desired = validate_release(pair["previous"], self.home, verify_pdfs=True)
        else:
            desired = release_at(descriptor)
            if document_pins(current).items() - document_pins(desired).items():
                raise ValueError("Candidate changed or omitted an active PDF")
        destination = self.configure(desired)
        recovery = self.configure(current)
        # A failed preflight must leave both the API container and its receipt untouched.
        check_pdf_caches(current, desired, recovery, destination)
        try:
            try:
                matches = catalog_matches(read_catalog(self.base_url), desired) and (
                    self.mounts_match(destination)
                )
            except OSError:
                matches = False
            if not matches:
                self.switch(destination)
            receipt = confirm_release(desired, self.base_url, self.case)
            if not self.mounts_match(destination):
                raise RuntimeError("A Compose financial release mount changed during smoke")
            previous = pair["previous"] if desired == current else current
            record_selection(self.state / ACTIVE, desired, previous, receipt)
        except Exception as error:
            try:
                self.switch(recovery)
                wait_for_catalog(current, self.base_url, allow_cold=True)
                if not self.mounts_match(recovery):
                    raise RuntimeError("Compose did not restore every financial release mount")
            except Exception as restore_error:
                raise RuntimeError("Compose release failed and the old mounts could not be restored") from restore_error
            raise RuntimeError("Compose release failed; restored the active mounts and kept their receipt") from error


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("confirm", "activate", "rollback"))
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--project-name", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--smoke-case", type=Path, required=True)
    parser.add_argument("--release", type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", args.project_name):
        parser.error("Specify the existing Compose project name")
    if (args.mode != "rollback") != bool(args.release):
        parser.error("--release is required for confirm and activate only")
    manager = ComposeRelease(args)
    os.umask(0o077)
    manager.state.mkdir(parents=True, exist_ok=True)
    with release_lock(manager.state / "backend.lock"):
        manager.transition(args.mode, args.release.resolve(strict=True) if args.release else None)


if __name__ == "__main__":
    main()
