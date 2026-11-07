"""Owner-scoped, single-process adapter for the pinned report worker."""

import base64
import hashlib
import json
import logging
import re
from _thread import LockType
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from runpy import run_path
from threading import Event, Lock
from time import monotonic
from typing import Any
from uuid import uuid4

from app.contexts.query.application.progress import report_progress
from app.core.config import Settings
from app.integrations.financial_answer_parts import independent_lookup_parts
from app.integrations.financial_exact_lookup import (
    ExactLookup,
    confirmed_company_question,
    exact_date_option,
)
from app.integrations.financial_explicit_intent import explicit_disclosure
from app.integrations.financial_report_selection import (
    COMPANY_NOT_REGISTERED,
    COMPANY_REQUIRED,
    EDITION_NOT_AVAILABLE,
    EDITION_REQUIRED,
    MULTI_COMPANY,
    MULTI_EDITION,
    select_report,
)

IDENTITY = re.compile(r"[A-Za-z0-9_-]{1,128}")
SHA256 = re.compile(r"[a-f0-9]{64}")
TURN_TTL = 90 * 60
MAX_TURNS = 256
logger = logging.getLogger(__name__)
report_wait: ContextVar[tuple[float, Event] | None] = ContextVar("report_wait", default=None)
_WORKER_PROGRESS = {
    "interpret": "Đang xác định chỉ tiêu và kỳ báo cáo",
    "interpret_explicit": "Đang giữ yêu cầu báo cáo và kỳ bạn đã nêu",
    "resolve": "Đang xử lý thông tin bạn bổ sung",
    "answer": "Đang tìm nguồn trong PDF và soạn câu trả lời",
    "search": "Đang tìm các trang liên quan trong báo cáo",
}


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
    expires: float = 0
    lock: LockType = field(default_factory=Lock)


@dataclass(slots=True)
class ExactTurn:
    owner: str
    document: str
    sources: dict[str, dict]
    public: dict
    expires: float = 0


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


def _candidate_sources(result: dict, document: str) -> list[dict]:
    """Page-level candidates are separate from citations supporting a claim."""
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
            "source_id": identity, "page": page, "quote": content.strip()[:700],
        })
    return list(candidates.values())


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


