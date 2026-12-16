"""Append-only Candidate A review annotations, separate from model accuracy.

Filesystem, tenant and hash-chain guards are reused from the pinned review store.
Candidate A snapshots and human decisions are a distinct format and never require
changing an ANSWER_DRAFT into the older VERIFIED_DRAFT status.
"""

import hashlib
import json
import os
import re
import stat
from uuid import uuid4

from finagent_v11.reviews import (
    EVENT_FILE, ReviewAccessDenied, ReviewConflict, ReviewError, ReviewNotFound,
    ReviewStore as _GuardedStore, _identifier, _json_bytes, _timestamp,
)


_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_ACTIONS = {"confirm", "reject", "request_changes", "comment"}
_PENDING = "PENDING_HUMAN_REVIEW"
_FLAGS = {"production_verified": False, "automatic_release_authorized": False,
          "requires_human_review": True, "quality_decision": "NO_GO",
          "model_accuracy_evaluated": False}


def _text(value, *, maximum=4000, required=False):
    if (not isinstance(value, str) or len(value) > maximum or
            any(ord(char) < 32 and char not in "\n\t" for char in value) or
            (required and not value.strip())):
        raise ReviewError("invalid human annotation")
    return value


def _catalog(value):
    if not isinstance(value, dict):
        raise ReviewError("registered source catalog identity required")
    _identifier(value.get("source_document_id"))
    digests = [digest for key, digest in value.items() if key.endswith("sha256")]
    if len(digests) < 2 or any(not isinstance(digest, str) or not _DIGEST.fullmatch(digest)
                               for digest in digests):
        raise ReviewError("source catalog digests required")
    # Round-trip before persisting also rejects non-JSON administrator metadata.
    _json_bytes(value)
    return value


