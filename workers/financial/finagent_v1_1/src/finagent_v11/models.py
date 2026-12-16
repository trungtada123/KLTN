"""Small, explicit contracts shared by ingestion, planning and serving."""

from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from datetime import date
import re
import unicodedata

OPERATIONS = {"sum", "difference", "growth_rate", "ratio", "ratio_percentage",
              "share_percentage", "margin", "average"}
TASKS = {"lookup", "multi_lookup", "comparison", "calculation", "narrative"}
SCOPES = {"separate", "consolidated", "unknown"}
BASES = {"gross", "net", "as_reported", "unknown"}
SIGNS = {"as_reported", "positive_expense"}


def fold(text):
    text = unicodedata.normalize("NFD", str(text).lower().replace("đ", "d"))
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", text).strip()


def iso_date(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("period must be an ISO date")
    return date.fromisoformat(value).isoformat()


def text_value(value, name, max_length=500, nullable=False):
    if value is None and nullable:
        return
    if not isinstance(value, str) or len(value) > max_length or any(ord(c) < 32 and c not in '\n\t' for c in value):
        raise ValueError(f"invalid {name}")


@dataclass(frozen=True)
class Fact:
    fact_id: str
    source_document_id: str
    source_unit_id: str
    table_id: str
    block_id: str
    page: int
    row: int
    col: int
    value: str
    raw_value: str
    metric: str
    metric_path: tuple[str, ...] = ()
    column_path: tuple[str, ...] = ()
    period_end: str | None = None
    period_start: str | None = None
    period_kind: str = "unknown"
    unit: str | None = None
    scope: str = "unknown"
    basis: str = "unknown"
    sign_convention: str = "as_reported"
    table_title: str = ""
    source_quote: str = ""
    grounding: dict = field(default_factory=dict)
    risk_flags: tuple[str, ...] = ()
    context_source_ids: tuple[str, ...] = ()

    def __post_init__(self):
        for name in ("fact_id", "source_document_id", "source_unit_id", "table_id", "block_id", "value", "raw_value", "metric"):
            text_value(getattr(self, name), name, 2000)
        if any(type(getattr(self, name)) is not int for name in ("page", "row", "col")):
            raise ValueError("source coordinates must be integers")
        if self.period_kind not in {"instant", "duration", "unknown"}:
            raise ValueError("invalid period kind")
        if self.scope not in SCOPES or self.basis not in BASES:
            raise ValueError("invalid fact scope/basis")
        if self.sign_convention not in SIGNS:
            raise ValueError("invalid fact sign convention")
        if not self.source_unit_id or not self.source_document_id or not self.metric:
            raise ValueError("fact requires identity and metric")
        if self.page < 1 or self.row < 0 or self.col < 0:
            raise ValueError("invalid source coordinates")
        try:
            numeric = Decimal(self.value)
        except InvalidOperation as exc:
            raise ValueError("fact value is not Decimal") from exc
        if not numeric.is_finite():
            raise ValueError("nonfinite fact")
        iso_date(self.period_end)
        iso_date(self.period_start)
        if self.period_start and self.period_end and self.period_start > self.period_end:
            raise ValueError("period start after end")

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, value):
        value = dict(value)
        for name in ("metric_path", "column_path", "risk_flags", "context_source_ids"):
            value[name] = tuple(value.get(name) or ())
        return cls(**value)


@dataclass(frozen=True)
class OperandSpec:
    role: str
    metric: str
    period_end: str | None
    unit: str | None = None
    scope: str = "unknown"
    basis: str = "as_reported"
    sign_convention: str = "as_reported"
    period_start: str | None = None
    period_kind: str = "unknown"
    table_hint: str = ""

    def __post_init__(self):
        for name in ("role", "metric", "table_hint"):
            text_value(getattr(self, name), name, 500)
        text_value(self.unit, "unit", 100, nullable=True)
        if self.period_kind not in {"instant", "duration", "unknown"}:
            raise ValueError("invalid operand period kind")
        if not self.metric.strip() or not self.role.strip():
            raise ValueError("operand requires metric and role")
        if self.scope not in SCOPES or self.basis not in BASES or self.sign_convention not in SIGNS:
            raise ValueError("invalid operand contract")
        iso_date(self.period_end)
        iso_date(self.period_start)
        if self.period_start and self.period_end and self.period_start > self.period_end:
            raise ValueError("period start after end")


@dataclass(frozen=True)
class QuerySpec:
    task: str
    operands: tuple[OperandSpec, ...]
    operation: str | None = None
    question: str = ""
    output_unit: str | None = None
    clarification_reasons: tuple[str, ...] = ()
    parser: str = "deterministic_v11"
    round_decimal_places: int | None = None

    def __post_init__(self):
        text_value(self.question, "question", 4000)
        text_value(self.parser, "parser", 100)
        text_value(self.output_unit, "output unit", 100, nullable=True)
        if self.round_decimal_places is not None and (type(self.round_decimal_places) is not int or not 0 <= self.round_decimal_places <= 12):
            raise ValueError("rounding precision must be an integer in 0..12")
        if not isinstance(self.operands, tuple) or any(not isinstance(o, OperandSpec) for o in self.operands):
            raise ValueError("operands must be validated OperandSpec records")
        if not isinstance(self.clarification_reasons, tuple) or len(self.clarification_reasons) > 20:
            raise ValueError("invalid clarification reasons")
        for reason in self.clarification_reasons:
            text_value(reason, "clarification reason", 300)
        if self.task not in TASKS:
            raise ValueError("invalid task")
        if self.operation is not None and self.operation not in OPERATIONS:
            raise ValueError("unsupported operation")
        if self.task == "calculation" and self.operation is None and not self.clarification_reasons:
            raise ValueError("calculation requires operation or clarification")
        if len(self.operands) > 8:
            raise ValueError("operand budget exceeded")
        roles = [o.role for o in self.operands]
        if len(roles) != len(set(roles)):
            raise ValueError("duplicate operand roles")

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict):
            raise ValueError("query spec must be an object")
        permitted = {f.name for f in cls.__dataclass_fields__.values()}
        if set(value) - permitted:
            raise ValueError("unexpected QuerySpec fields")
        kwargs = dict(value)
        if not isinstance(kwargs.get("operands", []), (list, tuple)):
            raise ValueError("invalid operand list")
        if any(not isinstance(o, dict) for o in kwargs.get("operands", ())):
            raise ValueError("invalid operand object")
        try:
            kwargs["operands"] = tuple(OperandSpec(**o) for o in kwargs.get("operands", ()))
        except TypeError as exc:
            raise ValueError("invalid operand fields") from exc
        kwargs["clarification_reasons"] = tuple(kwargs.get("clarification_reasons", ()))
        return cls(**kwargs)
