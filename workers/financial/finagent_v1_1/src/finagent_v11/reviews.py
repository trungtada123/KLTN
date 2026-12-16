"""Append-only internal human review records, never an automatic release gate."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading
from uuid import uuid4


IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
DRAFT_ID = re.compile(r"^[a-f0-9]{32}-[a-f0-9]{64}$")
EVENT_FILE = re.compile(r"^([0-9]{4})-([a-f0-9]{64})\.json$")


class ReviewError(ValueError):
    pass


class ReviewAccessDenied(ReviewError):
    pass


class ReviewConflict(ReviewError):
    pass


class ReviewNotFound(ReviewError):
    pass


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True,
                       separators=(",", ":")) + "\n").encode("utf-8")


def _timestamp():
    return datetime.now(timezone.utc).isoformat()


def _identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ReviewError("invalid review identity")
    return value


class ReviewStore:
    """A bounded single-host prototype; privileged filesystem owners remain trusted."""

    def __init__(self, root, *, allowed_root, max_snapshot_bytes=1_048_576,
                 max_events=100, max_drafts_per_tenant=10_000):
        self.root = Path(root).absolute()
        self.allowed_root = Path(allowed_root).absolute()
        if self.root == self.allowed_root or not self.root.is_relative_to(self.allowed_root):
            raise ReviewError("review store must be a dedicated child of its explicit allowed root")
        if type(max_snapshot_bytes) is not int or not 1024 <= max_snapshot_bytes <= 4_194_304:
            raise ReviewError("invalid snapshot bound")
        if type(max_events) is not int or not 1 <= max_events <= 100:
            raise ReviewError("invalid event bound")
        if type(max_drafts_per_tenant) is not int or not 1 <= max_drafts_per_tenant <= 10_000:
            raise ReviewError("invalid draft bound")
        self.max_snapshot_bytes = max_snapshot_bytes
        self.max_events = max_events
        self.max_drafts_per_tenant = max_drafts_per_tenant
        self._thread_lock = threading.RLock()
        self._check_path(self.allowed_root)
        self._mkdir(self.root)

    def _check_path(self, path):
        # Check every existing ancestor, not merely the last filename.
        path = Path(path).absolute()
        if path != self.allowed_root and not path.is_relative_to(self.allowed_root):
            raise ReviewError("review path escaped allowed root")
        for ancestor in (path, *path.parents):
            if ancestor.is_symlink():
                raise ReviewError("review paths must not contain symlinks")
        if path.resolve(strict=False) != path:
            raise ReviewError("review path alias prohibited")
        return path

    def _mkdir(self, path):
        self._check_path(path)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._check_path(path)
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise ReviewError("review directory required")

    def _read(self, path, max_bytes):
        self._check_path(path)
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            raise ReviewNotFound("review artifact not found") from None
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > max_bytes:
                raise ReviewError("invalid review artifact type/size")
            payload = stream.read(max_bytes + 1)
            after = os.fstat(stream.fileno())
        self._check_path(path)
        observed = path.lstat()
        signature = lambda item: (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns)
        if len(payload) > max_bytes or signature(before) != signature(after) or signature(after) != signature(observed):
            raise ReviewError("review artifact changed during read")
        try:
            value = json.loads(payload)
            if _json_bytes(value) != payload:
                raise ReviewError("noncanonical review artifact")
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
            raise ReviewError("invalid review artifact") from None
        return value, hashlib.sha256(payload).hexdigest()

    def _write_new(self, path, value, max_bytes):
        payload = _json_bytes(value)
        if len(payload) > max_bytes:
            raise ReviewError("review resource bound exceeded")
        self._check_path(path)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        return hashlib.sha256(payload).hexdigest()

    def _principal(self, principal, document_id=None, *, reviewer=False):
        if not isinstance(principal, dict):
            raise ReviewAccessDenied("review identity required")
        tenant = _identifier(principal.get("tenant_id"))
        author = _identifier(principal.get("principal_id"))
        documents = principal.get("document_ids")
        roles = principal.get("roles")
        if not isinstance(documents, (list, set, frozenset)) or not documents or any(
                not isinstance(item, str) or not IDENTIFIER.fullmatch(item) for item in documents):
            raise ReviewAccessDenied("document permissions required")
        if not isinstance(roles, (list, set, frozenset)) or not set(roles).intersection(
                {"analyst", "query_spec_operator", "reviewer"}):
            raise ReviewAccessDenied("review access role required")
        if reviewer and "reviewer" not in roles:
            raise ReviewAccessDenied("explicit reviewer role required")
        if document_id is not None and _identifier(document_id) not in documents:
            raise ReviewAccessDenied("document access denied")
        return tenant, author

    def _tenant_path(self, tenant, *, create=False):
        path = self.root / _identifier(tenant)
        if create:
            self._mkdir(path)
        else:
            self._check_path(path)
        return path

    @contextmanager
    def _locked(self, tenant_path):
        with self._thread_lock:
            lock = self._check_path(tenant_path / ".write.lock")
            try:
                fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            except FileExistsError:
                raise ReviewConflict("review writer active; retry with latest revision") from None
            except FileNotFoundError:
                raise ReviewNotFound("review draft not found") from None
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
                os.fsync(fd)
                yield
            finally:
                os.close(fd)
                self._check_path(lock)
                lock.unlink()

    def _draft_directory(self, tenant_path, draft_id):
        if not isinstance(draft_id, str) or not DRAFT_ID.fullmatch(draft_id):
            raise ReviewNotFound("review draft not found")
        return self._check_path(tenant_path / draft_id)

    def _load(self, principal, draft_id):
        tenant, _ = self._principal(principal)
        directory = self._draft_directory(self._tenant_path(tenant), draft_id)
        snapshot, snapshot_sha = self._read(directory / "snapshot.json", self.max_snapshot_bytes)
        if snapshot_sha != draft_id.split("-", 1)[1] or snapshot.get("tenant_id") != tenant:
            raise ReviewError("snapshot integrity failure")
        self._principal(principal, snapshot.get("document_id"))
        events, revision, decision = [], snapshot_sha, None
        self._check_path(directory / "events")
        names = sorted((directory / "events").iterdir())
        if len(names) > self.max_events:
            raise ReviewError("review event bound exceeded")
        for sequence, path in enumerate(names, 1):
            match = EVENT_FILE.fullmatch(path.name)
            if not match or int(match[1]) != sequence:
                raise ReviewError("review event ordering integrity failure")
            event, event_sha = self._read(path, 16_384)
            if (event_sha != match[2] or event.get("previous_revision") != revision or
                    event.get("draft_id") != draft_id or event.get("tenant_id") != tenant or
                    event.get("document_id") != snapshot["document_id"] or event.get("sequence") != sequence):
                raise ReviewError("review event chain integrity failure")
            action = event.get("action")
            if not isinstance(action, str) or action not in {"accept", "reject", "comment"} or (action != "comment" and decision is not None):
                raise ReviewError("review decision integrity failure")
            if action != "comment":
                decision = action
            events.append(event | {"event_sha256": event_sha})
            revision = event_sha
        status = {None: "PENDING_HUMAN_REVIEW", "accept": "HUMAN_VERIFIED_DRAFT",
                  "reject": "HUMAN_REJECTED_DRAFT"}[decision]
        return {"draft_id": draft_id, "snapshot_sha256": snapshot_sha, "revision": revision,
                "human_review_status": status, "production_verified": False,
                "automatic_release_authorized": False, "snapshot": snapshot, "events": events}

    def save_draft(self, principal, document_id, request_id, question, query_spec, result, catalog_identity=None):
        tenant, author = self._principal(principal, document_id)
        if not set(principal["roles"]).intersection({"analyst", "query_spec_operator"}):
            raise ReviewAccessDenied("draft author role required")
        _identifier(request_id)
        if not isinstance(question, str) or not question.strip() or len(question) > 4000 or any(
                ord(char) < 32 and char not in "\n\t" for char in question):
            raise ReviewError("invalid review question")
        if query_spec is not None and not isinstance(query_spec, dict):
            raise ReviewError("invalid query specification snapshot")
        if not isinstance(result, dict) or not isinstance(result.get("status"), str):
            raise ReviewError("invalid source draft result")
        if not isinstance(catalog_identity, dict) or set(catalog_identity) != {
                "source_document_id", "facts_sha256", "facts_manifest_sha256"}:
            raise ReviewError("verified catalog identity required")
        _identifier(catalog_identity["source_document_id"])
        for name in ("facts_sha256", "facts_manifest_sha256"):
            if not isinstance(catalog_identity[name], str) or not re.fullmatch(r"[a-f0-9]{64}", catalog_identity[name]):
                raise ReviewError("invalid catalog identity digest")
        snapshot = {"format_version": 1, "tenant_id": tenant, "document_id": document_id,
                    "created_by": author, "created_at": _timestamp(), "request_id": request_id,
                    "question": question, "query_spec": query_spec, "result": result,
                    "catalog_identity": catalog_identity,
                    "production_verified": False, "automatic_release_authorized": False}
        snapshot_sha = hashlib.sha256(_json_bytes(snapshot)).hexdigest()
        if len(_json_bytes(snapshot)) > self.max_snapshot_bytes:
            raise ReviewError("review resource bound exceeded")
        draft_id = uuid4().hex + "-" + snapshot_sha
        tenant_path = self._tenant_path(tenant, create=True)
        with self._locked(tenant_path):
            entries = [path for path in tenant_path.iterdir() if path.name != ".write.lock"]
            if len(entries) >= self.max_drafts_per_tenant:
                raise ReviewError("review draft bound exceeded")
            directory = self._draft_directory(tenant_path, draft_id)
            directory.mkdir(mode=0o700)
            self._mkdir(directory / "events")
            self._write_new(directory / "snapshot.json", snapshot, self.max_snapshot_bytes)
        return {"draft_id": draft_id, "snapshot_sha256": snapshot_sha, "revision": snapshot_sha,
                "human_review_status": "PENDING_HUMAN_REVIEW", "production_verified": False,
                "automatic_release_authorized": False}

    def get(self, principal, draft_id):
        return self._load(principal, draft_id)

    def list_drafts(self, principal, *, limit=20):
        tenant, _ = self._principal(principal)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ReviewError("invalid review list bound")
        directory = self._tenant_path(tenant)
        if not directory.exists():
            return []
        entries = sorted(path.name for path in directory.iterdir() if path.name != ".write.lock")
        if len(entries) > self.max_drafts_per_tenant:
            raise ReviewError("review draft bound exceeded")
        summaries = []
        for name in entries:
            try:
                loaded = self._load(principal, name)
            except ReviewAccessDenied:
                continue
            summaries.append({key: loaded[key] for key in (
                "draft_id", "snapshot_sha256", "revision", "human_review_status",
                "production_verified", "automatic_release_authorized")} | {
                    "document_id": loaded["snapshot"]["document_id"],
                    "created_at": loaded["snapshot"]["created_at"]})
            if len(summaries) == limit:
                break
        return summaries

    def review(self, principal, draft_id, *, expected_revision, action, comment=""):
        tenant, reviewer = self._principal(principal, reviewer=True)
        if not isinstance(action, str) or action not in {"accept", "reject", "comment"}:
            raise ReviewError("invalid review action")
        if not isinstance(expected_revision, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_revision):
            raise ReviewError("invalid expected revision")
        if not isinstance(comment, str) or len(comment) > 4000 or any(
                ord(char) < 32 and char not in "\n\t" for char in comment):
            raise ReviewError("invalid review comment")
        if action in {"reject", "comment"} and not comment.strip():
            raise ReviewError("review rationale required")
        with self._locked(self._tenant_path(tenant)):
            loaded = self._load(principal, draft_id)
            if loaded["revision"] != expected_revision:
                raise ReviewConflict("review revision changed")
            if action != "comment":
                if loaded["human_review_status"] != "PENDING_HUMAN_REVIEW":
                    raise ReviewConflict("one final review decision permitted")
                if reviewer == loaded["snapshot"]["created_by"]:
                    raise ReviewAccessDenied("independent reviewer required for final decision")
                if action == "accept" and loaded["snapshot"]["result"]["status"] != "VERIFIED_DRAFT":
                    raise ReviewError("unverified machine draft cannot be accepted without a new source draft")
            sequence = len(loaded["events"]) + 1
            if sequence > self.max_events:
                raise ReviewError("review event bound exceeded")
            event = {"format_version": 1, "draft_id": draft_id, "tenant_id": tenant,
                     "document_id": loaded["snapshot"]["document_id"], "sequence": sequence,
                     "previous_revision": expected_revision, "reviewer_id": reviewer,
                     "timestamp": _timestamp(), "action": action, "comment": comment,
                     "production_verified": False, "automatic_release_authorized": False}
            digest = hashlib.sha256(_json_bytes(event)).hexdigest()
            path = self._draft_directory(self._tenant_path(tenant), draft_id) / "events" / f"{sequence:04d}-{digest}.json"
            self._write_new(path, event, 16_384)
            result = self._load(principal, draft_id)
            return {key: result[key] for key in (
                "draft_id", "snapshot_sha256", "revision", "human_review_status",
                "production_verified", "automatic_release_authorized")} | {"event_sha256": digest}