class ReviewStore(_GuardedStore):
    """Local immutable model snapshots plus independent human annotations."""

    @staticmethod
    def _native_path(path):
        # Hash-bound event filenames can exceed Win32's legacy 260-character limit.
        # Keep validation on ordinary absolute paths, add the native prefix only for IO.
        if os.name == "nt":
            value = str(path)
            return "\\\\?\\UNC\\" + value[2:] if value.startswith("\\\\") else "\\\\?\\" + value
        return path

    def _write_new(self, path, value, max_bytes):
        payload = _json_bytes(value)
        if len(payload) > max_bytes:
            raise ReviewError("review resource bound exceeded")
        self._check_path(path)
        fd = os.open(self._native_path(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                     getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        return hashlib.sha256(payload).hexdigest()

    def _read(self, path, max_bytes):
        self._check_path(path)
        try:
            fd = os.open(self._native_path(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            raise ReviewNotFound("review artifact not found") from None
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > max_bytes:
                raise ReviewError("invalid review artifact type/size")
            payload = stream.read(max_bytes + 1)
            after = os.fstat(stream.fileno())
        self._check_path(path)
        observed = os.lstat(self._native_path(path))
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

    def _load(self, principal, draft_id):
        tenant, _ = self._principal(principal)
        directory = self._draft_directory(self._tenant_path(tenant), draft_id)
        snapshot, snapshot_sha = self._read(directory / "snapshot.json", self.max_snapshot_bytes)
        if (snapshot_sha != draft_id.split("-", 1)[1] or snapshot.get("tenant_id") != tenant or
                snapshot.get("format_version") != "pilot-a-review-v1"):
            raise ReviewError("snapshot integrity failure")
        self._principal(principal, snapshot.get("document_id"))
        events, revision, status, final_human_text = [], snapshot_sha, _PENDING, None
        self._check_path(directory / "events")
        names = sorted((directory / "events").iterdir())
        if len(names) > self.max_events:
            raise ReviewError("review event bound exceeded")
        for sequence, path in enumerate(names, 1):
            match = EVENT_FILE.fullmatch(path.name)
            if not match or int(match[1]) != sequence:
                raise ReviewError("review event ordering integrity failure")
            event, digest = self._read(path, 24_576)
            if (digest != match[2] or event.get("previous_revision") != revision or
                    event.get("draft_id") != draft_id or event.get("tenant_id") != tenant or
                    event.get("document_id") != snapshot["document_id"] or
                    event.get("sequence") != sequence or event.get("action") not in _ACTIONS):
                raise ReviewError("review event chain integrity failure")
            action = event["action"]
            if action != "comment":
                if status in {"HUMAN_CONFIRMED_DRAFT", "HUMAN_AMENDED_DRAFT", "HUMAN_REJECTED_DRAFT"}:
                    raise ReviewError("review decision integrity failure")
                if event.get("reviewer_id") == snapshot["created_by"]:
                    raise ReviewError("independent review integrity failure")
                if action == "confirm":
                    if snapshot["result"].get("status") != "ANSWER_DRAFT":
                        raise ReviewError("non-answer confirmation integrity failure")
                    final_human_text = event.get("corrected_text")
                    status = "HUMAN_AMENDED_DRAFT" if final_human_text else "HUMAN_CONFIRMED_DRAFT"
                elif action == "reject":
                    status = "HUMAN_REJECTED_DRAFT"
                else:
                    status = "HUMAN_CHANGES_REQUESTED"
            events.append(event | {"event_sha256": digest})
            revision = digest
        return {"draft_id": draft_id, "snapshot_sha256": snapshot_sha, "revision": revision,
                "human_review_status": status, "snapshot": snapshot, "events": events,
                "final_human_text": final_human_text,
                "content_verification": "HUMAN_ANNOTATION_ONLY" if status != _PENDING else "UNVERIFIED",
                **_FLAGS}

    def save_draft(self, principal, document_id, request_id, question, result, catalog_identity):
        tenant, author = self._principal(principal, document_id)
        if "analyst" not in principal["roles"]:
            raise ReviewAccessDenied("draft author role required")
        _identifier(request_id)
        _text(question, required=True)
        if (not isinstance(result, dict) or not isinstance(result.get("status"), str) or
                result["status"] == "VERIFIED_DRAFT"):
            raise ReviewError("invalid Candidate A draft")
        _catalog(catalog_identity)
        snapshot = {
            "format_version": "pilot-a-review-v1", "tenant_id": tenant, "document_id": document_id,
            "created_by": author, "created_at": _timestamp(), "request_id": request_id,
            "question": question,
            "request": {"request_id": request_id, "document_id": document_id, "question": question},
            "result": result, "catalog_identity": catalog_identity,
            "raw_model_answer": result.get("raw_model_output", result.get("raw_model_answer", result.get("raw_answer", result.get("answer_text", "")))),
            "claims": result.get("claims", []), "citations": result.get("citations", []),
            "request_body_sha256": result.get("request_body_sha256", result.get("request_sha256")),
            "top5": result.get("top5", []),
            "config_ids": result.get("config_ids", {key: result[key] for key in (
                "candidate_id", "retrieval_candidate_id", "candidate_config_sha256", "model",
                "contract_version", "pilot_version", "temperature", "maxOutputTokens") if key in result}),
            "citation_validation": result.get("citation_validation", {}),
            "content_verification": "UNVERIFIED", **_FLAGS,
        }
        payload = _json_bytes(snapshot)
        if len(payload) > self.max_snapshot_bytes:
            raise ReviewError("review resource bound exceeded")
        snapshot_sha = hashlib.sha256(payload).hexdigest()
        draft_id = uuid4().hex + "-" + snapshot_sha
        tenant_path = self._tenant_path(tenant, create=True)
        with self._locked(tenant_path):
            if sum(path.name != ".write.lock" for path in tenant_path.iterdir()) >= self.max_drafts_per_tenant:
                raise ReviewError("review draft bound exceeded")
            directory = self._draft_directory(tenant_path, draft_id)
            directory.mkdir(mode=0o700)
            self._mkdir(directory / "events")
            self._write_new(directory / "snapshot.json", snapshot, self.max_snapshot_bytes)
        return {"draft_id": draft_id, "snapshot_sha256": snapshot_sha, "revision": snapshot_sha,
                "human_review_status": _PENDING, **_FLAGS}

    def list_drafts(self, principal, *, limit=20):
        tenant, _ = self._principal(principal)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ReviewError("invalid review list bound")
        directory = self._tenant_path(tenant)
        if not directory.exists():
            return []
        entries = [path.name for path in directory.iterdir() if path.name != ".write.lock"]
        if len(entries) > self.max_drafts_per_tenant:
            raise ReviewError("review draft bound exceeded")
        summaries = []
        for draft_id in entries:
            try:
                loaded = self._load(principal, draft_id)
            except ReviewAccessDenied:
                continue
            snapshot = loaded["snapshot"]
            summaries.append({key: loaded[key] for key in (
                "draft_id", "snapshot_sha256", "revision", "human_review_status")} | {
                    "document_id": snapshot["document_id"], "created_at": snapshot["created_at"],
                    "question": snapshot["question"], **_FLAGS})
        summaries.sort(key=lambda row: (row["created_at"], row["draft_id"]), reverse=True)
        return summaries[:limit]

    def review(self, principal, draft_id, *, expected_revision, action, comment="", corrected_text=None):
        tenant, reviewer = self._principal(principal, reviewer=True)
        if action not in _ACTIONS:
            raise ReviewError("invalid review action")
        if not isinstance(expected_revision, str) or not _DIGEST.fullmatch(expected_revision):
            raise ReviewError("invalid expected revision")
        _text(comment, required=action in {"reject", "request_changes", "comment"})
        if corrected_text is not None:
            _text(corrected_text, maximum=8000, required=True)
        with self._locked(self._tenant_path(tenant)):
            loaded = self._load(principal, draft_id)
            if loaded["revision"] != expected_revision:
                raise ReviewConflict("review revision changed")
            if action != "comment":
                if loaded["human_review_status"] in {
                        "HUMAN_CONFIRMED_DRAFT", "HUMAN_AMENDED_DRAFT", "HUMAN_REJECTED_DRAFT"}:
                    raise ReviewConflict("final human decision already recorded")
                if reviewer == loaded["snapshot"]["created_by"]:
                    raise ReviewAccessDenied("independent reviewer required")
                result = loaded["snapshot"]["result"]
                if action == "confirm" and (result.get("status") != "ANSWER_DRAFT" or
                                             result.get("citation_validation", {}).get("valid") is not True):
                    raise ReviewError("only an answer with valid source citations can be confirmed")
            sequence = len(loaded["events"]) + 1
            if sequence > self.max_events:
                raise ReviewError("review event bound exceeded")
            event = {
                "format_version": "pilot-a-human-annotation-v1", "draft_id": draft_id,
                "tenant_id": tenant, "document_id": loaded["snapshot"]["document_id"],
                "sequence": sequence, "previous_revision": expected_revision,
                "reviewer_id": reviewer, "timestamp": _timestamp(), "action": action,
                "comment": comment, "corrected_text": corrected_text,
                "annotation_author": "HUMAN", "changes_model_draft": False, **_FLAGS,
            }
            digest = hashlib.sha256(_json_bytes(event)).hexdigest()
            path = self._draft_directory(self._tenant_path(tenant), draft_id) / "events" / f"{sequence:04d}-{digest}.json"
            self._write_new(path, event, 24_576)
            result = self._load(principal, draft_id)
            return {key: result[key] for key in (
                "draft_id", "snapshot_sha256", "revision", "human_review_status", "final_human_text",
                "production_verified", "automatic_release_authorized", "requires_human_review",
                "quality_decision", "model_accuracy_evaluated")} | {"event_sha256": digest}
