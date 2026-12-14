"""Owner-scoped, single-process adapter for the pinned report worker."""

import base64
import hashlib
import json
import logging
import os
import re
import sqlite3
from _thread import LockType
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from html import unescape
from pathlib import Path
from runpy import run_path
from threading import Event, Lock
from time import monotonic, time
from typing import Any
from uuid import uuid4

from app.contexts.financial.application.serving_identity import (
    make_serving_identity,
    validate_vector_manifest,
)
from app.contexts.query.application.domain_requests import financial_question_from_task
from app.contexts.query.application.financial_disclosure_aspects import (
    inventory_policy_scenario,
    requested_disclosure_aspects,
)
from app.contexts.query.application.progress import report_progress
from app.contexts.query.application.query_plan import QueryTask
from app.contexts.query.infrastructure.gemini_text_to_sql import (
    GeminiRateLimitError,
    GeminiUnavailable,
)
from app.core.config import Settings
from app.core.gemini_pool_budget import remaining_budget
from app.core.gemini_pool_config import worker_pool_environment
from app.integrations import financial_ai_dialogue
from app.integrations.financial_answer_parts import independent_lookup_parts
from app.integrations.financial_capital_contributions import (
    ContributionDisclosure,
    find_registered_capital_contributions,
)
from app.integrations.financial_exact_lookup import (
    ExactLookup,
    confirmed_company_question,
    exact_date_option,
    indexed_report_end,
    single_lookup_date,
)
from app.integrations.financial_explicit_intent import (
    explicit_disclosure,
    matches_reported_face_value_line,
    reported_face_value_subject,
)
from app.integrations.financial_narrative_source import (
    find_registered_disclosure,
    find_registered_stock_dividend,
    registered_quote_box,
    registered_quote_with_context,
    registered_source_box,
)
from app.integrations.financial_publication_validator import (
    has_numeric_claim,
    note_section_reference,
)
from app.integrations.financial_report_selection import (
    ANY_EDITION,
    COMPANY_ALIASES,
    COMPANY_NOT_REGISTERED,
    COMPANY_REQUIRED,
    EDITION_NOT_AVAILABLE,
    EDITION_REQUIRED,
    MULTI_COMPANY,
    MULTI_EDITION,
    catalog_report_scope,
    current_report_documents,
    fold,
    has_requested_scope,
    requested_edition_dates,
    select_report,
)
from app.integrations.financial_source_history import FinancialSourceHistory

IDENTITY = re.compile(r"[A-Za-z0-9_-]{1,128}")
SHA256 = re.compile(r"[a-f0-9]{64}")
REPORT_CATALOG_MANIFEST = Path("workspace/finagent_v1_1/configs/pilot_source_manifest.json")
TURN_TTL = 90 * 60
MAX_TURNS = 256
_SOURCE_ARTIFACT_LIMIT = 8 * 1024 * 1024
_EVIDENCE_CHAR_LIMIT = 15_000
_TABLE_CHAR_LIMIT = 5_000
_TEXT_CHAR_LIMIT = 1_800
_REFERENCE_LIMIT = 3
_REFERENCE_STOP_WORDS = frozenset(
    "bao cao bctc thuyet minh theo trong cua tai cho nay nao bao nhieu la gi "
    "tang giam muc noi co ro khong xac nhan nguyen nhan xem nam quy dong bang "
    "the does report explain whether increase was caused by is in at".split()
)
_COVER_SCOPE = re.compile(
    r"(?im)^\W*bao cao tai chinh\s+(hop nhat|rieng(?: le)?|cong ty me)\b"
)
logger = logging.getLogger(__name__)
report_wait: ContextVar[tuple[float, Event] | None] = ContextVar("report_wait", default=None)


def _r2_trace_id(result: dict) -> str | None:
    trace = result.get("retrieval_trace")
    correlation = trace.get("astrofi_r2_trace_id") if isinstance(trace, dict) else None
    if isinstance(correlation, str) and re.fullmatch(r"[a-f0-9]{32}", correlation):
        return correlation
    return None


_WORKER_PROGRESS = {
    "interpret": "Đang xác định chỉ tiêu và kỳ báo cáo",
    "interpret_explicit": "Đang giữ yêu cầu báo cáo và kỳ bạn đã nêu",
    "resolve": "Đang xử lý thông tin bạn bổ sung",
    "answer": "Đang tìm nguồn trong PDF và soạn câu trả lời",
    "search": "Đang tìm các trang liên quan trong báo cáo",
}


@contextmanager
def financial_stage(stage: str):
    """Measure both successful and interrupted calls without logging user data."""
    started = monotonic()
    completed = False
    try:
        yield
        completed = True
    finally:
        logger.info(
            "financial_stage=%s elapsed_ms=%.1f completed=%s",
            stage, (monotonic() - started) * 1000, completed,
        )


class ReportError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


def unavailable() -> ReportError:
    return ReportError(503, "FINANCIAL_REPORT_WORKER_UNAVAILABLE")


def _ensure_waiting() -> None:
    waiting = report_wait.get()
    if waiting and (waiting[1].is_set() or monotonic() >= waiting[0]):
        raise ReportError(504, "FINANCIAL_REPORT_WORKER_TIMEOUT")


@dataclass(slots=True)
class Turn:
    owner: str
    document: str
    session: str
    generation: int
    worker_revision: int
    public: dict[str, Any]
    draft: str | None = None
    expires: float = 0
    exact_date_question: str | None = None


@dataclass(slots=True)
class UnboundTurn:
    owner: str
    question: str
    needs_edition: bool
    public: dict[str, Any]
    requested_date: str | None = None
    dialogue: list[dict] | None = None
    selected_document: str | None = None
    expires: float = 0
    lock: LockType = field(default_factory=Lock)


@dataclass(slots=True)
class ExactTurn:
    owner: str
    document: str
    sources: dict[str, dict]
    public: dict
    expires: float = 0


@dataclass(slots=True, kw_only=True)
class NarrativeTurn(ExactTurn):
    verified_answer: str
    verified_citations: tuple[tuple[str, int, str], ...]
    face_value_subject: str | None = None


@dataclass(slots=True, kw_only=True)
class CapitalContributionTurn(NarrativeTurn):
    proof: ContributionDisclosure


@dataclass(slots=True)
class ExactPeriodTurn:
    owner: str
    document: str
    question: str
    public: dict
    expires: float = 0
    lock: LockType = field(default_factory=Lock)


@dataclass(slots=True)
class RelatedTurn:
    owner: str
    document: str
    public: dict[str, Any]
    expires: float = 0


ReportTurn = Turn | UnboundTurn | ExactTurn | ExactPeriodTurn | RelatedTurn


ROUTING_PROMPTS = {
    COMPANY_REQUIRED: "Bạn muốn xem số liệu của công ty nào? Bạn có thể nhập tên hoặc mã cổ phiếu.",
    EDITION_REQUIRED: "Bạn muốn xem báo cáo kỳ nào và theo phạm vi riêng hay hợp nhất?",
}
ROUTING_NOTICES = {
    COMPANY_NOT_REGISTERED: "Mình chưa có báo cáo của doanh nghiệp bạn hỏi để đối chiếu số liệu.",
    EDITION_NOT_AVAILABLE: "Mình chưa có báo cáo đúng kỳ hoặc phạm vi bạn yêu cầu.",
    MULTI_COMPANY: "Mỗi lượt mình đối chiếu một công ty. Bạn có thể hỏi riêng từng công ty.",
    MULTI_EDITION: "Câu hỏi nêu nhiều kỳ hoặc phạm vi báo cáo. Bạn có thể hỏi riêng từng báo cáo.",
}


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _identifier(value: Any) -> str:
    if not isinstance(value, str) or not IDENTITY.fullmatch(value):
        raise unavailable()
    return value


def _boxes(items: list) -> list[dict[str, float]]:
    result = []
    for box in items:
        if not isinstance(box, dict):
            raise unavailable()
        coordinates = [box.get(k) for k in ("left", "top", "right", "bottom")]
        if any(type(x) not in {float, int} or not 0 <= x <= 1 for x in coordinates):
            raise unavailable()
        x, y, right, bottom = coordinates
        if right <= x or bottom <= y:
            raise unavailable()
        result.append(dict(x=x, y=y, w=right - x, h=bottom - y))
    return result


def _candidate_hits(result: dict, document: str) -> list[dict]:
    source_document = result.get("source_document_id")
    hits = result.get("top5")
    if not isinstance(source_document, str) or not isinstance(hits, list) or len(hits) > 5:
        return []
    candidates = {}
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        identity, page, content = hit.get("chunk_id"), hit.get("page"), _text(hit.get("content"))
        if (
            hit.get("document_id", document) != document
            or hit.get("source_document_id", source_document) != source_document
            or not isinstance(identity, str) or not IDENTITY.fullmatch(identity)
            or type(page) is not int or not 1 <= page <= 10000 or not content.strip()
        ):
            continue
        candidates.setdefault(identity, {
            "source_id": identity, "page": page, "quote": content.strip(),
        })
    return list(candidates.values())


def _candidate_sources(result: dict, document: str) -> list[dict]:
    """Page-level previews are separate from the evidence sent to the model."""
    return [{**hit, "quote": hit["quote"][:700]} for hit in _candidate_hits(result, document)]


def _registered_artifact(workspace: Path, entry: dict, field: str, suffix: str) -> bytes:
    relative = entry[field]
    key = Path(relative)
    if key.is_absolute() or key.suffix != suffix:
        raise ValueError("Invalid financial source artifact")
    base = workspace.parent if key.parts[0] == workspace.name else workspace
    path = (base / key).resolve()
    if not path.is_relative_to(workspace):
        raise ValueError("Financial source artifact outside the registered workspace")
    with path.open("rb") as stream:
        raw = stream.read(_SOURCE_ARTIFACT_LIMIT + 1)
    if (len(raw) > _SOURCE_ARTIFACT_LIMIT
            or hashlib.sha256(raw).hexdigest() != entry["input_pins"].get(relative)):
        raise ValueError("Financial source artifact does not match its pin")
    return raw


def _evidence_terms(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}", fold(re.sub(r"<[^>]*>", " ", text))))


def _reference_words(text: str) -> list[str]:
    words = fold(unescape(re.sub(r"<[^>]*>", " ", text)))
    words = re.sub(r"\bnhnn\b", "ngan hang nha nuoc", words)
    return [word for word in re.findall(r"[a-z]{2,}", words) if word not in _REFERENCE_STOP_WORDS]


def _reference_rank(task: QueryTask, text: str) -> tuple[int, int]:
    words = _reference_words(text)
    source = " " + " ".join(words) + " "
    queries = [task.financial_search_query, task.constraints.event, task.interpreted_question]
    if task.operation == "lookup" and task.metrics:
        queries = task.metrics
    phrases = [_reference_words(query) for query in queries if query]
    best = 0
    shared = 0
    for phrase in phrases:
        size = len(phrase) if task.operation == "lookup" else min(len(phrase), 3)
        if size < 2:
            continue
        for offset in range(len(phrase) - size + 1):
            tokens = phrase[offset:offset + size]
            if len(set(tokens)) >= 2 and f" {' '.join(tokens)} " in source:
                best = max(best, size)
                shared = max(shared, len(set(phrase) & set(words)))
    return best, shared


def _reference_preview(task: QueryTask, passage: dict) -> tuple[str, tuple[int, int]]:
    table = passage.get("table_id")
    raw = _text(passage.get("reference_quote") if table else passage.get("quote")).strip()
    if (rank := _reference_rank(task, raw))[0] == 0:
        return "", rank
    if len(raw) <= 700:
        return raw, rank
    excerpts = [part.strip() for part in re.split(r"\n\s*\n|(?<=[.!?])\s+", raw)]
    best = max(
        (part for part in excerpts if 20 <= len(part) <= 700),
        key=lambda part: _reference_rank(task, part), default="",
    )
    return (best, rank) if _reference_rank(task, best)[0] else ("", rank)


def _disclosure_address(part, excerpts, section_ref):
    if part.source_id is None:
        return None, "missing_evidence"
    if not part.source_id:
        return None, "invalid_source_address"
    if (passage := excerpts.get(part.source_id)) is None:
        return None, "unknown_source_id"
    lines = passage["quote"].splitlines(keepends=True)
    start, end = part.start_line, part.end_line
    if not (type(start) is int and type(end) is int and 1 <= start <= end <= len(lines)):
        return None, "invalid_source_lines"
    if not "".join(lines[start - 1:end]).strip():
        return None, "empty_source_lines"
    if section_ref and passage.get("section_ref") != section_ref:
        sections = [(index, ref) for index, line in enumerate(lines[:end], 1)
                    if (ref := note_section_reference(line))]
        before = [ref for index, ref in sections if index <= start]
        if not before or before[-1] != section_ref or any(
            ref != section_ref for index, ref in sections if index > start
        ):
            return None, "section_mismatch"
    return (part.source_id, start, end), None


def _retain_required_disclosure_aspects(question, excerpts, selected, missing):
    for aspect in requested_disclosure_aspects(question):
        missing_indices = [index for index, label in missing.items()
                           if fold(label) == fold(aspect.label)]
        if not any(aspect.source_span(excerpts[identity]["quote"].splitlines()[start - 1:end])
                   for identity, start, end in selected.values()):
            matches = [(identity, *bounds) for identity, passage in excerpts.items()
                       if (bounds := aspect.source_span(passage["quote"].splitlines()))]
            index = missing_indices[0] if missing_indices else max([*selected, *missing], default=0) + 1
            if len(matches) != 1:
                missing[index] = aspect.label
                continue
            selected[index] = matches[0]
        for index in missing_indices:
            missing.pop(index)


def _compact_table(table: dict, question: str, anchor: dict, limit: int) -> tuple[str, list[int]]:
    """Keep complete reconstructed rows including expanded header and merged cells."""
    matrix = table.get("matrix_expanded")
    if not isinstance(matrix, list) or not all(
        isinstance(row, list) and all(isinstance(cell, str) for cell in row) for row in matrix
    ):
        return "", []
    if not matrix:
        return "", []

    # The first row with a prose label and a printed monetary number marks the
    # body. Years and small integers alone cannot end a header section.
    body_start = next((index for index, row in enumerate(matrix) if any(
        re.fullmatch(r"\(?[+-]?\d{1,3}(?:[.,]\d{3})+\)?|\(?[+-]?\d{5,}\)?", value.strip())
        and any(_evidence_terms(label) for label in row[:col])
        for col, value in enumerate(row)
    )), len(matrix))
    anchor_row = anchor.get("row") if anchor.get("table_id") == table["table_id"] else None
    if type(anchor_row) is int and 0 <= anchor_row < len(matrix):
        body_start = min(body_start, anchor_row)
    if body_start >= len(matrix):
        return "", []

    def line(position: int) -> str:
        return f"Dòng {position}: " + json.dumps(matrix[position], ensure_ascii=False)

    selected = dict.fromkeys(range(body_start))
    used = sum(len(line(position)) + 1 for position in selected)
    if used >= limit:
        return "", []
    terms = _evidence_terms(question)
    ranked = sorted(range(body_start, len(matrix)), key=lambda position: (
        position == anchor_row,
        len(terms & _evidence_terms(" ".join(matrix[position]))),
    ), reverse=True)
    for position in ranked[:10]:
        size = len(line(position)) + 1
        if size + used <= limit:
            selected[position] = None
            used += size
        elif position == anchor_row:
            return "", []
    if len(selected) == body_start:
        return "", []
    return "\n".join(line(position) for position in sorted(selected)), sorted(selected)


