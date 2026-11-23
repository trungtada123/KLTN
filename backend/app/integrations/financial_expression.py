"""Evaluate a bounded financial expression over certified source cells."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, DecimalException, localcontext

from app.integrations.financial_publication_validator import fold, printed_metric_names

_CURRENCY = {"vnd": Decimal(1), "million_vnd": Decimal(1000000)}


class FinancialExpressionError(ValueError):
    """The verified inputs do not support the requested arithmetic."""


@dataclass(frozen=True)
class _Value:
    number: Decimal
    unit: str
    start: date | None
    end: date
    measure: tuple
    provenance: frozenset[str]
    period_average: bool = False
    trailing_inputs: frozenset[str] = frozenset()


def _value(proof: Mapping) -> _Value:
    unit = proof.get("unit")
    day = date.fromisoformat(proof["day"])
    start = date.fromisoformat(proof["period_start"]) if proof.get("period_start") else None
    if unit not in _CURRENCY or start and start > day or not proof.get("label"):
        raise FinancialExpressionError("input_unit_or_period_unverified")
    return _Value(
        Decimal(proof["value"]) * _CURRENCY[unit], "vnd", start, day,
        ("cell", frozenset(printed_metric_names(proof["label"])),
         proof.get("table_id") or fold(proof.get("heading") or ""),
         proof.get("row_code"), proof.get("section_ref"), proof.get("parent_source_id")),
        frozenset({proof["source_id"]}),
    )


def _same_measure(left: tuple, right: tuple) -> bool:
    if left[0] != right[0] or len(left) != len(right):
        return False
    if left[0] == "cell":
        return bool(left[1] & right[1]) and left[2:] == right[2:]
    return all(_same_measure(a, b) for a, b in zip(left[1:], right[1:], strict=True))


def _same_period(left: _Value, right: _Value) -> bool:
    return (left.start, left.end, left.period_average) == (
        right.start, right.end, right.period_average,
    )


def _aligned_years(current: _Value, prior: _Value) -> int:
    years = current.end.year - prior.end.year
    if not years or (current.end.month, current.end.day) != (prior.end.month, prior.end.day):
        return 0
    if bool(current.start) != bool(prior.start) or current.period_average != prior.period_average:
        return 0
    if current.start and prior.start and (
        current.start.year - prior.start.year != years
        or (current.start.month, current.start.day) != (prior.start.month, prior.start.day)
    ):
        return 0
    return years


def _comparable(left: _Value, right: _Value) -> bool:
    return _same_measure(left.measure, right.measure) and (
        bool(_aligned_years(left, right)) or (left.start is None and right.start is None)
    )


def _aligned_ratio(numerator: _Value, denominator: _Value) -> bool:
    if _same_period(numerator, denominator):
        return True
    # Divide a period's earnings by a balance averaged over that same period.
    return (
        numerator.start is not None and not numerator.period_average
        and denominator.period_average and denominator.start is not None
        and numerator.end == denominator.end
        and (numerator.start - denominator.start).days in {0, 1}
    )


def _calculate(op: str, values: list[_Value]) -> _Value:
    first, second = values[:2]
    origins = frozenset().union(*(value.provenance for value in values))
    if any(value.unit != first.unit for value in values):
        raise FinancialExpressionError("incompatible_input_units")
    basis = replace(
        first, measure=(op, *(value.measure for value in values)), provenance=origins,
        trailing_inputs=frozenset().union(*(value.trailing_inputs for value in values)),
    )
    if op == "period_difference":
        if not (
            first.unit == "vnd" and first.start is not None and second.start is not None
            and first.start < second.start <= first.end == second.end
            and _same_measure(first.measure, second.measure)
        ):
            raise FinancialExpressionError("invalid_period_difference")
        return replace(
            basis, number=first.number - second.number,
            end=date.fromordinal(second.start.toordinal() - 1), measure=first.measure,
            trailing_inputs=second.provenance,
        )
    if op == "mean" and all(value.start is None for value in values) and all(
        _same_measure(first.measure, value.measure) for value in values[1:]
    ):
        return replace(
            basis, number=sum(value.number for value in values) / len(values),
            start=min(value.end for value in values), end=max(value.end for value in values),
            period_average=True,
        )
    if op == "add" or op == "mean":
        if first.unit != "vnd" or not all(_same_period(first, value) for value in values[1:]):
            raise FinancialExpressionError("incompatible_addends")
        total = sum(value.number for value in values)
        return replace(basis, number=total / len(values) if op == "mean" else total)
    if op == "subtract":
        if first.unit != "vnd" or not (_same_period(first, second) or _comparable(first, second)):
            raise FinancialExpressionError("incompatible_subtrahend")
        return replace(basis, number=first.number - second.number)
    if op == "percentage_point_difference":
        derived_opening_period = (
            first.start and second.start and (first.start - second.end).days == 1
            and first.provenance == second.trailing_inputs
            and _same_measure(first.measure, second.measure)
        )
        if first.unit != "percent" or not (
            _same_period(first, second) or _comparable(first, second) or derived_opening_period
        ):
            raise FinancialExpressionError("incompatible_percentages")
        return replace(basis, number=first.number - second.number, unit="percentage_point")
    if second.number == 0:
        raise FinancialExpressionError("zero_denominator")
    if op in {"ratio", "percent_of_total"}:
        if first.unit != "vnd" or not _aligned_ratio(first, second):
            raise FinancialExpressionError("incompatible_ratio_periods")
        quotient = first.number / second.number
        return replace(basis, number=quotient, unit="ratio") if op == "ratio" else replace(
            basis, number=quotient * 100, unit="percent",
        )
    if op == "percent_change":
        if not _comparable(first, second) or first.end <= second.end:
            raise FinancialExpressionError("incompatible_growth_periods")
        growth = (first.number / second.number - 1) * 100
        return replace(basis, number=growth, unit="percent")
    if op == "cagr":
        years = _aligned_years(first, second)
        if (
            years <= 0 or not _same_measure(first.measure, second.measure)
            or min(first.number, second.number) <= 0
        ):
            raise FinancialExpressionError("incompatible_cagr_periods_or_values")
        growth = ((first.number / second.number) ** (Decimal(1) / years) - 1) * 100
        return replace(basis, number=growth, unit="percent")
    raise FinancialExpressionError("unknown_operation")


def _format(value: Decimal) -> str:
    if not value.is_finite() or value and not -40 <= value.adjusted() <= 40:
        raise FinancialExpressionError("result_out_of_bounds")
    if not value:
        return "0"
    if value.as_tuple().exponent < -18:
        value = value.quantize(Decimal(1).scaleb(min(-18, value.adjusted() - 17)))
    return format(value, "f")


def evaluate_financial_expression(
    expression, proofs: Mapping[str, Mapping],
) -> tuple[str, list[dict]]:
    """Return the displayed-unit result and a trace with each calculated intermediate."""
    try:
        identities = {tuple(proof.get(field) for field in (
            "ticker", "scope", "document_id", "document_sha256",
        )) for proof in proofs.values()}
        if len(identities) != 1 or not all(next(iter(identities))):
            raise FinancialExpressionError("incompatible_source_scope")
        if len({proof["source_id"] for proof in proofs.values()}) != len(proofs):
            raise FinancialExpressionError("duplicate_source_cell")
        with localcontext() as arithmetic:
            arithmetic.prec = 100
            values = {key: _value(proof) for key, proof in proofs.items()}
            trace = []
            for step in expression.steps:
                args = [values[key] for key in step.args]
                value = values[step.id] = _calculate(step.op, args)
                trace.append({
                    **step.model_dump(mode="json"),
                    "value": _format(value.number), "unit": value.unit,
                    "period_start": value.start.isoformat() if value.start else None,
                    "day": value.end.isoformat(),
                })
            result = values[expression.result]
            unit = expression.result_unit
            if result.provenance != frozenset(proof["source_id"] for proof in proofs.values()):
                raise FinancialExpressionError("result_does_not_cover_inputs")
            if unit in _CURRENCY and result.unit == "vnd":
                return _format(result.number / _CURRENCY[unit]), trace
            if unit != result.unit:
                raise FinancialExpressionError("incompatible_result_unit")
            return _format(result.number), trace
    except FinancialExpressionError:
        raise
    except (DecimalException, KeyError, ValueError, TypeError, IndexError, OverflowError) as error:
        raise FinancialExpressionError("invalid_expression_inputs") from error