class FinancialReports:
    def __init__(self, settings: Settings, factory: Callable[[], Any] | None = None):
        self.settings = settings
        self._factory = factory or self._new_worker
        self._bundle = settings.financial_reports_bundle
        self._client: Any = None
        self._generation = 0
        self._work = Lock()
        self._state = Lock()
        self._turns: dict[str, ReportTurn] = {}
        self._startup_state = "cold"
        self._exact = None
        if self.enabled and self._bundle and settings.financial_reports_exact_index:
            try:
                self._exact = ExactLookup(
                    self._bundle.resolve(), settings.financial_reports_exact_index,
                    settings.financial_reports_exact_index_sha256,
                )
            except (OSError, ValueError, KeyError, TypeError):
                logger.warning("Financial lookup index unavailable; using report worker")

    @property
    def enabled(self) -> bool:
        return self.settings.financial_reports_enabled

    @property
    def unified_chat_enabled(self) -> bool:
        return self.enabled and self.settings.financial_reports_unified_chat_enabled

    def _enabled(self) -> None:
        if not self.enabled:
            raise ReportError(404, "FINANCIAL_REPORTS_DISABLED")

    def _root(self) -> Path:
        if self._bundle is None:
            raise unavailable()
        return self._bundle.resolve()

    def catalog(self) -> dict:
        if not self.enabled:
            return dict(enabled=False, documents=[])
        try:
            root = self._root()
            path = root / "workspace/finagent_v1_1/configs/pilot_source_manifest.json"
            entries = json.loads(path.read_text(encoding="utf-8"))["documents"]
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
                            provenance if provenance in {"ssc", "hnx"} else "research_bundle"
                        ),
                        status="ready",
                    )
                )
                if isinstance(company_name, str) and company_name.strip():
                    documents[-1]["company_name"] = company_name.strip()
            with self._state:
                startup_state = self._startup_state
            return dict(enabled=True, documents=documents, worker_startup=startup_state)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise unavailable() from None

    def _document(self, doc_id: str) -> dict:
        for doc in self.catalog()["documents"]:
            if doc["document_id"] == doc_id:
                return doc
        raise ReportError(404, "FINANCIAL_REPORT_NOT_FOUND")

    def _new_worker(self) -> Any:
        root = self._root()
        python = self.settings.financial_reports_python
        key = self.settings.financial_reports_gemini_api_key.get_secret_value().strip()
        if python is None or not key:
            raise unavailable()
        # Load the standalone client without changing sys.path or caching a
        # bytecode file alongside the pinned research sources.
        client_class = run_path(str(root / "integration/client.py"))["FinAgentClient"]
        runtime = root / "workspace/finagent_v1_1/.runtime_cache/handoff" / uuid4().hex
        return client_class(
            python,
            root,
            runtime_dir=runtime,
            env={
                "GEMINI_API_KEY": key,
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
        if not self._work.acquire(blocking=False):
            with self._state:
                warming = self._startup_state == "warming"
            if warming:
                raise ReportError(429, "FINANCIAL_REPORT_WORKER_WARMING")
            raise ReportError(429, "FINANCIAL_REPORT_WORKER_BUSY")
        try:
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
        try:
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
        return turn.public

    def get_turn(self, owner: str, turn_id: str) -> dict:
        return self._read(owner, turn_id).public

    def _active_session(self, turn: Turn) -> str:
        if self._client is None or turn.generation != self._generation:
            raise ReportError(410, "FINANCIAL_REPORT_SESSION_EXPIRED")
        return turn.session

    def _unbound(
        self, owner: str, turn_id: str, question: str, revision: int, *,
        prompt: str | None = None, needs_edition: bool = False, notice: str | None = None,
    ) -> dict:
        if not (prompt or notice):
            raise unavailable()
        public = dict(
            turn_id=turn_id, document_id=None, revision=revision,
            status="clarify" if prompt else "insufficient_evidence",
            answer=prompt or notice, options=[], citations=[],
        )
        if prompt:
            public["clarification_kind"] = "report_selection"
        return self._save(turn_id, UnboundTurn(owner, question, needs_edition, public))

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
            document, inherit, error = select_report(
                self.catalog()["documents"], question, prior.document if prior else None,
            )
            if error:
                return self._unbound(
                    owner, turn_id, question, 1, prompt=ROUTING_PROMPTS.get(error),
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
        addition = f"Báo cáo {reply}" if turn.needs_edition else reply
        question = f"{turn.question}\n{addition}"
        if len(question) > 4000:
            return self._unbound(
                turn.owner, turn_id, turn.question, next_revision,
                notice="Bạn hãy hỏi lại ngắn hơn, kèm tên công ty và kỳ cần xem.",
            )
        document, _, error = select_report(self.catalog()["documents"], question, None)
        if document is not None:
            exact_question = question
            if not turn.needs_edition and self._exact is not None:
                exact_question = confirmed_company_question(
                    turn.question, reply, self._document(document),
                ) or question
            if exact := self._exact_answer(
                turn.owner, turn_id, document, exact_question, revision=next_revision,
            ):
                return exact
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
            return self._unbound(
                turn.owner, turn_id, turn.question if turn.needs_edition else question,
                next_revision, prompt=ROUTING_PROMPTS[EDITION_REQUIRED], needs_edition=True,
            )
        notice = ROUTING_NOTICES.get(error or "", "Mình vẫn chưa nhận ra tên công ty.")
        followup = (
            "Bạn có thể nêu lại kỳ hoặc phạm vi muốn dùng."
            if turn.needs_edition else "Bạn muốn hỏi về công ty nào? Hãy nhập một tên hoặc mã."
        )
        return self._unbound(
            turn.owner, turn_id, turn.question, next_revision,
            prompt=f"{notice} {followup}", needs_edition=turn.needs_edition,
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
        turn = self._read(owner, turn_id)
        if revision is not None and revision != turn.public["revision"]:
            raise ReportError(404, "FINANCIAL_REPORT_TURN_NOT_FOUND")
        candidate = next(
            (item for item in turn.public.get("candidate_sources", [])
             if item["source_id"] == source_id),
            None,
        )
        if self._exact is not None and candidate and isinstance(turn, (RelatedTurn, Turn)):
            try:
                pdf = self._exact.registered_pdf(self._document(turn.document))
                return self._exact.source({**pdf, "page": candidate["page"]})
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
        digest = self._document(turn.document)["sha256"]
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
                or located.get("document_sha256") != digest
                or located.get("coordinate_system") != "NORMALIZED_TOP_LEFT"
            ):
                raise unavailable()
            boxes = _boxes(located.get("boxes", []))
            if located["status"] == "LOCATED" and not boxes:
                raise unavailable()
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
        turn = self._read(owner, turn_id)
        if revision is not None and revision != turn.public["revision"]:
            raise ReportError(404, "FINANCIAL_REPORT_TURN_NOT_FOUND")
        if self._exact is not None and turn.public.get("candidate_pdf_available"):
            assert isinstance(turn, (RelatedTurn, Turn))
            try:
                return self._exact.pdf(self._exact.registered_pdf(self._document(turn.document)))
            except (OSError, ValueError, KeyError, TypeError):
                raise unavailable() from None
        if isinstance(turn, ExactTurn) and self._exact is not None:
            try:
                return self._exact.pdf(next(iter(turn.sources.values())))
            except (OSError, ValueError):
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