_INCOMPLETE_REASONS = {
    "UNSUPPORTED_OR_AMBIGUOUS_OPERATION": (
        "Mình chưa kiểm chứng được phép tính theo đúng yêu cầu, nên chưa công bố kết quả tính."
    ),
    "ADDITIONAL_OPERATION_NOT_PROVEN": (
        "Mình chưa kiểm chứng được đầy đủ các phép tính bạn yêu cầu, nên chưa công bố kết quả tính."
    ),
    "EXACT_TWO_EXPLICIT_DATES_REQUIRED": (
        "Mình chưa xác định được đủ hai mốc thời gian cho phép tính này."
    ),
    "EXACT_TWO_SELECTED_NUMERIC_CELLS_REQUIRED": (
        "Mình chưa xác minh được đủ hai ô số nguồn dùng cho phép tính."
    ),
    "OPERANDS_NOT_ONE_CANONICAL_ROW": (
        "Các ô số được chọn chưa được xác nhận thuộc cùng dòng chỉ tiêu cần đối chiếu."
    ),
    "PERIOD_OR_UNIT_NOT_CANONICALLY_PROVEN": (
        "Mình chưa xác minh được kỳ hoặc đơn vị của các ô số dùng cho phép tính."
    ),
    "PERIOD_OR_UNIT_CONFLICT": (
        "Kỳ hoặc đơn vị của các ô số đang có mâu thuẫn; cần đối chiếu nguồn trước khi tính."
    ),
    "REQUESTED_UNIT_CONVERSION_OUTSIDE_POLICY": (
        "Phép tính yêu cầu đổi đơn vị nhưng bước quy đổi chưa được kiểm chứng."
    ),
    "EXISTING_MODEL_ARITHMETIC_REQUIRES_REVIEW": (
        "Phép tính trong bản nháp chưa được backend kiểm chứng từ các ô nguồn, "
        "nên chưa công bố kết quả tính."
    ),
    "CANONICAL_OPERAND_PAIR_NOT_UNIQUE": (
        "Có nhiều cặp ô số có thể dùng; mình chưa xác định được duy nhất cặp đúng yêu cầu."
    ),
    "MULTIPLE_REQUESTED_METRICS_OUTSIDE_POLICY": (
        "Mình chưa kiểm chứng được phép tính kết hợp các chỉ tiêu khác nhau trong yêu cầu này."
    ),
    "REQUIRED_TABLE_NOT_PROVEN": (
        "Mình chưa xác minh được số liệu từ đúng bảng bạn yêu cầu trong các đoạn đã kiểm."
    ),
    "REQUIRED_PERIOD_NOT_PROVEN": (
        "Mình chưa xác minh được số liệu đúng kỳ bạn yêu cầu trong các đoạn đã kiểm."
    ),
    "REQUIRED_METRIC_OR_PERIOD_NOT_PROVEN": (
        "Mình chưa xác minh được đúng chỉ tiêu và kỳ bạn yêu cầu trong các đoạn đã kiểm."
    ),
    "REQUESTED_SOURCE_ROLE_OR_SCOPE_NOT_PROVEN": (
        "Mình chưa xác minh được bảng và phạm vi nguồn đúng với yêu cầu của bạn."
    ),
    "PRIMARY_PRESENT_UNIT_NOT_PROVEN": (
        "Đã tìm được ô số phù hợp, nhưng mình chưa xác minh được đơn vị từ nguồn."
    ),
    "EXPLICIT_PRIMARY_UNIT_CONFLICT": (
        "Đơn vị của ô số có bằng chứng mâu thuẫn; cần đối chiếu nguồn trước khi sử dụng."
    ),
    "COMPETING_PRIMARY_SOURCE_VALUES": (
        "Có nhiều số liệu phù hợp nhưng chưa thống nhất; mình chưa chọn một số làm đáp án."
    ),
    "PRIMARY_CITATION_CONTRACT_NOT_VALID": (
        "Mình chưa kiểm tra được đầy đủ trích dẫn cho số liệu chính, nên chưa công bố đáp án."
    ),
    "GENERATED_CLAIM_CITATION_CONTRACT_INVALID": (
        "Trích dẫn cho kết quả tính chưa đạt kiểm tra nguồn, nên chưa công bố kết quả tính."
    ),
}


def _incomplete_explanation(result: dict, *, review: bool, candidates: list[dict]) -> str:
    """Translate known backend decisions, never model prose or provider diagnostics.

    A matching ID or a search hit does not establish semantic correctness. Keep
    rejected draft numbers private and describe candidates only as related text.
    """
    reason = None
    expected_actions = {"NEEDS_REVIEW"} if review else {"NEEDS_SOURCE"}
    for decision_field in ("task_completion", "statement_answer_selection"):
        decision = result.get(decision_field)
        if isinstance(decision, dict) and decision.get("action") in expected_actions:
            reason = decision.get("reason")
            break
    if reason is None and result.get("action") in expected_actions:
        reason = result.get("reason")
    message = _INCOMPLETE_REASONS.get(reason) if isinstance(reason, str) else None
    validation = result.get("citation_validation")
    if not message and isinstance(validation, dict) and validation.get("valid") is False:
        message = "Trích dẫn của bản nháp chưa đạt kiểm tra nguồn, nên mình chưa công bố đáp án."
    if not message:
        message = (
            "Mình chưa xác minh được đáp án dự thảo với nguồn trong lượt này, "
            "nên cần rà soát trước khi sử dụng."
            if review else
            "Mình chưa tìm được đủ bằng chứng trong các đoạn đã kiểm để trả lời đầy đủ câu hỏi này."
        )
    if candidates:
        pages = ", ".join(str(page) for page in sorted({item["page"] for item in candidates}))
        message += (
            f" Đã tìm được {len(candidates)} đoạn liên quan tại trang {pages}. "
            "Các đoạn được giữ bên dưới để đối chiếu; chúng chưa được xác nhận là đáp án."
        )
    return message


def registered_catalog_documents(raw: bytes) -> list[dict]:
    """Project registered report metadata without constructing a worker."""
    entries = json.loads(raw)["documents"]
    documents = []
    for doc_id, entry in entries.items():
        _identifier(doc_id)
        digest, title = entry["pdf_sha256"], entry["display_name"]
        if doc_id != entry["document_id"] or not SHA256.fullmatch(digest) or not title:
            raise unavailable()
        ticker, separator, period = title.partition(" · ")
        disclosure = entry.get("disclosure") or {}
        provenance = disclosure.get("source")
        company_name = disclosure.get("company_name")
        documents.append(
            dict(
                document_id=doc_id,
                sha256=digest,
                title=title,
                ticker=ticker if separator else None,
                period=period or None,
                provenance=(
                    provenance if provenance in {"ssc", "hnx", "cafef"}
                    else "research_bundle"
                ),
                status="ready",
            )
        )
        if isinstance(company_name, str) and company_name.strip():
            documents[-1]["company_name"] = company_name.strip()
        elif aliases := COMPANY_ALIASES.get(ticker):
            documents[-1]["company_name"] = aliases[0]
        if isinstance(period_end := disclosure.get("period_end"), str):
            documents[-1]["period_end"] = period_end
        if display_scope := catalog_report_scope(period or title, disclosure.get("report_scope")):
            documents[-1]["catalog_scope"] = display_scope
        if provenance == "cafef" and disclosure.get("report_scope") == "combined":
            documents[-1]["report_scope"] = "combined"
        previous = disclosure.get("replaces_sha256")
        if provenance == "cafef" and isinstance(previous, str) and SHA256.fullmatch(previous):
            documents[-1]["replaces_sha256"] = previous
    current_ids = {doc["document_id"] for doc in current_report_documents(documents)}
    for doc in documents:
        doc["catalog_current"] = doc["document_id"] in current_ids
    return documents


