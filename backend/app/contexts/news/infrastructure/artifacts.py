"""Immutable retained news artifacts and conservative source-text annotations."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from app.contexts.news.domain.models import NewsDocument, content_sha256

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
MAX_PUBLISHER_EXCERPT_CHARS = 2000


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_json(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("news timestamps must be timezone-aware")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class EventAnnotations:
    event_type: str | None = None
    event_at: datetime | None = None
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    status: str = "unknown"
    status_quote: str | None = None


_DATE_RE = re.compile(
    r"(?<!\d)(?P<day>\d{1,2})[./-](?P<month>\d{1,2})[./-](?P<year>20\d{2})(?!\d)"
    r"|(?<!\d)(?P<iso_year>20\d{2})-(?P<iso_month>\d{1,2})-(?P<iso_day>\d{1,2})(?!\d)"
)


def _explicit_dates(text: str) -> list[tuple[datetime, int, int]]:
    results: list[tuple[datetime, int, int]] = []
    for match in _DATE_RE.finditer(text):
        day = int(match.group("day") or match.group("iso_day"))
        month = int(match.group("month") or match.group("iso_month"))
        year = int(match.group("year") or match.group("iso_year"))
        try:
            local = datetime(year, month, day, tzinfo=VN_TZ)
        except ValueError:
            continue
        results.append((local.astimezone(UTC), match.start(), match.end()))
    return results


def _fold_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(
        "d" if character == "đ" else character
        for character in decomposed
        if not unicodedata.combining(character)
    )


def _fold_text_with_offsets(text: str) -> tuple[str, list[int], list[int]]:
    """Accent-fold text while retaining a mapping back to exact source offsets."""
    folded: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for index, original in enumerate(text):
        decomposed = unicodedata.normalize("NFKD", original.casefold())
        for character in decomposed:
            if unicodedata.combining(character):
                continue
            folded.append("d" if character == "đ" else character)
            starts.append(index)
            ends.append(index + 1)
    return "".join(folded), starts, ends


def _sentence_spans(text: str) -> list[tuple[int, int, str]]:
    """Return exact sentence spans, keeping decimal/grouping dots inside numbers."""
    spans: list[tuple[int, int, str]] = []
    start = 0
    for match in re.finditer(r"(?<=[.!?])\s+|\n+", text):
        separator_start = match.start()
        # A decimal/grouping separator remains part of the amount even when a
        # publisher has inserted whitespace after it (for example, ``6. 270``).
        if separator_start and text[separator_start - 1] == ".":
            previous = text[separator_start - 2] if separator_start >= 2 else ""
            following_index = match.end()
            following = text[following_index] if following_index < len(text) else ""
            if previous.isdecimal() and following.isdecimal():
                continue
        left, right = start, separator_start
        while left < right and text[left].isspace():
            left += 1
        while right > left and text[right - 1].isspace():
            right -= 1
        if right > left:
            spans.append((left, right, text[left:right]))
        start = match.end()
    left, right = start, len(text)
    while left < right and text[left].isspace():
        left += 1
    while right > left and text[right - 1].isspace():
        right -= 1
    if right > left:
        spans.append((left, right, text[left:right]))
    return spans


_STATUS_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("cancelled", re.compile(r"\b(?:huy|dinh chi|canceled|cancelled)\b")),
    ("retracted", re.compile(r"\b(?:rut lai|thu hoi|retracted)\b")),
    (
        "completed",
        re.compile(r"\b(?:da hoan thanh|da hoan tat|da thanh toan|da dien ra|completed)\b"),
    ),
    ("active", re.compile(r"\b(?:dang dien ra|dang thuc hien|in progress)\b")),
    (
        "announced",
        re.compile(r"\b(?:se|du kien|thong bao|cong bo|announced)\b"),
    ),
)
_GENERIC_EVENT_TARGET = re.compile(
    r"\b(?:thong tu|nghi dinh|nghi quyet|ke hoach|thoa thuan|hop dong|"
    r"su kien|dot phat hanh|phat hanh|co tuc|cuoc hop|dai hoi|du an|"
    r"bao cao|thong tin|bai viet|tuyen bo|event|agreement|contract|plan|"
    r"launch|meeting|report|statement|offering)\b"
)
_NEGATED_OR_TENTATIVE = re.compile(
    r"\b(?:khong|chua|du kien|co the|de nghi|yeu cau|se|neu|"
    r"not|never|may|might|if|request)\b(?:\s+\w+){0,3}\s*$"
)


def _is_compound_huy(folded: str, match: re.Match[str]) -> bool:
    """Reject common Vietnamese words that fold to the same letters as ``hủy``."""
    prefix = folded[max(0, match.start() - 20) : match.start()]
    suffix = folded[match.end() :].lstrip()
    return bool(re.search(r"\bphat\s+$", prefix)) or bool(
        re.match(r"(?:dong|chuong|hieu|hoang|dieu)\b", suffix)
    )


def _sentence_targets_event(sentence: str, event_type: str | None) -> bool:
    if event_type == "share_issuance":
        return bool(
            re.search(r"\bphat hanh\b", sentence)
            and re.search(r"\b(?:co phieu|trai phieu)\b", sentence)
        )
    if event_type == "dividend_record_date":
        return bool(
            re.search(r"\b(?:chot danh sach|ngay dang ky cuoi)\b", sentence)
            and re.search(r"\b(?:co dong|co tuc)\b", sentence)
        )
    if event_type == "dividend_payment":
        return bool(
            re.search(r"\b(?:thanh toan|chi tra)\b", sentence)
            and re.search(r"\bco tuc\b", sentence)
        )
    if event_type == "shareholder_meeting":
        return bool(
            re.search(r"\b(?:dai hoi|hop)\b", sentence)
            and re.search(r"\bco dong\b", sentence)
        )
    if event_type == "listing":
        return bool(re.search(r"\b(?:niem yet|dang ky giao dich|giao dich)\b", sentence))
    return bool(_GENERIC_EVENT_TARGET.search(sentence))


def _status_from_text(text: str, event_type: str | None = None) -> tuple[str, str | None]:
    patterns = _STATUS_PATTERNS
    matches: list[tuple[str, int, str]] = []
    blocked_announcement_spans: list[tuple[int, int]] = []
    for sentence_start, sentence_end, source_sentence in _sentence_spans(text):
        folded, original_starts, original_ends = _fold_text_with_offsets(source_sentence)
        for status, pattern in patterns:
            for match in pattern.finditer(folded):
                if (
                    status == "cancelled"
                    and match.group(0) == "huy"
                    and _is_compound_huy(folded, match)
                ):
                    continue
                prefix = folded[max(0, match.start() - 65) : match.start()]
                if (
                    status in {"cancelled", "retracted", "completed", "active"}
                    and _NEGATED_OR_TENTATIVE.search(prefix)
                ):
                    blocked_announcement_spans.append((sentence_start, sentence_end))
                    continue
                if status in {"cancelled", "retracted"} and re.search(
                    r"\b(?:neu|if)\b", folded[max(0, match.start() - 80) : match.end() + 80]
                ):
                    blocked_announcement_spans.append((sentence_start, sentence_end))
                    continue
                if not _sentence_targets_event(folded, event_type):
                    continue
                # Retraction is reserved for a withdrawn report/assertion, not
                # a product, loan, or receivable being recalled/withdrawn.
                if status == "retracted" and not re.search(
                    r"\b(?:bao cao|thong tin|bai viet|bai dang|tuyen bo|"
                    r"nhan dinh|report|statement|article|claim)\b",
                    folded,
                ):
                    continue
                local_start = original_starts[match.start()]
                local_end = original_ends[match.end() - 1]
                quote = source_sentence
                if len(quote) > 1000:
                    # Keep the actual status cue in a bounded, exact substring.
                    quote_start = max(0, local_start - 450)
                    quote_end = min(len(source_sentence), max(local_end + 450, quote_start + 1000))
                    quote_start = max(0, quote_end - 1000)
                    quote = source_sentence[quote_start:quote_end].strip()
                matches.append((status, sentence_start + local_start, quote))
    matches = [
        entry
        for entry in matches
        if entry[0] != "announced"
        or not any(start <= entry[1] < end for start, end in blocked_announcement_spans)
    ]
    # Announcement wording is ubiquitous around actual cancellations.
    # A terminal assertion may outrank it only when explicit and not negated,
    # conditional, or merely requested. Multiple substantive states stay unknown.
    substantive = [entry for entry in matches if entry[0] != "announced"]
    selected = substantive or matches
    selected_statuses = {entry[0] for entry in selected}
    if len(selected_statuses) != 1:
        return "unknown", None
    status = next(iter(selected_statuses))
    # Prefer the first source-matched sentence, never a neighboring sentence
    # whose offsets came from an accent-folded representation.
    _offset, quote = min(
        ((offset, quote) for candidate, offset, quote in selected if candidate == status),
        key=lambda item: item[0],
    )
    return status, quote


def extract_event_annotations(text: str) -> EventAnnotations:
    """Read only explicit event/date/status language; ambiguous patterns stay empty."""

    folded = _fold_text(text)
    event_type: str | None = None
    event_patterns = (
        (
            "dividend_record_date",
            r"(?:chot danh sach|ngay dang ky cuoi).{0,80}(?:co dong|nhan co tuc)",
        ),
        ("dividend_payment", r"(?:thanh toan|chi tra).{0,60}co tuc"),
        ("shareholder_meeting", r"(?:dai hoi.{0,30}co dong|hop.{0,30}co dong)"),
        ("share_issuance", r"(?:phat hanh|chao ban).{0,60}(?:co phieu|trai phieu)"),
        ("listing", r"(?:niem yet|dang ky giao dich|giao dich chinh thuc)"),
    )
    detected_types = [kind for kind, pattern in event_patterns if re.search(pattern, folded)]
    if len(detected_types) == 1:
        event_type = detected_types[0]

    dates = _explicit_dates(text)
    event_at: datetime | None = None
    if event_type and dates:
        # Accept a date only when an event cue is close to it. This avoids
        # mistaking article dates, financial periods, or unrelated dates as events.
        cues = {
            "dividend_record_date": r"chot danh sach|ngay dang ky cuoi",
            "dividend_payment": r"thanh toan|chi tra",
            "shareholder_meeting": r"dai hoi|hop",
            "share_issuance": r"phat hanh|chao ban",
            "listing": r"niem yet|dang ky giao dich|giao dich",
        }
        cue_re = re.compile(cues[event_type])
        nearby = [
            item
            for item in dates
            if cue_re.search(folded[max(0, item[1] - 100) : min(len(text), item[2] + 100)])
        ]
        if len(nearby) == 1:
            event_at = nearby[0][0]

    effective_from: datetime | None = None
    effective_to: datetime | None = None
    interval_match = re.search(
        r"(?:co hieu luc|hieu luc).{0,40}?"
        r"(?:tu ngay|from)\s*(\d{1,2}[./-]\d{1,2}[./-]20\d{2}|20\d{2}-\d{1,2}-\d{1,2})"
        r".{0,40}?(?:den ngay|to)\s*"
        r"(\d{1,2}[./-]\d{1,2}[./-]20\d{2}|20\d{2}-\d{1,2}-\d{1,2})",
        folded,
    )
    if interval_match:
        interval_dates = _explicit_dates(interval_match.group(0))
        if len(interval_dates) == 2 and interval_dates[0][0] <= interval_dates[1][0]:
            effective_from, effective_to = interval_dates[0][0], interval_dates[1][0]

    status, quote = _status_from_text(text, event_type)
    if event_type is None and event_at is None and effective_from is None and status == "unknown":
        return EventAnnotations()
    return EventAnnotations(
        event_type=event_type,
        event_at=event_at,
        effective_from=effective_from,
        effective_to=effective_to,
        status=status,
        status_quote=quote,
    )


class NewsArtifactStore:
    """Write-once JSON artifacts containing only the retention-approved text."""

    def __init__(self, root: Path, *, max_excerpt_chars: int = MAX_PUBLISHER_EXCERPT_CHARS) -> None:
        self.root = Path(root)
        self.max_excerpt_chars = max(1, min(max_excerpt_chars, MAX_PUBLISHER_EXCERPT_CHARS))

    def store(
        self,
        document: NewsDocument,
        *,
        source_content_hash: str | None = None,
    ) -> str:
        retained_text = document.text
        if document.retention == "excerpt":
            retained_text = retained_text[: self.max_excerpt_chars]
        expected_hash = content_sha256(retained_text)
        if document.content_hash != expected_hash:
            raise ValueError("document text hash does not match its retained content")
        payload = {
            "document_id": document.id,
            "source_id": document.source_id,
            "canonical_url": document.canonical_url,
            "retention": document.retention,
            "source_content_hash": source_content_hash or document.content_hash,
            "content_hash": document.content_hash,
            "text": retained_text,
            "locator_policy": "cite the canonical source URL and offsets within retained text",
        }
        target = self.root / "news" / document.source_id / f"{document.id}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        encoded = (canonical_json(payload) + "\n").encode("utf-8")
        if target.exists():
            existing = target.read_bytes()
            if existing != encoded:
                raise ValueError(
                    "immutable news artifact already exists with different content"
                ) from None
            return target.as_posix()
        handle, temporary_name = tempfile.mkstemp(prefix=".news-", suffix=".tmp", dir=target.parent)
        try:
            with os.fdopen(handle, "wb") as temporary:
                temporary.write(encoded)
                temporary.flush()
                os.fsync(temporary.fileno())
            try:
                if os.name == "nt":
                    # Windows rename is atomic and fails if the target exists.
                    os.rename(temporary_name, target)
                else:
                    os.link(temporary_name, target)
            except FileExistsError:
                if target.read_bytes() != encoded:
                    raise ValueError(
                        "immutable news artifact already exists with different content"
                    ) from None
            return target.as_posix()
        finally:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