class FinancialReports:
    def __init__(self, settings: Settings, factory: Callable[[], Any] | None = None):
        self.settings = settings
        self._factory = factory or self._new_worker
        self._bundle = settings.financial_reports_bundle
        self._client: Any = None
        self._pool_deadline_path: Path | None = None
        self._generation = 0
        self._serving_instance = uuid4().hex
        self._work = Lock()
        self._state = Lock()
        self._turns: dict[str, ReportTurn] = {}
        self._startup_state = "cold"
        self._exact = None
        self._legacy_exact = None
        self._source_history = None
        if self.enabled and settings.financial_reports_source_history is not None:
            self._source_history = FinancialSourceHistory(
                settings.financial_reports_source_history,
                pdf_cache_dir=settings.financial_reports_pdf_cache_dir,
            )
        if self.enabled and self._bundle and settings.financial_reports_exact_index:
            try:
                self._exact = ExactLookup(
                    self._bundle.resolve(), settings.financial_reports_exact_index,
                    settings.financial_reports_exact_index_sha256,
                )
            except (OSError, ValueError, KeyError, TypeError):
                logger.warning("Financial lookup index unavailable; using report worker")
        legacy_bundle = settings.financial_reports_legacy_bundle
        legacy_index = settings.financial_reports_legacy_exact_index
        legacy_sha = settings.financial_reports_legacy_exact_index_sha256
        if self.enabled and legacy_bundle and legacy_index:
            try:
                if (legacy_bundle == self._bundle
                        and legacy_index == settings.financial_reports_exact_index
                        and legacy_sha == settings.financial_reports_exact_index_sha256):
                    self._legacy_exact = self._exact
                else:
                    self._legacy_exact = ExactLookup(legacy_bundle.resolve(), legacy_index, legacy_sha)
            except (OSError, ValueError, KeyError, TypeError):
                logger.warning("Baseline financial lookup unavailable for older conversation sources")

    @property
    def enabled(self) -> bool:
        return self.settings.financial_reports_enabled

    @property
    def unified_chat_enabled(self) -> bool:
        return self.enabled and self.settings.financial_reports_unified_chat_enabled

    @property
    def ai_dialogue_enabled(self) -> bool:
        return self.settings.financial_reports_ai_dialogue_enabled

    def _enabled(self) -> None:
        if not self.enabled:
            raise ReportError(404, "FINANCIAL_REPORTS_DISABLED")

    def _root(self) -> Path:
        if self._bundle is None:
            raise unavailable()
        return self._bundle.resolve()

    def _catalog_release(self, documents: list[dict]) -> dict:
        pdfs = {doc["document_id"]: doc["sha256"] for doc in documents}
        source_sha = self._exact.manifest_hash
        exact_sha = self.settings.financial_reports_exact_index_sha256
        shadow = os.environ.get("BCTC_R2_QDRANT_MODE") == "shadow"
        manifest_sha = os.environ["BCTC_R2_QDRANT_INVENTORY_SHA256"] if shadow else None
        collection = None
        if shadow:
            collection = validate_vector_manifest(
                Path(os.environ["BCTC_R2_QDRANT_INVENTORY"]), manifest_sha, self._root(),
                source_sha, exact_sha, pdfs,
            )
        identity = make_serving_identity(
            source_sha, exact_sha, pdfs,
            release_id=self.settings.financial_reports_serving_release_id,
            shadow_backend="qdrant" if shadow else None, vector_collection=collection,
            vector_manifest_sha256=manifest_sha,
        )
        return {**identity, "serving_instance": self._serving_instance}

    def catalog(self) -> dict:
        if not self.enabled:
            return dict(enabled=False, documents=[])
        try:
            raw = (self._root() / REPORT_CATALOG_MANIFEST).read_bytes()
            documents = registered_catalog_documents(raw)
            with self._state:
                startup_state = self._startup_state
            result = dict(enabled=True, documents=documents, worker_startup=startup_state)
            if (isinstance(self._exact, ExactLookup)
                    and hashlib.sha256(raw).hexdigest() == self._exact.manifest_hash):
                for document in documents:
                    if "period_end" not in document and (end := indexed_report_end(
                        self._exact.documents.get(document["document_id"]), document["sha256"],
                    )):
                        document["period_end"] = end
                result["catalog_release"] = self._catalog_release(documents)
            return result
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise unavailable() from None

    def operations_catalog(self) -> dict:
        """Read the catalog and reader liveness without opening a worker session."""
        catalog = self.catalog()
        startup = catalog.get("worker_startup")
        status = startup
        if startup == "ready":
            # The pinned reader client exposes its child as a Popen handle.
            process = getattr(self._client, "_process", None)
            try:
                status = None if process is None else (
                    "ready" if process.poll() is None else "unavailable"
                )
            except (AttributeError, OSError):
                status = None
        return {**catalog, "worker_status": status}

    def _document(self, doc_id: str) -> dict:
        for doc in self.catalog()["documents"]:
            if doc["document_id"] == doc_id:
                return doc
        raise ReportError(404, "FINANCIAL_REPORT_NOT_FOUND")

    def _new_worker(self) -> Any:
        root = self._root()
        python = self.settings.financial_reports_python
        key = self.settings.financial_reports_gemini_api_key.get_secret_value().strip()
        pool_environment = worker_pool_environment(self.settings)
        if not key and pool_environment:
            key = json.loads(pool_environment["FINAGENT_GEMINI_POOL_CONFIG"])[0]["key"]
        key = key or self.settings.gemini_api_key.strip()
        if python is None or not key:
            raise unavailable()
        # Load the standalone client without changing sys.path or caching a
        # bytecode file alongside the pinned research sources.
        client_class = run_path(str(root / "integration/client.py"))["FinAgentClient"]
        runtime = root / "workspace/finagent_v1_1/.runtime_cache/handoff" / uuid4().hex
        if pool_environment:
            runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._pool_deadline_path = runtime / "pool-deadline.json"
            pool_environment["FINAGENT_GEMINI_POOL_DEADLINE_FILE"] = str(self._pool_deadline_path)
        cpu_environment = {}
        if threads := self.settings.financial_reports_worker_cpu_threads:
            cpu_environment = {
                "OMP_NUM_THREADS": str(threads),
                "MKL_NUM_THREADS": str(threads),
                "CUDA_VISIBLE_DEVICES": "-1",
            }
        return client_class(
            python,
            root,
            runtime_dir=runtime,
            env={
                "GEMINI_API_KEY": key,
                **pool_environment,
                **cpu_environment,
                "HF_HUB_OFFLINE": "1",
                "TRANSFORMERS_OFFLINE": "1",
                "HF_HUB_DISABLE_TELEMETRY": "1",
                "TOKENIZERS_PARALLELISM": "false",
                "FINAGENT_INTERACTIVE_PROVIDER_TIMEOUT": str(
                    min(18, self.settings.financial_reports_answer_wait_seconds / 2.5)
                ),
            },
        )

    def _drop_worker(self) -> None:
        client, self._client = self._client, None
        self._pool_deadline_path = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _set_startup(self, state: str) -> None:
        with self._state:
            self._startup_state = state

    def _ensure_worker(self) -> None:
        if self._client is not None:
            return
        self._set_startup("warming")
        try:
            with financial_stage("startup"):
                self._client = self._factory()
            self._generation += 1
        except Exception:
            self._set_startup("unavailable")
            raise unavailable() from None
        self._set_startup("ready")

    def prewarm(self) -> None:
        """Load the persistent worker without generating a financial answer."""
        try:
            with self._operation():
                self._ensure_worker()
        except ReportError:
            # The catalog exposes startup failure; the legacy API remains available.
            return

    def close(self) -> None:
        with self._work:
            self._drop_worker()
            with self._state:
                self._turns.clear()
                self._startup_state = "cold"

    @contextmanager
    def _operation(self) -> Iterator[None]:
        self._enabled()
        waiting = report_wait.get()
        acquired = self._work.acquire(blocking=False)
        # Give Chat time to wait for prewarm / an earlier turn. Leave a small
        # margin to report BUSY before the outer timeout. No worker consumed
        # the user's clarification in this case, so it is safe to retry.
        while waiting and not acquired:
            _ensure_waiting()
            remaining = waiting[0] - monotonic() - 0.1
            if remaining <= 0:
                break
            acquired = self._work.acquire(timeout=min(0.25, remaining))
        if not acquired:
            with self._state:
                warming = self._startup_state == "warming"
            if warming:
                raise ReportError(429, "FINANCIAL_REPORT_WORKER_WARMING")
            raise ReportError(429, "FINANCIAL_REPORT_WORKER_BUSY")
        try:
            _ensure_waiting()
            yield
        finally:
            self._work.release()

    def _call(self, method: str, *args: Any, start: bool = False) -> dict:
        # All callers hold _work. A disconnected HTTP client never frees the
        # slot before the synchronous worker call ends, and we never retry it.
        waiting = report_wait.get()
        _ensure_waiting()
        if self._client is None:
            if not start:
                raise ReportError(410, "FINANCIAL_REPORT_SESSION_EXPIRED")
            self._ensure_worker()
        _ensure_waiting()
        if waiting and method in _WORKER_PROGRESS:
            report_progress("financial", "running", _WORKER_PROGRESS[method])
        if self._pool_deadline_path is not None:
            remaining = remaining_budget(self.settings.financial_reports_answer_wait_seconds)
            if waiting:
                remaining = min(remaining, waiting[0] - monotonic())
            if remaining <= 0:
                raise ReportError(504, "FINANCIAL_REPORT_WORKER_TIMEOUT")
            path = self._pool_deadline_path
            staging = path.with_suffix(".tmp")
            try:
                descriptor = os.open(staging, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump({"deadline_epoch": time() + remaining}, stream)
                staging.replace(path)
            except OSError:
                raise unavailable() from None
        try:
            with financial_stage(f"worker.{method}"):
                response = getattr(self._client, method)(*args)
            status, payload = response["http_status"], response["payload"]
            if type(status) is not int or not isinstance(payload, dict):
                raise ValueError
        except Exception:
            self._drop_worker()
            self._set_startup("unavailable")
            raise unavailable() from None
        if status != 200:
            code = {
                404: "FINANCIAL_REPORT_NOT_FOUND",
                409: "FINANCIAL_REPORT_REVISION_CHANGED",
                410: "FINANCIAL_REPORT_SESSION_EXPIRED",
                422: "FINANCIAL_REPORT_INPUT_NOT_ACCEPTED",
                429: "FINANCIAL_REPORT_WORKER_BUSY",
                504: "FINANCIAL_REPORT_WORKER_TIMEOUT",
            }.get(status)
            if code:
                raise ReportError(status, code)
            raise unavailable()
        return payload

    def _read(self, owner: str, turn_id: str) -> ReportTurn:
        self._enabled()
        with self._state:
            turn = self._turns.get(turn_id)
            if turn is None or turn.owner != owner or turn.expires <= monotonic():
                raise ReportError(404, "FINANCIAL_REPORT_TURN_NOT_FOUND")
            return turn

    def _save(self, turn_id: str, turn: ReportTurn) -> dict:
        now = monotonic()
        with self._state:
            _ensure_waiting()
            self._turns = {k: t for k, t in self._turns.items() if t.expires > now and k != turn_id}
            if len(self._turns) >= MAX_TURNS:
                del self._turns[next(iter(self._turns))]
            turn.expires = now + TURN_TTL
            self._turns[turn_id] = turn
        if self._source_history is not None and turn.owner.startswith("conversation:"):
            self._remember_sources(turn_id, turn)
        return turn.public

    def _remember_sources(self, turn_id: str, turn: ReportTurn) -> None:
        exact, history = self._exact, self._source_history
        citations = [*turn.public.get("candidate_sources", ()), *turn.public.get("citations", ())]
        if (history is None or not isinstance(exact, ExactLookup) or not citations
                or not isinstance(turn, (Turn, ExactTurn, RelatedTurn))):
            return
        try:
            document = self._document(turn.document)
            pdf = exact.registered_pdf(document)
            sources = {}
            for citation in citations:
                identity = citation["source_id"]
                row = turn.sources.get(identity) if isinstance(turn, ExactTurn) else None
                if row is None:
                    row = self._history_row(exact, document, citation)
                sources[identity] = {key: row[key] for key in ("page", "box", "table_box") if key in row}
            turn.public["document_sha256"] = pdf["sha256"]
            history.save(turn.owner, turn_id, turn.public["revision"], turn.document,
                         exact.pdf_root, pdf, sources)
        except (ReportError, sqlite3.Error, OSError, ValueError, KeyError, TypeError):
            logger.warning("Could not persist financial source history")

    @staticmethod
    def _history_row(exact: ExactLookup, document: dict, citation: dict) -> dict:
        identity, page, quote = citation["source_id"], citation["page"], citation["quote"]
        entry = exact.documents.get(document["document_id"], {})
        for row_kind in ("rows", "duration_rows"):
            for indexed in entry.get(row_kind, ()):
                anchor = indexed.get("source_id"), indexed.get("page"), indexed.get("quote")
                if anchor == (identity, page, quote):
                    return indexed
        try:
            box = registered_source_box(exact, document, identity, page, quote)
        except (OSError, ValueError, KeyError, TypeError):
            box = None
        return {"page": page, "box": box}

    def _archived_source(self, owner: str, turn_id: str, revision: int | None,
                         source_id: str | None = None):
        if self._source_history is None or revision is None or not owner.startswith("conversation:"):
            return None
        try:
            return self._source_history.get(owner, turn_id, revision, source_id)
        except (sqlite3.Error, OSError, ValueError, RuntimeError, KeyError, TypeError):
            raise unavailable() from None

    def legacy_source(self, public: dict, source_id: str | None = None):
        """Use an already-authorized conversation response and the immutable baseline only."""
        self._enabled()
        exact = self._legacy_exact
        if exact is None:
            raise ReportError(404, "FINANCIAL_REPORT_TURN_NOT_FOUND")
        document_id = public.get("document_id")
        entry = exact.documents.get(document_id)
        if not entry or public.get("document_sha256", entry["sha256"]) != entry["sha256"]:
            raise ReportError(404, "FINANCIAL_REPORT_TURN_NOT_FOUND")
        document = {"document_id": document_id, "sha256": entry["sha256"]}
        citations = [*public.get("citations", ()), *public.get("candidate_sources", ())]
        cache_dir = self.settings.financial_reports_pdf_cache_dir
        try:
            pdf = exact.registered_pdf(document)
            if source_id is None and citations:
                return exact.pdf(pdf, cache_dir=cache_dir)
            citation = next(
                (item for item in citations if item.get("source_id") == source_id), None,
            )
            if citation is not None:
                row = self._history_row(exact, document, citation)
                return exact.source({**pdf, **row}, cache_dir=cache_dir)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            raise unavailable() from None
        raise ReportError(404, "FINANCIAL_REPORT_SOURCE_NOT_FOUND")

    def get_turn(self, owner: str, turn_id: str) -> dict:
        return self._read(owner, turn_id).public

    def has_verified_narrative(self, owner: str, document_id: str, public: dict) -> bool:
        """Check that the answer rendered by the host still has its literal source proof."""
        try:
            turn = self._read(owner, public["turn_id"])
            citations = tuple((item["source_id"], item["page"], item["quote"])
                              for item in public["citations"])
        except (ReportError, KeyError, TypeError):
            return False
        if not (
            isinstance(turn, NarrativeTurn) and turn.document == document_id == public.get("document_id")
            and public.get("revision") == 1 and public.get("answer") == turn.verified_answer
            and citations == turn.verified_citations
            and all(set(item) == {"source_id", "page", "quote"} for item in public["citations"])
            and not public.get("claims")
        ):
            return False
        if isinstance(turn, CapitalContributionTurn):
            return public.get("status") == ("draft" if turn.proof.complete else "partial")
        # A source sentence can disclose a date, a rate, or the denomination
        # of a security. Accounting amounts still need amount/column proof.
        literary = turn.verified_answer
        if subject := turn.face_value_subject:
            literal_lines = {
                line for _, _, quote in citations for line in quote.splitlines()
                if matches_reported_face_value_line(line, subject)
            }
            literary = "\n".join(
                line for line in literary.splitlines() if line.strip("“”") not in literal_lines
            )
        literary = re.sub(r"(?<!\w)[+−-]?\d+(?:[.,]\d+)*\s*%", "thuế suất", literary)
        return not has_numeric_claim(public, literary)

    def verified_disclosure_excerpts(self, owner: str, public: dict) -> list[dict]:
        """Expose only unchanged, highlighted passages from the persisted narrative turn."""
        if not self.has_verified_narrative(owner, public.get("document_id"), public):
            return []
        try:
            turn = self._read(owner, public["turn_id"])
        except ReportError:
            return []
        if not isinstance(turn, NarrativeTurn):
            return []
        citations = public["citations"]
        if not all((turn.sources.get(item["source_id"]) or {}).get("box") for item in citations):
            return []
        return citations

    def _active_session(self, turn: Turn) -> str:
        if self._client is None or turn.generation != self._generation:
            raise ReportError(410, "FINANCIAL_REPORT_SESSION_EXPIRED")
        return turn.session

    def _unbound(
        self, owner: str, turn_id: str, question: str, revision: int, *,
        prompt: str | None = None, needs_edition: bool = False, notice: str | None = None,
        requested_date: str | None = None,
        dialogue: list[dict] | None = None, selected_document: str | None = None,
    ) -> dict:
        if not (prompt or notice):
            raise unavailable()
        public = dict(
            turn_id=turn_id, document_id=None, revision=revision,
            status="clarify" if prompt else "insufficient_evidence",
            answer=prompt or notice, options=[], citations=[],
        )
        if prompt:
            public["clarification_kind"] = "ai_report_dialogue" if dialogue else "report_selection"
        return self._save(
            turn_id, UnboundTurn(
                owner, question, needs_edition, public, requested_date, dialogue, selected_document,
            ),
        )

    def ask_with_ai(
        self, owner: str, document: str | None, question: str, previous: str | None,
    ) -> dict:
        self._enabled()
        dialogue = []
        if previous:
            prior = self._read(owner, previous)
            if previous_document := prior.public.get("document_id"):
                dialogue.append({"role": "assistant", "text": prior.public["answer"][:1600]})
                document = document or previous_document
        dialogue.append({"role": "user", "text": question})
        return self._answer_ai_dialogue(owner, uuid4().hex, 1, dialogue, document)

    def _ai_timeout(self, cap: float = 23) -> float:
        _ensure_waiting()
        waiting = report_wait.get()
        available = min(cap, waiting[0] - monotonic() - 0.5) if waiting else cap
        return max(0.01, remaining_budget(available))

    def _answer_ai_dialogue(
        self, owner: str, turn_id: str, revision: int, dialogue: list[dict], selected: str | None,
    ) -> dict:
        catalog = self.catalog()["documents"]
        documents = [doc for doc in catalog if doc["status"] == "ready"]
        if selected:
            documents = [doc for doc in documents if doc["document_id"] == selected]
        fields = ("document_id", "ticker", "company_name", "period", "period_end")
        context = [{key: doc[key] for key in fields if key in doc} for doc in documents]
        report_progress("financial", "running", "Đang phân tích câu hỏi và ngữ cảnh báo cáo")
        try:
            for attempt in range(2):
                try:
                    intent = financial_ai_dialogue.interpret(
                        self.settings, dialogue, context, selected, timeout=self._ai_timeout(),
                    )
                    break
                except ValueError:
                    if attempt:
                        raise
        except GeminiRateLimitError:
            raise ReportError(429, "FINANCIAL_REPORT_AI_RATE_LIMITED") from None
        except TimeoutError:
            raise ReportError(504, "FINANCIAL_REPORT_AI_INTERPRETATION_TIMEOUT") from None
        except GeminiUnavailable:
            raise ReportError(503, "FINANCIAL_REPORT_AI_UNAVAILABLE") from None
        except (ValueError, TypeError) as error:
            logger.info("Financial AI interpretation failed: %s", type(error).__name__)
            raise ReportError(503, "FINANCIAL_REPORT_AI_PLAN_INVALID") from None
        report_progress("financial", "running", "Đã xác định yêu cầu báo cáo")
        intent = financial_ai_dialogue.keep_explicit_scope(intent, dialogue)
        intent = financial_ai_dialogue.source_unit(intent, dialogue)
        if intent.action == "lookup":
            latest_user = next(
                item["text"] for item in reversed(dialogue) if item["role"] == "user"
            )
            if known_day := (exact_date_option(latest_user)
                             or single_lookup_date(latest_user, documents)):
                day, month, year = map(int, known_day.split("/"))
                intent = intent.model_copy(update={"day": date(year, month, day)})
        original = next(item["text"] for item in dialogue if item["role"] == "user")
        if intent.action == "clarify" and intent.message:
            earlier = [
                item["text"] for item in dialogue if item["role"] == "assistant"
            ]
            if len(earlier) >= 2 or earlier and fold(intent.message) == fold(earlier[-1]):
                return self._unbound(
                    owner, turn_id, original, revision,
                    notice="Mình chưa xác định được báo cáo phù hợp từ thông tin đã gửi.",
                )
            return self._unbound(
                owner, turn_id, original, revision, prompt=intent.message,
                dialogue=[*dialogue[-9:], {"role": "assistant", "text": intent.message}],
                selected_document=selected,
            )
        if intent.action == "lookup" and isinstance(self._exact, ExactLookup):
            from app.integrations.financial_publication_validator import registered_source_rows

            lookup = financial_ai_dialogue.verified_lookup(
                self._exact, documents, intent,
                source_rows=lambda document: registered_source_rows(self, document),
            )
            if lookup:
                document, row = lookup
                return self._write_verified_cell(owner, turn_id, revision, dialogue, document, row)
        if intent.action in {"narrative", "worker"}:
            document = next(
                (doc for doc in documents if doc["document_id"] == intent.document_id
                 and (not intent.ticker or doc["ticker"] == intent.ticker)), None,
            )
            if document and intent.scope != "unspecified":
                description = fold(document.get("period") or "")
                if (document.get("report_scope") == "combined"
                        or "hop nhat" in description and intent.scope == "separate"
                        or ("rieng" in description or "cong ty me" in description)
                        and intent.scope == "consolidated"):
                    document = None
            if document and intent.question:
                if intent.action == "narrative" and isinstance(self._exact, ExactLookup):
                    try:
                        passage = find_registered_disclosure(self._exact, document, original)
                    except (OSError, ValueError, KeyError, TypeError):
                        passage = None
                    if passage:
                        return self._write_verified_disclosure(
                            owner, turn_id, revision, dialogue, document, passage,
                        )
                with self._operation():
                    document_id = document["document_id"]
                    self._ensure_worker()
                    methods = getattr(self._client, "ready", {}).get("methods", ())
                    if (
                        "interpret_explicit" in methods
                        and (intent.action == "narrative"
                             or self._is_explicit_disclosure(document_id, original))
                    ):
                        interpreted = self._call("interpret_explicit", document_id, intent.question)
                    else:
                        interpreted = self._call(
                            "interpret", document_id, intent.question, None, start=True,
                        )
                    public = self._finish(
                        owner, turn_id, document_id, interpreted, public_revision=revision,
                    )
                if public["status"] in {"draft", "partial"}:
                    public["ai_processing"] = {
                        "interpretation": "gemini", "answer": "report_worker",
                    }
                return public
        notice = intent.message if intent.action == "unavailable" and intent.message else (
            "Mình chưa xác minh được số liệu đúng chỉ tiêu, kỳ và phạm vi trong báo cáo hiện có."
        )
        return self._unbound(owner, turn_id, original, revision, notice=notice)

    def _write_verified_cell(self, owner, turn_id, revision, dialogue, document, row) -> dict:
        exact = self._exact
        document_id = document["document_id"]
        period = date.fromisoformat(row["day"]).strftime("%d/%m/%Y")
        if start := row.get("period_start"):
            period = f"{date.fromisoformat(start):%d/%m/%Y}–{period}"
        heading = " ".join(row["heading"].strip("* ").split())
        if heading.isupper():
            heading = heading.capitalize()
        fact = {
            "company": document["ticker"],
            "metric": row["label"].capitalize() if row["label"].isupper() else row["label"],
            "date": period,
            "amount": row["quote"],
            "unit": {"vnd": "đồng", "million_vnd": "triệu đồng"}[row["unit"]],
            "scope": {"consolidated": "hợp nhất", "separate": "riêng"}.get(row.get("scope")),
            "statement": heading,
        }
        try:
            source = exact.lookup_source(document, row, "")
        except (OSError, ValueError, KeyError):
            raise unavailable() from None
        citation = source["citation"]
        citation["metric"] = fact["metric"]
        question = "\n".join(item["text"] for item in dialogue if item["role"] == "user")
        report_progress("financial", "running", "Đang tìm các đoạn liên quan trong PDF")
        passages = self._registered_passages(document, row, question)
        answer, notice = None, None
        validation_code = None
        try:
            if passages:
                report_progress("financial", "running", "AI đang diễn đạt từ ô nguồn đã kiểm")
                answer = financial_ai_dialogue.write_answer(
                    self.settings, dialogue, fact, passages, timeout=self._ai_timeout(),
                )
            else:
                notice = "Chưa đọc được các đoạn PDF để soạn câu trả lời."
        except GeminiRateLimitError:
            notice = "Dịch vụ AI đang bị giới hạn lượt gọi ở bước soạn câu trả lời."
        except TimeoutError:
            notice = "Đã hết thời gian soạn câu trả lời."
        except GeminiUnavailable:
            notice = "Dịch vụ AI tạm gián đoạn ở bước soạn câu trả lời."
        except (ValueError, TypeError) as error:
            validation_code = getattr(error, "code", "invalid_answer")
            logger.info("Financial AI composition failed: %s", validation_code)
            notice = "Câu trả lời chưa qua đối chiếu với ô nguồn."
        if answer:
            citation["claim_text"] = answer
            report_progress("financial", "running", "Đã đối chiếu câu trả lời với ô PDF")
        public = dict(
            turn_id=turn_id, document_id=document_id, revision=revision,
            status="draft" if answer else "partial",
            answer=answer or f"{notice} Số liệu đã xác minh nằm bên dưới.",
            options=[], citations=[citation],
            ai_processing={"interpretation": "gemini", "answer": "gemini" if answer else None,
                           "pdf_passages": len(passages), "evidence": "cell"},
        )
        if not answer:
            public["verified_fact"] = {**fact, "source_id": citation["source_id"]}
            if validation_code:
                public["ai_processing"]["validation_code"] = validation_code
        return self._save(
            turn_id, ExactTurn(owner, document_id, {row["source_id"]: source}, public),
        )

    def _write_verified_disclosure(self, owner, turn_id, revision, dialogue, document, row) -> dict:
        document_id = document["document_id"]
        source = self._exact.registered_pdf(document)
        self._exact.pdf(source)
        source.update(page=row["page"], box=row["box"])
        question = "\n".join(item["text"] for item in dialogue if item["role"] == "user")
        passages = self._registered_passages(document, {**row, "label": ""}, question)
        report_progress("financial", "running", "AI đang diễn giải đoạn thuyết minh PDF")
        try:
            answer = financial_ai_dialogue.write_disclosure(
                self.settings, dialogue, row["quote"], passages,
                report_title=document["title"], timeout=self._ai_timeout(),
            )
        except (GeminiUnavailable, GeminiRateLimitError, TimeoutError, ValueError, TypeError):
            answer = None
        citation = {key: row[key] for key in ("source_id", "page", "quote")}
        citation["claim_text"] = answer
        public = dict(
            turn_id=turn_id, document_id=document_id, revision=revision,
            status="draft" if answer else "partial", options=[], citations=[citation],
            answer=answer or "Chưa hoàn tất diễn giải. Bạn có thể mở đoạn thuyết minh PDF.",
            ai_processing={"interpretation": "gemini", "answer": "gemini" if answer else None,
                           "pdf_passages": len(passages), "evidence": "passage"},
        )
        return self._save(
            turn_id, ExactTurn(owner, document_id, {row["source_id"]: source}, public),
        )

    def _evidence_catalog(self, document: str) -> tuple[Path, dict, list[dict]]:
        workspace = (self._root() / "workspace/finagent_v1_1").resolve()
        raw = (workspace / "configs/pilot_source_manifest.json").read_bytes()
        if self._exact is not None and hashlib.sha256(raw).hexdigest() != self._exact.manifest_hash:
            raise ValueError("Financial source manifest does not match its registration")
        entry = json.loads(raw)["documents"][document]
        chunks = _registered_artifact(workspace, entry, "chunks_path", ".jsonl")
        return workspace, entry, [json.loads(line) for line in chunks.splitlines()]

    def _evidence_passages(self, document, chunks, workspace, entry, question, anchor):
        tables = None
        passages, remaining = [], _EVIDENCE_CHAR_LIMIT
        for chunk in chunks:
            _ensure_waiting()
            content, block = chunk["content"].strip(), chunk.get("block_id")
            is_table = chunk.get("source_type") == "table" or content.startswith("<table")
            passage = {"document_id": document, "page": chunk["page"]}
            if isinstance(identity := chunk.get("chunk_id"), str) and IDENTITY.fullmatch(identity):
                passage["source_id"] = identity
            if is_table:
                if not isinstance(block, str) or not IDENTITY.fullmatch(block):
                    continue
                limit = min(remaining, _TABLE_CHAR_LIMIT)
                if len(content) > limit:
                    if tables is None:
                        try:
                            raw = _registered_artifact(workspace, entry, "tables_path", ".json")
                            tables = {
                                (table["table_id"], table["page"]): table
                                for table in json.loads(raw)["tables"]
                            }
                        except (OSError, ValueError, KeyError, TypeError):
                            tables = {}
                    if not (table := tables.get((block, chunk["page"]))):
                        continue
                    content, positions = _compact_table(table, question, anchor, limit)
                    if not content:
                        continue
                    passage["row_indices"] = positions
                passage["table_id"] = block
                if anchor.get("table_id") == block and anchor["page"] == chunk["page"]:
                    for key in ("heading", "unit", "unit_quote", "column_label", "column_labels"):
                        if anchor.get(key):
                            passage[key] = anchor[key]
            else:
                content = content[:min(remaining, _TEXT_CHAR_LIMIT)]
            if not content:
                continue
            remaining -= len(content)
            passages.append({**passage, "quote": content})
        return passages

    def _registered_passages(self, document, row, question: str) -> list[dict]:
        """Rank pinned passages while preserving the verified cell's table structure."""
        try:
            document_id = document["document_id"]
            workspace, entry, chunks = self._evidence_catalog(document_id)
            terms = _evidence_terms(question + " " + row["label"])
            nearby = [
                item for item in chunks
                if isinstance(item.get("page"), int) and isinstance(item.get("content"), str)
            ]

            def rank(item):
                same_page = item["page"] == row["page"]
                return (
                    same_page and bool(row.get("table_id"))
                    and row["table_id"] == item.get("block_id"), same_page,
                    len(terms & _evidence_terms(item["content"])), -abs(item["page"] - row["page"]),
                )

            nearby.sort(key=rank, reverse=True)
            return self._evidence_passages(document_id, nearby[:5], workspace, entry, question, row)
        except (OSError, ValueError, KeyError, TypeError):
            return []

    @staticmethod
    def _edition_prompt(question: str) -> str:
        if has_requested_scope(question):
            return "Bạn muốn xem kỳ nào? Bạn có thể nhập ngày kết thúc kỳ hoặc chọn kỳ mới nhất."
        return ROUTING_PROMPTS[EDITION_REQUIRED]

    def _exact_answer(
        self, owner: str, turn_id: str, document: str, question: str,
        *, revision: int = 1, confirmed_date: str | None = None,
    ) -> dict | None:
        if self._exact is None:
            return None
        try:
            selected = self._document(document)
            missing = []
            source = self._exact.find(question, selected, confirmed_date)
            if source is not None:
                answer, sources = source["answer"], [source]
            elif confirmed_date is None and (pair := self._exact.pair(question, selected)):
                answer, sources = pair
            elif (
                confirmed_date is None and isinstance(self._exact, ExactLookup)
                and (parts := independent_lookup_parts(self._exact, question, selected))
            ):
                answer, sources, missing = parts["answer"], parts["sources"], parts["missing"]
            else:
                return None
        except (OSError, ValueError, KeyError, TypeError):
            return None
        public = dict(
            turn_id=turn_id, document_id=document, revision=revision,
            status="partial" if missing else "draft",
            answer=answer, options=[], citations=[source["citation"] for source in sources],
        )
        if missing:
            public["coverage"] = {
                "verified_parts": len(sources), "unverified_requested_parts": missing,
            }
        by_id = {source["citation"]["source_id"]: source for source in sources}
        return self._save(turn_id, ExactTurn(owner, document, by_id, public))

    def answer_registered_cell(
        self, owner: str, document: str, source_id: str, *, include_source_catalog: bool = False,
        allow_unstated_unit: bool = False,
    ) -> dict | None:
        """Publish one server-selected pinned cell without re-parsing prose.

        Only the typed internal adapter calls this method. The source identity
        is looked up again in the registered index and its PDF bytes checked;
        no value, unit, citation address or permissions come from the caller.
        """
        self._enabled()
        exact = self._exact
        if exact is None or not exact._registered():
            return None
        selected = self._document(document)
        entry = exact.documents.get(document)
        if not entry or entry.get("sha256") != selected["sha256"]:
            return None
        rows = [row for kind in ("rows", "duration_rows") for row in entry.get(kind, [])
                if row.get("source_id") == source_id]
        if not rows and include_source_catalog:
            from app.integrations.financial_publication_validator import registered_source_rows

            rows = [
                row for row in registered_source_rows(self, selected)
                if row.get("source_id") == source_id and row.get("period_status") == "VERIFIED"
            ]
        if (
            len(rows) != 1 or not (row := rows[0]).get("box") or not row.get("table_box")
            or not exact._valid_cell(row)
        ):
            return None
        units = {"vnd": "đồng", "million_vnd": "triệu VND"}
        unit = units.get(row.get("unit"))
        unstated = False
        if allow_unstated_unit and include_source_catalog:
            from app.integrations.financial_publication_validator import is_unstated_note_cell

            unstated = is_unstated_note_cell(row)
        if (not unit and not unstated) or not row.get("day"):
            return None
        if row.get("period_start"):
            period = f"từ {row['period_start']} đến {row['day']}"
        elif row.get("duration_months"):
            period = f"lũy kế {row['duration_months']} tháng kết thúc ngày {row['day']}"
        else:
            period = f"tại ngày {row['day']}"
        display_value = f"{row['quote']} {unit}" if unit else f"{row['quote']} (số in trên bảng)"
        answer = (f"{row['label']} của {selected.get('ticker') or selected['title']} "
                  f"{period}: {display_value}. "
                  f"Nguồn: {row['heading']}.")
        source = exact._source_row(row, entry, answer, row["heading"])
        exact.pdf(source)
        turn_id = uuid4().hex
        public = dict(turn_id=turn_id, document_id=document, revision=1, status="draft",
                      answer=answer, options=[], citations=[source["citation"]])
        return self._save(turn_id, ExactTurn(owner, document, {source_id: source}, public))

    def lookup_passages(self, document: str, question: str) -> list[dict]:
        """Read the registered PDF's Top 5 without requesting a second model draft."""
        self._enabled()
        with self._operation():
            _ensure_waiting()
            data = self._call("search", document, question, 5)
        result = data.get("result")
        if data.get("document_id") != document or not isinstance(result, dict):
            raise unavailable()
        return _candidate_sources(result, document)

    def lookup_evidence(self, document: str, question: str) -> list[dict]:
        """Use search to locate pinned passages; never send the clipped public previews."""
        self._enabled()
        with self._operation():
            data = self._call("search", document, question, 5, start=True)
        result = data.get("result")
        if data.get("document_id") != document or not isinstance(result, dict):
            raise unavailable()
        try:
            workspace, entry, chunks = self._evidence_catalog(document)
            if result.get("source_document_id") != entry["source_document_id"]:
                raise ValueError("Search result belongs to another registered source")
            by_id = {
                (chunk.get("chunk_id"), chunk.get("page")): chunk for chunk in chunks
                if isinstance(chunk.get("content"), str)
            }
            ranked = [
                chunk for hit in _candidate_hits(result, document)
                if (chunk := by_id.get((hit["source_id"], hit["page"]))) is not None
            ]
            passages = self._evidence_passages(document, ranked, workspace, entry, question, {})
            if correlation := _r2_trace_id(result):
                for passage in passages:
                    passage["_r2_trace_id"] = correlation
            return passages
        except (OSError, ValueError, KeyError, TypeError):
            raise unavailable() from None

    def _matches_narrative_scope(self, document, task, entry) -> bool:
        requested = task.constraints.scope
        if requested == "unspecified":
            return True
        registered_scope = self._document(document).get("report_scope")
        if registered_scope == "combined" or requested == "combined":
            return registered_scope == requested
        rows = [row for kind in ("rows", "duration_rows") for row in entry.get(kind, [])]
        scopes = {row["scope"] for row in rows if row.get("scope")}
        if scopes:
            return scopes == {requested}
        try:
            _, _, chunks = self._evidence_catalog(document)
        except (OSError, ValueError, KeyError, TypeError):
            return False
        # The registered cover can establish scope even if the numeric index has no rows.
        scope = next(
            (
                "consolidated" if match[1] == "hop nhat" else "separate"
                for chunk in chunks
                if type(chunk.get("page")) is int and 1 <= chunk["page"] <= 5
                and (match := _COVER_SCOPE.search(fold(_text(chunk.get("content")))))
            ),
            None,
        )
        return scope == requested

    def save_related_evidence(
        self, owner, document_id, task, passages, answer, *,
        status="insufficient_evidence", selected_ids=None, financial_stop="insufficient_evidence",
        request_context=None,
    ) -> dict:
        """Store grounded references independently of answer citations."""
        turn_id = uuid4().hex
        document = self._document(document_id)
        public = dict(
            turn_id=turn_id, document_id=document_id, revision=1, status=status, answer=answer,
            report_title=document.get("title"), report_period=document.get("period"),
            options=[], citations=[], financial_stop=financial_stop,
        )
        if request_context:
            public["request_context"] = request_context
        self._attach_related_references(public, task, passages, selected_ids)
        return self._save(turn_id, RelatedTurn(owner, document_id, public))

    def _attach_related_references(self, public, task, passages, selected_ids) -> None:
        document_id = public["document_id"]
        document = self._document(document_id)
        exact = self._exact
        entry = exact.documents.get(document_id) if exact and exact._registered() else None
        if (
            not passages or not entry or len(task.entities) != 1
            or task.entities[0].ticker != document.get("ticker")
            or task.constraints.document_id not in {None, document_id}
            or not self._matches_narrative_scope(document_id, task, entry)
        ):
            return
        edition_end = document.get("period_end") or (
            (entry.get("report_period") or {}).get("value") or {}
        ).get("end")
        requested_end = task.time_scope.date or task.time_scope.end
        selected = set(selected_ids or ())
        candidates = []
        for passage in passages:
            identity, page = passage.get("source_id"), passage.get("page")
            if (
                passage.get("document_id") != document_id or not isinstance(identity, str)
                or not IDENTITY.fullmatch(identity)
                or type(page) is not int or not 1 <= page <= 10000
                or (selected and identity not in selected)
            ):
                continue
            # A text note from a different edition cannot establish a requested numeric period.
            if requested_end and not passage.get("table_id") and edition_end != str(requested_end):
                continue
            preview, score = _reference_preview(task, passage)
            if preview:
                candidates.append((score, dict(source_id=identity, page=page, quote=preview)))
        references = {}
        seen = set()
        for _, passage in sorted(candidates, key=lambda item: item[0], reverse=True):
            content = " ".join(_reference_words(passage["quote"]))
            if content not in seen and passage["source_id"] not in references:
                seen.add(content)
                references[passage["source_id"]] = passage
            if len(references) == _REFERENCE_LIMIT:
                break
        if references:
            try:
                exact.pdf(exact.registered_pdf(document))
            except (OSError, ValueError, KeyError, TypeError):
                pass
            else:
                public.update(
                    candidate_sources=list(references.values()), candidate_pdf_available=True,
                )

    def ask_planned(
        self, owner: str, document: str, task: QueryTask, operands: tuple[QueryTask, ...] = (),
        *, original_question: str | None = None,
    ) -> dict:
        """Execute a confirmed source request through the worker's private intent ticket.

        This internal API accepts a typed, already resolved request. It does not
        invoke either the legacy prose router or the worker's AI classifier.
        The existing worker still creates its real session/revision, retrieves
        source material, drafts and validates citations through ``_finish``.
        It grants no document/turn/source access beyond the supplied owner.
        """
        self._enabled()
        if (
            not isinstance(task, QueryTask) or task.service != "financial"
            or task.operation not in {"narrative", "lookup", "calculate"} or task.missing_fields
            or len(task.entities) != 1
            or not task.interpreted_question.strip()
        ):
            raise ReportError(422, "FINANCIAL_REPORT_PLAN_CONTRACT_INVALID")
        selected = self._document(document)
        if (
            task.entities[0].ticker != selected.get("ticker")
            or task.constraints.document_id not in {None, document}
        ):
            raise ReportError(422, "FINANCIAL_REPORT_PLAN_SOURCE_CONSTRAINT_MISMATCH")
        window = task.time_scope
        if task.operation == "lookup" and not (
            window.date or (window.start and window.end)
        ):
            raise ReportError(422, "FINANCIAL_REPORT_PLAN_NUMERIC_PERIOD_UNRESOLVED")
        if task.operation == "calculate":
            order = task.parameters.operands or task.depends_on
            if (not task.parameters.formula or len(operands) != 2
                    or [item.task_id for item in operands] != order
                    or any(item.service != "financial" or item.missing_fields
                           or len(item.entities) != 1
                           or item.entities[0].ticker != task.entities[0].ticker
                           or item.constraints.document_id not in {None, document}
                           or not (item.time_scope.date or
                                   item.time_scope.start and item.time_scope.end)
                           for item in operands)):
                raise ReportError(422, "FINANCIAL_REPORT_PLAN_OPERANDS_UNRESOLVED")
        elif operands:
            raise ReportError(422, "FINANCIAL_REPORT_PLAN_CONTRACT_INVALID")
        exact = self._exact
        entry = (exact.documents.get(document) if exact and exact._registered() else None)
        if not isinstance(entry, dict) or entry.get("sha256") != selected["sha256"]:
            raise ReportError(422, "FINANCIAL_REPORT_PLAN_SOURCE_CONTEXT_UNRESOLVED")
        rows = [row for kind in ("rows", "duration_rows") for row in entry.get(kind, [])]
        scopes = {row.get("scope") for row in rows if row.get("scope")}
        requested_scope = task.constraints.scope
        scope_requires_read = task.operation == "narrative" and not scopes
        if selected.get("report_scope") == "combined" and requested_scope not in {
            "combined", "unspecified",
        }:
            raise ReportError(422, "FINANCIAL_REPORT_PLAN_SOURCE_CONSTRAINT_MISMATCH")
        if task.operation == "narrative" and selected.get("report_scope") == "combined":
            scopes = {"combined"}
        if (
            requested_scope != "unspecified" and scopes != {requested_scope}
            and not scope_requires_read
        ):
            raise ReportError(422, "FINANCIAL_REPORT_PLAN_SOURCE_CONSTRAINT_MISMATCH")
        # The planner can encode a named quarter as a date range. Those
        # calendar bounds select the edition; a heading may describe a YTD range.
        named_edition_window = False
        if (
            task.operation == "narrative" and task.constraints.document_id == document
            and window.kind in {"date_range", "calendar_period"}
            and (edition := requested_edition_dates(
                selected, original_question or task.interpreted_question,
            )) and edition[1] == window.end
        ):
            # A September filing can be called third-quarter or nine-month.
            # This equivalence binds the document for prose, never an amount column.
            closing = edition[1]
            named_edition_window = window.start == edition[0] or (
                (closing.month, closing.day) == (9, 30)
                and {window.start, edition[0]} == {
                    date(closing.year, 1, 1), date(closing.year, 7, 1),
                }
            )
        report_period = entry.get("report_period") or {}
        period = report_period.get("value") or {}
        witnesses = report_period.get("witnesses") or []
        if not any(
            isinstance(witness, dict) and witness.get("kind") == "CANONICAL_REPORT_COVER"
            and type(witness.get("page")) is int and witness["page"] >= 1
            and witness.get("source_unit_id")
            and witness.get("exact_quote")
            for witness in witnesses
        ):
            if (
                task.operation == "narrative" and selected.get("period_end")
                and task.constraints.document_id == document
            ):
                try:
                    edition_end = date.fromisoformat(selected["period_end"])
                except (ValueError, TypeError):
                    raise ReportError(
                        422, "FINANCIAL_REPORT_PLAN_SOURCE_CONTEXT_UNRESOLVED",
                    ) from None
                if (
                    window.kind in {"unspecified", "latest_available"}
                    or window.kind == "date" and window.date == edition_end
                    or named_edition_window
                ):
                    return self._search_registered_narrative(owner, selected, task)
                if window.kind in {"date", "date_range", "calendar_period"}:
                    raise ReportError(422, "FINANCIAL_REPORT_PLAN_SOURCE_CONSTRAINT_MISMATCH")
            raise ReportError(422, "FINANCIAL_REPORT_PLAN_SOURCE_CONTEXT_UNRESOLVED")
        try:
            end = date.fromisoformat(period["end"])
            start = date.fromisoformat(period.get("start") or period["end"])
        except (ValueError, KeyError, TypeError):
            raise ReportError(422, "FINANCIAL_REPORT_PLAN_SOURCE_CONTEXT_UNRESOLVED") from None
        if named_edition_window and start <= end and end == window.end and start != window.start:
            return self._search_registered_narrative(owner, selected, task)
        window = task.time_scope
        if task.operation == "narrative" and (
            start > end
            or (window.date is not None and window.date != end)
            or (window.start is not None and (window.start, window.end) != (start, end))
            or window.kind not in {"unspecified", "latest_available", "date",
                                   "date_range", "calendar_period"}
        ):
            raise ReportError(422, "FINANCIAL_REPORT_PLAN_SOURCE_CONSTRAINT_MISMATCH")
        if start > end:
            raise ReportError(422, "FINANCIAL_REPORT_PLAN_SOURCE_CONTEXT_UNRESOLVED")
        if task.operation == "lookup" and any(
            value is not None and value > end for value in (window.date, window.start, window.end)
        ):
            raise ReportError(422, "FINANCIAL_REPORT_PLAN_SOURCE_CONSTRAINT_MISMATCH")
        if task.operation == "narrative" and (
            (scope_requires_read and requested_scope != "unspecified") or task.constraints.section_ref
            or inventory_policy_scenario(original_question or task.interpreted_question)
        ):
            return self._search_registered_narrative(owner, selected, task)
        # Recheck the registered PDF, not merely its model-visible title.
        pdf_source = exact.registered_pdf(selected)
        exact.pdf(pdf_source)
        if task.operation == "narrative" and not task.constraints.section_ref:
            if scopes == {"separate"}:
                contributions = find_registered_capital_contributions(
                    exact, selected, original_question or task.interpreted_question,
                    start=start, closing=end,
                )
                if contributions:
                    return self._publish_capital_contributions(owner, selected, contributions, pdf_source)
            dividend = find_registered_stock_dividend(
                exact, selected, task.interpreted_question, original_question=original_question,
            )
            if dividend:
                return self._publish_stock_dividend(owner, selected, dividend, pdf_source)
        question = financial_question_from_task(task)
        # This is report-selection context, not a new user choice or numeric
        # operand interval. Explicit typed dates remain exactly as supplied.
        if task.operation == "narrative":
            question += (
                "\nNgữ cảnh tài liệu đã xác minh "
                "(metadata, không phải kỳ số liệu người dùng chọn): "
                f"báo cáo từ {start:%d/%m/%Y} đến {end:%d/%m/%Y}. "
                "Đọc đúng chính sách/thuyết minh được hỏi trong tài liệu này; "
                "không đổi thành tra cứu một con số kế toán. "
                "Trả lời trực tiếp, bằng tiếng Việt dễ đọc. Nếu có nhiều ý, "
                "trình bày mỗi ý được hỏi thành một đoạn ngắn theo đúng thứ tự, "
                "kèm nguồn hỗ trợ cho ý đó. Gộp nội dung trùng và nêu rõ phần "
                "chưa xác minh được từ nguồn."
            )
        elif task.operation == "calculate":
            question += f"\nPhép tính theo đúng thứ tự: {task.parameters.formula}."
            for index, operand in enumerate(operands, 1):
                question += f"\nToán hạng {index}: {financial_question_from_task(operand)}"
            question += "\nGiữ dấu âm, đơn vị và dẫn cả hai ô nguồn."
        try:
            with self._operation():
                _ensure_waiting()
                self._ensure_worker()
                methods = getattr(self._client, "ready", {}).get("methods", ())
                if "interpret_explicit" not in methods:
                    raise ReportError(503, "FINANCIAL_REPORT_PLANNED_PROTOCOL_UNAVAILABLE")
                interpreted = self._call("interpret_explicit", document, question)
                if interpreted.get("action") != "SEARCH":
                    raise ReportError(503, "FINANCIAL_REPORT_PLANNED_PROTOCOL_INVALID")
                public = self._finish(owner, uuid4().hex, document, interpreted)
        except ReportError as error:
            if task.operation != "narrative" or error.status not in {429, 503, 504}:
                raise
            if error.code in {
                "FINANCIAL_REPORT_PLANNED_PROTOCOL_UNAVAILABLE",
                "FINANCIAL_REPORT_PLANNED_PROTOCOL_INVALID",
            }:
                # The host has already validated the document, period and scope.
                # Older worker bundles can still search without an intent ticket.
                return self._search_registered_narrative(owner, selected, task)
            public = self._registered_disclosure_after_error(owner, selected, task, pdf_source)
            if public is None:
                raise
        if (
            task.operation == "narrative" and self.settings.financial_reports_targeted_retry
            and (public["status"] == "review_required" or has_numeric_claim(public))
        ):
            return self._search_registered_narrative(owner, selected, task)
        public["request_context"] = {
            "intent_origin": "HOST_CONFIRMED_QUERY_PLAN", "operation": task.operation,
            "typed_time_scope": task.time_scope.model_dump(mode="json"),
            "report_context": {
                "document_id": document, "scope": next(iter(scopes)) if len(scopes) == 1 else None,
                "period_start": start.isoformat(), "period_end": end.isoformat(),
                "provenance": "verified_registered_report", "used_as_numeric_period": False,
            },
        }
        return public

    def _publish_capital_contributions(self, owner, document, proof: ContributionDisclosure, pdf_source) -> dict:
        """Publish a bounded calculation with its registered note proofs."""
        def money(amount: int) -> str:
            return f"{amount:,d}".replace(",", ".") + " đồng"

        answer = [f"Đến {proof.date:%d/%m/%Y}, theo mục công ty con trực tiếp:"]
        outstanding = [entry for entry in proof.entries if entry.remaining]
        for entry in outstanding:
            answer.append(
                f"- {entry.company}: còn {money(entry.remaining)} "
                f"(được duyệt {money(entry.approved)}, đã góp {money(entry.paid)})."
            )
        if proof.complete:
            if outstanding:
                answer.append(f"Tổng số vốn còn phải góp là {money(sum(entry.remaining for entry in outstanding))}.")
            else:
                answer.append("Các đợt tăng vốn được thuyết minh đã góp đủ.")
        else:
            answer.append("Chưa xác minh đủ các đợt trong mục này để kết luận tổng số vốn còn phải góp.")
        citations = []
        sources = {}
        for number, entry in enumerate(proof.entries, 1):
            identity = f"capital-{number}-{entry.source_id}"
            if not IDENTITY.fullmatch(identity):
                raise unavailable()
            citations.append(dict(source_id=identity, page=entry.page, quote=entry.quote))
            sources[identity] = {**pdf_source, "page": entry.page, "box": entry.box}
        turn_id, document_id = uuid4().hex, document["document_id"]
        text = "\n".join(answer)
        public = dict(
            turn_id=turn_id, document_id=document_id, revision=1,
            status="draft" if proof.complete else "partial",
            report_title=document.get("title"), report_period=document.get("period"),
            answer=text, options=[], citations=citations,
            request_context={"source_recovery": "registered_capital_contributions"},
        )
        return self._save(turn_id, CapitalContributionTurn(
            owner, document_id, sources, public, verified_answer=text, proof=proof,
            verified_citations=tuple((item["source_id"], item["page"], item["quote"]) for item in citations),
        ))

    def _publish_stock_dividend(self, owner, document, fact, pdf_source) -> dict:
        """Publish a share calculation with the ratio and record date in the cited note."""
        numeric = {key: f"{fact[key]:,d}".replace(",", ".") for key in ("held", "base", "issued", "received")}
        answer = (
            f"Nếu có {numeric['held']} cổ phiếu đủ điều kiện, bạn nhận thêm {numeric['received']} cổ phiếu "
            f"theo mức {numeric['base']} cổ phiếu đang sở hữu nhận {numeric['issued']} cổ phiếu mới."
        )
        if record := fact["record_date"]:
            answer += f" Ngày chốt danh sách là {record:%d/%m/%Y}."
        identity, page, quote = fact["source_id"], fact["page"], fact["quote"]
        turn_id, document_id = uuid4().hex, document["document_id"]
        public = dict(
            turn_id=turn_id, document_id=document_id, revision=1, status="draft",
            report_title=document.get("title"), report_period=document.get("period"),
            answer=answer, options=[], citations=[dict(source_id=identity, page=page, quote=quote)],
        )
        source = {**pdf_source, "page": page, "box": fact["box"]}
        return self._save(turn_id, NarrativeTurn(
            owner, document_id, {identity: source}, public,
            verified_answer=answer, verified_citations=((identity, page, quote),),
        ))

    def _narrative_lexical_passages(self, document_id: str, task: QueryTask) -> list[dict]:
        """Find matching text in the pinned OCR when search ranks tables first."""
        try:
            workspace, entry, chunks = self._evidence_catalog(document_id)
        except (AttributeError, OSError, ValueError, KeyError, TypeError):
            return []
        matching = []
        for chunk in chunks:
            content = chunk.get("content")
            if (
                not isinstance(content, str) or not isinstance(chunk.get("chunk_id"), str)
                or not IDENTITY.fullmatch(chunk["chunk_id"]) or type(chunk.get("page")) is not int
                or chunk.get("source_type") == "table" or content.lstrip().startswith("<table")
            ):
                continue
            phrase, shared = _reference_rank(task, content)
            if phrase >= 2:
                matching.append(((phrase, shared), chunk))
        matching.sort(key=lambda item: item[0], reverse=True)
        if matching:
            lead_page = matching[0][1]["page"]
            # A policy can continue onto the next PDF page with different vocabulary.
            adjacent = next((index for index, (_, chunk) in enumerate(matching[1:], 1)
                             if abs(chunk["page"] - lead_page) == 1), None)
            if adjacent is not None:
                matching.insert(1, matching.pop(adjacent))
            for aspect in requested_disclosure_aspects(task.interpreted_question):
                match = next((index for index, (_, chunk) in enumerate(matching)
                              if aspect.source_span(chunk["content"].splitlines())), None)
                if match is not None:
                    matching.insert(0, matching.pop(match))
        return self._evidence_passages(
            document_id, [chunk for _, chunk in matching[:5]], workspace, entry,
            task.financial_search_query or task.interpreted_question, {},
        )

    def _search_registered_narrative(self, owner, document, task) -> dict:
        """Find an explanation in the pinned PDF if cover metadata is unavailable."""
        document_id = document["document_id"]
        question = task.interpreted_question
        context = {"source_recovery": "registered_disclosure_search"}
        section_ref = task.constraints.section_ref
        search_query = task.financial_search_query or question
        if section_ref:
            search_query = f"Mục {section_ref}. {search_query}"
        lexical = []
        try:
            passages = self.lookup_evidence(document_id, search_query)
            if passages and (correlation := passages[0].get("_r2_trace_id")):
                context["r2_trace_id"] = correlation
                for passage in passages:
                    passage.pop("_r2_trace_id", None)
        except ReportError as error:
            context["retrieval_error"] = error.code
            logger.info("Financial disclosure retrieval failed %s: %s", document_id, error.code)
            if error.status in {429, 503, 504} and not section_ref:
                lexical = self._narrative_lexical_passages(document_id, task)
            if not lexical:
                return self.save_related_evidence(
                    owner, document_id, task, [],
                    "Chưa đọc được PDF đã chọn để tìm đoạn thuyết minh. Bạn có thể thử lại.",
                    status="temporarily_unavailable", financial_stop="pdf_unavailable",
                    request_context=context,
                )
            passages = lexical
        if not self._matches_narrative_scope(document_id, task, self._exact.documents[document_id]):
            return self.save_related_evidence(
                owner, document_id, task, [],
                "Đã tìm trong PDF nhưng chưa xác nhận được phạm vi báo cáo bạn yêu cầu.",
                request_context=context,
            )
        excerpts = {item["source_id"]: item for item in passages if (
            item.get("document_id") == document_id and isinstance(item.get("source_id"), str)
            and IDENTITY.fullmatch(item["source_id"]) and not item.get("table_id")
            and type(item.get("page")) is int and 1 <= item["page"] <= 10000
            and isinstance(item.get("quote"), str)
        )}
        if section_ref:
            excerpts = self._note_excerpts(document_id, section_ref, excerpts)
            passages = list(excerpts.values())
        else:
            lexical = lexical or self._narrative_lexical_passages(document_id, task)
            ranked = list(excerpts.values())
            candidates = [*ranked[:2], *lexical[:2], *ranked[2:], *lexical[2:]]
            excerpts = {item["source_id"]: item for item in list({
                item["source_id"]: item for item in candidates
            }.values())[:5]}
            if lexical:
                passages = list(excerpts.values())
        context["retrieved_passages"] = len(excerpts)
        if not excerpts:
            return self.save_related_evidence(
                owner, document_id, task, passages,
                (f"Đã tìm trong báo cáo nhưng chưa xác nhận được nội dung thuộc mục {section_ref}."
                 if section_ref else "Đã tìm trong báo cáo nhưng chưa lấy được đoạn văn hỗ trợ câu hỏi."),
                request_context=context,
            )

        selected, remaining_parts, attempts = {}, {}, []
        related_ids = ()
        if inventory_policy_scenario(question):
            _retain_required_disclosure_aspects(question, excerpts, selected, remaining_parts)
            if selected and not remaining_parts:
                context["disclosure_validation"] = [["verified"]]
                return self._publish_registered_disclosure(
                    owner, document, task, excerpts, selected, remaining_parts, related_ids, context,
                    analysis_incomplete=False,
                )
        feedback = ()
        interrupted = False
        deadline = monotonic() + self._ai_timeout()
        for _ in range(2):
            if (timeout := deadline - monotonic()) < 0.5:
                break
            try:
                selection = financial_ai_dialogue.select_disclosure_passage(
                    self.settings, question, list(excerpts.values()), timeout=timeout,
                    feedback=feedback, section_ref=section_ref,
                )
            except (GeminiRateLimitError, GeminiUnavailable, TimeoutError):
                interrupted = True
                attempts.append(["analysis_unavailable"])
                break
            except (TypeError, ValueError):
                feedback = ({"code": "invalid_disclosure_response"},)
                attempts.append(["invalid_disclosure_response"])
                continue
            related_ids = selection.related_source_ids or related_ids
            invalid = []
            for index, part in enumerate(selection.parts, 1):
                if index in selected:
                    continue
                address, reason = _disclosure_address(part, excerpts, section_ref)
                if address is not None:
                    selected[index] = address
                    remaining_parts.pop(index, None)
                    continue
                label = fold(part.aspect)
                remaining_parts[index] = part.aspect.strip() if label and label in fold(question) else "Một ý trong câu hỏi"
                if reason != "missing_evidence":
                    invalid.append({"part": index, "code": reason})
            attempts.append([item["code"] for item in invalid] or (
                ["missing_evidence"] if remaining_parts else ["verified"]
            ))
            if not invalid:
                break
            feedback = tuple(invalid)
        context["disclosure_validation"] = attempts
        logger.info("Financial disclosure validation %s: %s", document_id, attempts)
        validation_failed = interrupted or not attempts or any(
            code not in {"missing_evidence", "verified"} for code in attempts[-1]
        )
        if selected:
            _retain_required_disclosure_aspects(question, excerpts, selected, remaining_parts)
            return self._publish_registered_disclosure(
                owner, document, task, excerpts, selected, remaining_parts, related_ids, context,
                analysis_incomplete=validation_failed,
            )
        labels = list(dict.fromkeys(
            aspect for aspect in remaining_parts.values() if aspect != "Một ý trong câu hỏi"
        ))
        if not labels:
            question_label = " ".join(question.split())
            labels = [question_label[:240] + ("…" if len(question_label) > 240 else "")]
        unproved = ", ".join(f"“{label}”" for label in labels)
        return self.save_related_evidence(
            owner, document_id, task, passages,
            ("Đã tìm trong PDF. Bước đối chiếu đoạn trích chưa hoàn tất. Bạn có thể xem đoạn tham khảo."
             if validation_failed else
             f"Các đoạn đã đọc trong báo cáo chưa xác nhận được phần {unproved}."),
            status="temporarily_unavailable" if validation_failed else "insufficient_evidence",
            financial_stop="analysis_unavailable" if validation_failed else "insufficient_evidence",
            selected_ids=related_ids, request_context=context,
        )

    def _note_excerpts(self, document_id, section_ref, excerpts):
        """Keep verbatim text bounded by a printed section heading on its page."""
        try:
            _, _, chunks = self._evidence_catalog(document_id)
        except (OSError, ValueError, KeyError, TypeError):
            return excerpts
        scoped, active, previous_page = {}, None, None
        for chunk in chunks:
            page, identity, raw = chunk.get("page"), chunk.get("chunk_id"), chunk.get("content")
            if previous_page != page:
                active, previous_page = None, page
            if (type(page) is not int or not isinstance(raw, str) or not isinstance(identity, str)
                    or not IDENTITY.fullmatch(identity)):
                continue
            if chunk.get("source_type") == "table" or raw.lstrip().startswith("<table"):
                first_cell = re.search(r"<tr\b[^>]*>\s*<t[dh]\b[^>]*>(.*?)</t[dh]>", raw, re.I | re.S)
                if first_cell:
                    text = unescape(re.sub(r"<[^>]*>", " ", first_cell[1]))
                    active = note_section_reference(text) or active
                continue
            lines, ended = [], False
            for line in raw.splitlines(keepends=True):
                if heading := note_section_reference(line):
                    active = heading
                if active == section_ref and not ended:
                    lines.append(line)
                elif lines:
                    ended = True
            if lines:
                scoped[identity] = {
                    "source_id": identity, "document_id": document_id, "page": page,
                    "quote": "".join(lines).strip()[:_TEXT_CHAR_LIMIT], "section_ref": section_ref,
                }
        first = [scoped[identity] for identity in excerpts if identity in scoped]
        other = [excerpt for identity, excerpt in scoped.items() if identity not in excerpts]
        return {item["source_id"]: item for item in (first + other)[:5]}

    def _publish_registered_disclosure(
        self, owner, document, task, excerpts, selected, missing, related_ids, context, *,
        analysis_incomplete,
    ) -> dict:
        document_id = document["document_id"]
        pdf = self._exact.registered_pdf(document)
        self._exact.pdf(pdf)
        ranges: dict[str, list[tuple[int, int]]] = {}
        for identity, start, end in (selected[index] for index in sorted(selected)):
            ranges.setdefault(identity, []).append((start, end))
        anchors, sources = [], {}
        for identity, matches in ranges.items():
            passage = excerpts[identity]
            page = passage["page"]
            merged = []
            for start, end in sorted(matches):
                if merged and start <= merged[-1][1] + 1:
                    merged[-1] = merged[-1][0], max(end, merged[-1][1])
                else:
                    merged.append((start, end))
            lines = passage["quote"].splitlines(keepends=True)
            for start, end in merged:
                quote = "".join(lines[start - 1:end]).strip()
                box, lead_in = registered_quote_with_context(self._exact, document, page, quote)
                if lead_in and not note_section_reference(quote.splitlines()[0]):
                    lead = lead_in["quote"]
                    if not any(anchor_page == page and lead in text for _, anchor_page, text in anchors):
                        lead_id = "lead-" + hashlib.sha256(
                            f"{page}:{lead_in['source_id']}:{lead}".encode(),
                        ).hexdigest()[:20]
                        anchors.append((lead_id, page, lead))
                        sources[lead_id] = {**pdf, "page": page, "box": lead_in["box"]}
                source_id = identity
                if len(merged) > 1:
                    short_id = hashlib.sha256(identity.encode()).hexdigest()[:12]
                    source_id = f"{identity[:88]}-lines-{start}-{end}-{short_id}"
                anchors.append((source_id, page, quote))
                sources[source_id] = {**pdf, "page": page, "box": box}
        answer = "Báo cáo ghi nguyên văn.\n\n" + "\n\n".join(f"“{quote}”" for _, _, quote in anchors)
        missing_labels = list(dict.fromkeys(missing.values()))
        if missing_labels:
            omitted = ", ".join(f"“{label}”" for label in missing_labels)
            if analysis_incomplete:
                answer += f"\n\nBước đối chiếu nguồn chưa hoàn tất cho phần {omitted}."
            else:
                answer += f"\n\nCác đoạn đã đọc chưa xác nhận được phần {omitted}."
        turn_id = uuid4().hex
        public = dict(
            turn_id=turn_id, document_id=document_id, revision=1, status="partial" if missing else "draft",
            report_title=document.get("title"), report_period=document.get("period"),
            answer=answer, options=[], request_context=context,
            citations=[dict(source_id=identity, page=page, quote=quote) for identity, page, quote in anchors],
        )
        required_sources = {
            aspect.label: [identity for identity, _, quote in anchors
                           if aspect.source_span(quote.splitlines())]
            for aspect in requested_disclosure_aspects(task.interpreted_question)
        }
        if required_sources := {label: ids for label, ids in required_sources.items() if ids}:
            context["disclosure_required_sources"] = required_sources
        if missing_labels:
            public["coverage"] = {
                "verified_parts": len(selected), "unverified_requested_parts": missing_labels,
            }
            public["financial_stop"] = "analysis_unavailable" if analysis_incomplete else "insufficient_evidence"
            self._attach_related_references(
                public, task, [item for key, item in excerpts.items() if key not in ranges], related_ids,
            )
        return self._save(turn_id, NarrativeTurn(
            owner, document_id, sources, public, verified_answer=answer, verified_citations=tuple(anchors),
            face_value_subject=reported_face_value_subject(task.interpreted_question),
        ))

    def _registered_disclosure_after_error(self, owner, document, task, pdf_source) -> dict | None:
        _ensure_waiting()
        try:
            passage = find_registered_disclosure(self._exact, document, task.interpreted_question)
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if passage is None:
            return None
        identity = _identifier(passage["source_id"])
        turn_id, document_id = uuid4().hex, document["document_id"]
        quote = passage["quote"]
        public = dict(
            turn_id=turn_id, document_id=document_id, revision=1, status="partial",
            answer=(f"Dịch vụ diễn giải đang gián đoạn. Báo cáo có đoạn thuyết minh sau "
                    f"(trang PDF {passage['page']}):\n\n{quote}"),
            options=[], citations=[dict(source_id=identity, page=passage["page"], quote=quote)],
            coverage={"verified_parts": 1, "unverified_requested_parts": ["Phần diễn giải của AI"]},
        )
        source = {**pdf_source, "page": passage["page"], "box": passage["box"]}
        return self._save(turn_id, ExactTurn(owner, document_id, {identity: source}, public))

    def _exact_period_prompt(
        self, owner: str, turn_id: str, document: str, question: str, *, revision: int = 1,
    ) -> dict | None:
        if self._exact is None:
            return None
        try:
            if isinstance(self._exact, ExactLookup) and (
                missing := self._exact.missing_requested_date(question, self._document(document))
            ):
                requested, available = missing
                public = dict(
                    turn_id=turn_id, document_id=document, revision=revision,
                    status="insufficient_evidence", options=[], citations=[],
                    answer=(f"Mình chưa có số liệu tại {requested} cho chỉ tiêu này trong các ô "
                            f"đã xác minh. Các ngày đã đối chiếu là {', '.join(available)}. "
                            "Bạn có thể đặt câu hỏi cho một trong các ngày đó."),
                )
                return self._save(turn_id, RelatedTurn(owner, document, public))
            dates = self._exact.dates(question, self._document(document))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not 2 <= len(dates) <= 3:
            return None
        return self._save_exact_period_prompt(owner, turn_id, document, question, dates, revision)

    def _save_exact_period_prompt(
        self, owner: str, turn_id: str, document: str, question: str, dates: list[str],
        revision: int, *, message: str = "Bạn muốn xem số liệu tại ngày nào trong bảng?",
    ) -> dict:
        public = dict(
            turn_id=turn_id, document_id=document, revision=revision, status="clarify",
            answer=message, citations=[],
            options=[{"id": f"date-{i}", "label": f"Tại {day}"} for i, day in enumerate(dates)],
        )
        return self._save(turn_id, ExactPeriodTurn(owner, document, question, public))

    def ask(self, owner: str, document: str | None, question: str, previous: str | None) -> dict:
        self._enabled()
        turn = self._read(owner, previous) if previous is not None else None
        prior = None
        if isinstance(turn, (Turn, ExactTurn)) and turn.public["status"] in {
            "draft", "partial", "insufficient_evidence", "review_required",
        }:
            prior = turn
        turn_id = uuid4().hex
        if document is None:
            documents = self.catalog()["documents"]
            document, inherit, error = select_report(
                documents, question, prior.document if prior else None,
            )
            if error == EDITION_REQUIRED and isinstance(self._exact, ExactLookup):
                if day := single_lookup_date(question, documents):
                    d, m, y = map(int, day.split("/"))
                    selected, _, _ = select_report(
                        documents, question, None, report_end=date(y, m, d),
                    )
                    if selected and (exact := self._exact_answer(
                        owner, turn_id, selected, question,
                    )):
                        return exact
            if error:
                prompt = self._edition_prompt(question) if error == EDITION_REQUIRED else (
                    ROUTING_PROMPTS.get(error)
                )
                return self._unbound(
                    owner, turn_id, question, 1, prompt=prompt,
                    needs_edition=error == EDITION_REQUIRED, notice=ROUTING_NOTICES.get(error),
                )
            assert document is not None
        else:
            self._document(document)
            inherit = prior is not None
            if turn and (not prior or prior.document != document):
                raise ReportError(409, "FINANCIAL_REPORT_CONTEXT_MISMATCH")
        if not inherit:
            exact = self._exact_answer(owner, turn_id, document, question)
            if exact is not None:
                return exact
            prompt = self._exact_period_prompt(owner, turn_id, document, question)
            if prompt is not None:
                return prompt
        with self._operation():
            context = self._active_session(prior) if inherit and isinstance(prior, Turn) else None
            if inherit and isinstance(prior, ExactTurn):
                contexts = ". ".join(source["context"] for source in prior.sources.values())
                question = f"{contexts}. {question}"
            explicit = not inherit and self._is_explicit_disclosure(document, question)
            try:
                if explicit:
                    self._ensure_worker()
                methods = getattr(self._client, "ready", {}).get("methods", ())
                supported = explicit and "interpret_explicit" in methods
                if supported:
                    interpreted = self._call("interpret_explicit", document, question)
                    if interpreted.get("action") != "SEARCH":
                        raise unavailable()
                else:
                    interpreted = self._call("interpret", document, question, context, start=True)
                return self._finish(owner, turn_id, document, interpreted)
            except ReportError as error:
                if not inherit and error.status == 503:
                    if related := self._search_after_provider_error(
                        owner, turn_id, document, question,
                    ):
                        return related
                raise

    def _is_explicit_disclosure(self, document: str, question: str) -> bool:
        if not self.settings.financial_reports_explicit_fast_path or self._exact is None:
            return False
        try:
            selected = self._document(document)
            source_context = None
            if isinstance(self._exact, ExactLookup) and self._exact._registered():
                entry = self._exact.documents.get(document) or {}
                scopes = {row["scope"] for row in entry.get("rows", []) if row.get("scope")}
                if entry.get("sha256") == selected["sha256"] and len(scopes) == 1:
                    source_context = {
                        "report_period": entry.get("report_period"), "scope": next(iter(scopes)),
                    }
            if intent := explicit_disclosure(question, selected, source_context=source_context):
                return self._exact.supports_report_end(selected, *intent)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return False

    def _search_after_provider_error(
        self, owner: str, turn_id: str, document: str, question: str,
    ) -> dict | None:
        waiting = report_wait.get()
        if (
            self._client is None or self._exact is None or waiting is None
            or waiting[1].is_set() or waiting[0] - monotonic() < 10
        ):
            return None
        try:
            body = self._call("search", document, question, 5)
        except ReportError:
            return None
        result = body.get("result")
        if body.get("document_id") != document or not isinstance(result, dict):
            return None
        candidates = _candidate_sources(result, document)
        if not candidates:
            return None
        try:
            self._exact.registered_pdf(self._document(document))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        public = dict(
            turn_id=turn_id, document_id=document, revision=1, status="temporarily_unavailable",
            answer=("Dịch vụ phân tích đang gián đoạn, nên mình chưa xác nhận được đáp án. "
                    "Các đoạn PDF truy xuất được giữ bên dưới để bạn đọc và đối chiếu; "
                    "chúng chưa được xác nhận là bằng chứng trả lời. "
                    "Bạn có thể mở nguồn hoặc thử lại."),
            options=[], citations=[], candidate_sources=candidates, candidate_pdf_available=True,
        )
        return self._save(turn_id, RelatedTurn(owner, document, public))

    def clarify(
        self, owner: str, turn_id: str, revision: int, option_id: str | None, text: str | None
    ) -> dict:
        pending = self._read(owner, turn_id)
        if isinstance(pending, ExactPeriodTurn):
            if self.ai_dialogue_enabled:
                return self._resume_legacy_period(pending, turn_id, revision, option_id, text)
            return self._clarify_exact_period(pending, turn_id, revision, option_id, text)
        if isinstance(pending, UnboundTurn):
            if not pending.lock.acquire(blocking=False):
                raise ReportError(429, "FINANCIAL_REPORT_WORKER_BUSY")
            try:
                if (
                    self._read(owner, turn_id) is not pending
                    or pending.public["revision"] != revision
                    or pending.public["status"] != "clarify"
                ):
                    raise ReportError(409, "FINANCIAL_REPORT_REVISION_CHANGED")
                if text is None:
                    raise ReportError(422, "FINANCIAL_REPORT_OPTION_NOT_AVAILABLE")
                if pending.dialogue is not None or self.ai_dialogue_enabled:
                    history = pending.dialogue or [
                        {"role": "user", "text": pending.question},
                        {"role": "assistant", "text": pending.public["answer"]},
                    ]
                    return self._answer_ai_dialogue(
                        owner, turn_id, revision + 1,
                        [*history, {"role": "user", "text": text}],
                        pending.selected_document,
                    )
                return self._clarify_report(turn_id, pending, text)
            finally:
                pending.lock.release()
        with self._operation():
            turn = self._read(owner, turn_id)
            if not isinstance(turn, Turn) or (
                turn.public["revision"] != revision or turn.public["status"] != "clarify"
            ):
                raise ReportError(409, "FINANCIAL_REPORT_REVISION_CHANGED")
            if option_id is not None and option_id not in {o["id"] for o in turn.public["options"]}:
                raise ReportError(422, "FINANCIAL_REPORT_OPTION_NOT_AVAILABLE")
            if option_id is not None and turn.exact_date_question is not None:
                label = next(o["label"] for o in turn.public["options"] if o["id"] == option_id)
                if confirmed_date := exact_date_option(label):
                    if exact := self._exact_answer(
                        owner, turn_id, turn.document, turn.exact_date_question,
                        revision=revision + 1, confirmed_date=confirmed_date,
                    ):
                        return exact
            interpreted = self._call(
                "resolve", turn.document, self._active_session(turn), turn.worker_revision,
                option_id, text,
            )
            return self._finish(owner, turn_id, turn.document, interpreted, prior=turn)

    def _resume_legacy_period(self, turn, turn_id, revision, option_id, text) -> dict:
        if not turn.lock.acquire(blocking=False):
            raise ReportError(429, "FINANCIAL_REPORT_WORKER_BUSY")
        try:
            if self._read(turn.owner, turn_id) is not turn or turn.public["revision"] != revision:
                raise ReportError(409, "FINANCIAL_REPORT_REVISION_CHANGED")
            reply = text
            if option_id is not None:
                reply = next(
                    (
                        option["label"] for option in turn.public["options"]
                        if option["id"] == option_id
                    ),
                    None,
                )
            if reply is None:
                raise ReportError(422, "FINANCIAL_REPORT_OPTION_NOT_AVAILABLE")
            return self._answer_ai_dialogue(
                turn.owner, turn_id, revision + 1,
                [
                    {"role": "user", "text": turn.question},
                    {"role": "assistant", "text": turn.public["answer"]},
                    {"role": "user", "text": reply},
                ],
                turn.document,
            )
        finally:
            turn.lock.release()

    def _clarify_exact_period(
        self, turn: ExactPeriodTurn, turn_id: str, revision: int,
        option_id: str | None, text: str | None,
    ) -> dict:
        if not turn.lock.acquire(blocking=False):
            raise ReportError(429, "FINANCIAL_REPORT_WORKER_BUSY")
        try:
            if self._read(turn.owner, turn_id) is not turn or turn.public["revision"] != revision:
                raise ReportError(409, "FINANCIAL_REPORT_REVISION_CHANGED")
            reply = text
            if option_id is not None:
                reply = next(
                    (o["label"] for o in turn.public["options"] if o["id"] == option_id), None,
                )
                if reply is None:
                    raise ReportError(422, "FINANCIAL_REPORT_OPTION_NOT_AVAILABLE")
            if day := exact_date_option(reply or ""):
                if exact := self._exact_answer(
                    turn.owner, turn_id, turn.document, turn.question,
                    revision=revision + 1, confirmed_date=day,
                ):
                    return exact
                days = [exact_date_option(option["label"]) for option in turn.public["options"]]
                return self._save_exact_period_prompt(
                    turn.owner, turn_id, turn.document, turn.question,
                    [value for value in days if value is not None], revision + 1,
                    message=(f"Mình chưa xác minh được số liệu tại {day}. "
                             "Bạn có thể chọn một ngày đã đối chiếu dưới đây."),
                )
            with self._operation():
                question = f"{turn.question}\n{reply or ''}"
                interpreted = self._call("interpret", turn.document, question, None, start=True)
                return self._finish(
                    turn.owner, turn_id, turn.document, interpreted, public_revision=revision + 1,
                )
        finally:
            turn.lock.release()

    def _clarify_report(self, turn_id: str, turn: UnboundTurn, reply: str) -> dict:
        next_revision = turn.public["revision"] + 1
        reply_text = " ".join(fold(reply).split()).strip(" .?!")
        prefer_latest = turn.needs_edition and bool(ANY_EDITION.fullmatch(reply_text))
        reply_date = exact_date_option(reply) if turn.needs_edition else None
        requested_date = reply_date or turn.requested_date
        is_edition_choice = prefer_latest or reply_date is not None
        addition = f"Báo cáo {reply}" if turn.needs_edition else reply
        question = turn.question if is_edition_choice else f"{turn.question}\n{addition}"
        if len(question) > 4000:
            return self._unbound(
                turn.owner, turn_id, turn.question, next_revision,
                notice="Bạn hãy hỏi lại ngắn hơn, kèm tên công ty và kỳ cần xem.",
            )
        report_end = None
        if requested_date:
            d, m, y = map(int, requested_date.split("/"))
            report_end = date(y, m, d)
        documents = self.catalog()["documents"]
        document, _, error = select_report(
            documents, question, None, report_end=report_end, prefer_latest=prefer_latest,
        )
        if document is not None:
            if prefer_latest and requested_date is None:
                selected = self._document(document)
                requested_date = exact_date_option(_text(selected.get("period_end")))
            exact_question = question
            if turn.needs_edition:
                exact_question = turn.question
            if not turn.needs_edition and self._exact is not None:
                exact_question = confirmed_company_question(
                    turn.question, reply, self._document(document),
                ) or question
            if exact := self._exact_answer(
                turn.owner, turn_id, document, exact_question, revision=next_revision,
                confirmed_date=requested_date,
            ):
                return exact
            if requested_date:
                question = f"{question}\nNgày cần lấy số liệu: {requested_date}"
            if not (requested_date or prefer_latest):
                if prompt := self._exact_period_prompt(
                    turn.owner, turn_id, document, exact_question, revision=next_revision,
                ):
                    return prompt
            with self._operation():
                interpreted = self._call("interpret", document, question, None, start=True)
                return self._finish(
                    turn.owner, turn_id, document, interpreted, public_revision=next_revision,
                )
        if error == EDITION_REQUIRED:
            prompt = (
                "Có nhiều báo cáo cùng ngày kết thúc kỳ bạn nêu. "
                "Bạn muốn bản quý, bán niên hay cả năm?"
                if requested_date else self._edition_prompt(question)
            )
            return self._unbound(
                turn.owner, turn_id, question, next_revision, prompt=prompt,
                needs_edition=True, requested_date=requested_date,
            )
        notice = ROUTING_NOTICES.get(error or "", "Mình vẫn chưa nhận ra tên công ty.")
        if error == EDITION_NOT_AVAILABLE and requested_date:
            notice = f"Mình chưa có bản báo cáo phù hợp kết thúc ngày {requested_date}."
        followup = (
            "Bạn có thể nêu lại kỳ hoặc phạm vi muốn dùng."
            if turn.needs_edition else "Bạn muốn hỏi về công ty nào? Hãy nhập một tên hoặc mã."
        )
        return self._unbound(
            turn.owner, turn_id, turn.question, next_revision,
            prompt=f"{notice} {followup}", needs_edition=turn.needs_edition,
            requested_date=turn.requested_date,
        )

    def _finish(
        self, owner: str, turn_id: str, document: str, data: dict,
        prior: Turn | None = None, *, public_revision: int | None = None,
    ) -> dict:
        session, revision = _identifier(data.get("session_id")), data.get("revision")
        if data.get("document_id") != document or type(revision) is not int or revision < 1:
            raise unavailable()
        if prior is not None:
            if session != prior.session or revision <= prior.worker_revision:
                raise unavailable()
            public_revision = prior.public["revision"] + revision - prior.worker_revision
        action = data.get("action")
        turn = Turn(
            owner,
            document,
            session,
            self._generation,
            revision,
            dict(
                turn_id=turn_id,
                document_id=document,
                revision=public_revision if public_revision is not None else revision,
                status="review_required",
                answer=_incomplete_explanation(data, review=True, candidates=[]),
                options=[],
                citations=[],
            ),
        )
        if action == "CLARIFY":
            options = [
                dict(id=_identifier(item.get("id")), label=_text(item.get("label")))
                for item in data.get("options", [])
            ]
            turn.public.update(status="clarify", answer=_text(data.get("prompt")), options=options)
            target = data.get("clarification_target")
            if target in {"metric", "primary_period"}:
                turn.public["clarification_field"] = target
            fields = (data.get("intent_confirmation") or {}).get("fields", [])
            if (
                prior is None and self._exact is not None and options
                and data.get("clarification_target") == "primary_period"
                and not data.get("free_text_correction_requested")
                and not data.get("confirmed_slots")
                and set(fields) <= {"period", "primary_period"}
            ):
                turn.exact_date_question = _text(data.get("original_question")) or None
        elif action == "SEARCH":
            body = self._call("answer", document, session, revision)
            self._attach_answer(turn, body)
        elif action == "NEEDS_SOURCE":
            message = _text(data.get("message"))
            outside_period = (
                data.get("reason") == "REQUESTED_PERIOD_AFTER_SELECTED_REPORT"
                and data.get("financial_answer_generated") is False
                and 1 <= len(message) <= 350
            )
            turn.public.update(
                status="insufficient_evidence",
                answer=message if outside_period else (
                    _incomplete_explanation(data, review=False, candidates=[])
                ),
            )
        elif action == "NEEDS_REVIEW":
            self._attach_candidates(turn, data)
            turn.public["answer"] = _incomplete_explanation(
                data, review=True, candidates=turn.public.get("candidate_sources", []),
            )
        else:
            raise unavailable()
        return self._save(turn_id, turn)

    def _attach_answer(self, turn: Turn, body: dict) -> None:
        if body.get("document_id") != turn.document:
            raise unavailable()
        result = body.get("result", {})
        if correlation := _r2_trace_id(result):
            turn.public.setdefault("request_context", {})["r2_trace_id"] = correlation
        if result.get("status") == "ABSTAIN":
            self._attach_candidates(turn, result)
            turn.public.update(
                status="insufficient_evidence",
                answer=_incomplete_explanation(
                    result, review=False, candidates=turn.public.get("candidate_sources", []),
                ),
            )
            return
        if (
            result.get("status") != "ANSWER_DRAFT"
            or result.get("human_review_required") is not True
            or result.get("citation_validation", {}).get("valid") is not True
        ):
            self._attach_candidates(turn, result)
            turn.public["answer"] = _incomplete_explanation(
                result, review=True, candidates=turn.public.get("candidate_sources", []),
            )
            return
        citations = []
        for citation in result.get("citations", []):
            page, quote = citation.get("pdf_page"), _text(citation.get("quote"))
            if type(page) is not int or not 1 <= page <= 10000 or not quote:
                raise unavailable()
            citations.append(
                dict(
                    source_id=_identifier(citation.get("source_id")),
                    quote=quote,
                    page=page,
                    claim_text=_text(citation.get("claim_text")),
                    table_id=citation.get("table_id"),
                    row=citation.get("row"),
                    col=citation.get("col"),
                )
            )
        answer = _text(result.get("answer_text"))
        coverage = result.get("answer_coverage")
        if isinstance(coverage, dict) and coverage.get("complete") is False:
            # A partial response must name its supported claims and citations;
            # never salvage numbers from a rejected draft or from search hits.
            parts, missing = coverage.get("supported_parts"), coverage.get("unanswered_parts")
            if (
                not isinstance(parts, list) or not 1 <= len(parts) <= 8
                or not isinstance(missing, list) or not 1 <= len(missing) <= 8
                or any(
                    not isinstance(item, str) or not 1 <= len(item.strip()) <= 200
                    for item in missing
                )
            ):
                return
            selected_citations, texts = [], []
            for part in parts:
                if not isinstance(part, dict):
                    return
                text, source_ids = part.get("text"), part.get("source_ids")
                if (
                    not isinstance(text, str) or not 1 <= len(text.strip()) <= 1500
                    or not isinstance(source_ids, list) or not 1 <= len(source_ids) <= 8
                    or any(not isinstance(identity, str) for identity in source_ids)
                ):
                    return
                supporting = [
                    c for c in citations if c["source_id"] in source_ids and c["claim_text"] == text
                ]
                if {c["source_id"] for c in supporting} != set(source_ids):
                    return
                selected_citations.extend(supporting)
                texts.append(text)
            turn.draft = _identifier(body.get("review", {}).get("draft_id"))
            turn.public.update(
                status="partial", citations=selected_citations,
                answer=(
                    "\n".join(texts) + "\nChưa xác minh được từ nguồn đã đối chiếu: "
                    + "; ".join(missing) + "."
                ),
                coverage={"verified_parts": len(texts), "unverified_requested_parts": missing},
            )
            return
        if citations and answer:
            turn.draft = _identifier(body.get("review", {}).get("draft_id"))
            turn.public.update(status="draft", answer=answer, citations=citations)

    def _attach_candidates(self, turn: Turn, result: dict) -> None:
        if candidates := _candidate_sources(result, turn.document):
            turn.public["candidate_sources"] = candidates
            if self._exact is not None:
                try:
                    self._exact.registered_pdf(self._document(turn.document))
                except (OSError, ValueError, KeyError, TypeError):
                    return
                turn.public["candidate_pdf_available"] = True

    def source(self, owner: str, turn_id: str, source_id: str, revision: int | None = None) -> dict:
        try:
            turn = self._read(owner, turn_id)
        except ReportError as error:
            if error.status == 404:
                archived = self._archived_source(owner, turn_id, revision, source_id)
                if archived is not None:
                    return archived
            raise
        if revision is not None and revision != turn.public["revision"]:
            if (archived := self._archived_source(owner, turn_id, revision, source_id)) is not None:
                return archived
            raise ReportError(404, "FINANCIAL_REPORT_TURN_NOT_FOUND")
        candidate = next(
            (item for item in turn.public.get("candidate_sources", [])
             if item["source_id"] == source_id),
            None,
        )
        if self._exact is not None and candidate and isinstance(turn, (RelatedTurn, Turn, NarrativeTurn)):
            try:
                document = self._document(turn.document)
                pdf = self._exact.registered_pdf(document)
                # Old and table previews need only the source page when there is no text box.
                try:
                    box = registered_quote_box(
                        self._exact, document, candidate["page"], candidate["quote"],
                    )
                except (AttributeError, OSError, ValueError, KeyError, TypeError):
                    box = None
                return self._exact.source({**pdf, "page": candidate["page"], "box": box})
            except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                raise unavailable() from None
        citation = next((c for c in turn.public["citations"] if c["source_id"] == source_id), None)
        if isinstance(turn, ExactTurn) and self._exact is not None and citation:
            try:
                return self._exact.source(turn.sources[source_id])
            except (OSError, ValueError, RuntimeError):
                raise unavailable() from None
        if not isinstance(turn, Turn) or not turn.draft or citation is None:
            raise ReportError(404, "FINANCIAL_REPORT_SOURCE_NOT_FOUND")
        document = self._document(turn.document)
        with self._operation():
            self._active_session(turn)
            located = self._call("highlight", turn.document, turn.draft, source_id)
            page = citation["page"]
            if (
                located.get("status") not in {"LOCATED", "PAGE_ONLY"}
                or located.get("document_id") != turn.document
                or located.get("draft_id") != turn.draft
                or located.get("source_id") != source_id
                or located.get("pdf_page") != page
                or located.get("document_sha256") != document["sha256"]
                or located.get("coordinate_system") != "NORMALIZED_TOP_LEFT"
            ):
                raise unavailable()
            boxes = _boxes(located.get("boxes", []))
            if located["status"] == "LOCATED" and not boxes:
                raise unavailable()
            if not boxes and self._exact is not None and (
                citation.get("row") is None and citation.get("col") is None
            ):
                try:
                    box = registered_quote_box(self._exact, document, page, citation["quote"])
                    if box is not None:
                        pdf = self._exact.registered_pdf(document)
                        preview = self._exact.source({**pdf, "page": page, "box": box})
                        if preview["boxes"]:
                            return preview
                except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError):
                    # Keep the worker's page preview when the pin or exact span is unavailable.
                    pass
            context = [
                box
                for region in located.get("context_regions", [])
                if region.get("pdf_page") == page
                for box in _boxes(region.get("boxes", []))
            ]
            image = self._call("page_image", turn.document, page)
            png = _text(image.get("base64"))
            media_type = _text(image.get("content_type")).split(";", 1)[0]
            try:
                if media_type != "image/png" or not base64.b64decode(png, validate=True).startswith(
                    b"\x89PNG\r\n\x1a\n"
                ):
                    raise unavailable()
            except ValueError:
                raise unavailable() from None
            return dict(page=page, boxes=boxes, context_boxes=context, png_base64=png)

    def pdf(self, owner: str, turn_id: str, revision: int | None = None) -> bytes:
        try:
            turn = self._read(owner, turn_id)
        except ReportError as error:
            if error.status == 404:
                archived = self._archived_source(owner, turn_id, revision)
                if archived is not None:
                    return archived
            raise
        if revision is not None and revision != turn.public["revision"]:
            if (archived := self._archived_source(owner, turn_id, revision)) is not None:
                return archived
            raise ReportError(404, "FINANCIAL_REPORT_TURN_NOT_FOUND")
        if isinstance(turn, ExactTurn) and self._exact is not None:
            try:
                return self._exact.pdf(next(iter(turn.sources.values())))
            except (OSError, ValueError):
                raise unavailable() from None
        if self._exact is not None and turn.public.get("candidate_pdf_available"):
            assert isinstance(turn, (RelatedTurn, Turn))
            try:
                return self._exact.pdf(self._exact.registered_pdf(self._document(turn.document)))
            except (OSError, ValueError, KeyError, TypeError):
                raise unavailable() from None
        if not isinstance(turn, Turn) or turn.draft is None:
            raise ReportError(404, "FINANCIAL_REPORT_SOURCE_NOT_FOUND")
        digest = self._document(turn.document)["sha256"]
        with self._operation():
            self._active_session(turn)
            info = self._call("pdf_info", turn.document)
            try:
                path = Path(info["path"]).resolve()
                root = self._root() / "assets/pdfs"
                if (
                    not path.is_relative_to(root)
                    or info.get("sha256") != digest
                    or info.get("document_id") != turn.document
                ):
                    raise unavailable()
                data = path.read_bytes()
                if not data.startswith(b"%PDF-") or hashlib.sha256(data).hexdigest() != digest:
                    raise unavailable()
            except (OSError, ValueError, TypeError, KeyError):
                raise unavailable() from None
            return data
