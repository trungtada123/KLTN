"""Positive period witnesses in a partially resolved table catalog.

This is a pure, new v1.1 composition. It neither changes the source catalog nor
patches the original reranker. A partially unresolved table can contain a
verified dated column; that positive witness remains useful for ranking. Lack
of a matching verified column in a partial table is not a contradiction.
"""

from datetime import date
from types import FunctionType

try:
    from scripts import source_witness_pool_reranker_v1 as base
except ModuleNotFoundError:
    import source_witness_pool_reranker_v1 as base


RULE_VERSION = "source_partial_period_relation_v3"
_PERIOD_WITNESS_KINDS = frozenset({"CANONICAL_COLUMN_HEADER", "LOCAL_REPORT_TITLE"})


def _positive_state(state):
    """Use only an upstream-verified state with a period-context witness.

    IDs and quotes are canonical evidence supplied by the existing catalog
    builder, not inferred from the question. Canonical span resolution remains
    the caller's source-integrity check. Numeric value-cell quotes alone do not
    prove a date. Invalid/reversed source bounds cannot produce a partial hit.
    """
    if not isinstance(state, dict) or state.get("status") != "VERIFIED":
        return False
    value = state.get("value")
    if not isinstance(value, dict):
        return False
    try:
        dates = value.get("dates", [])
        if not isinstance(dates, (list, tuple)):
            return False
        for token in dates:
            if not isinstance(token, str) or date.fromisoformat(token).isoformat() != token:
                return False
        start, end = value.get("period_start"), value.get("period_end")
        for bound in (start, end):
            if bound is not None and (not isinstance(bound, str)
                                      or date.fromisoformat(bound).isoformat() != bound):
                return False
        if start is not None and end is not None and start > end:
            return False
    except (ValueError, TypeError):
        return False
    witnesses = state.get("witnesses", [])
    return isinstance(witnesses, (list, tuple)) and any(
        isinstance(witness, dict)
        and witness.get("kind") in _PERIOD_WITNESS_KINDS
        and isinstance(witness.get("source_unit_id"), str)
        and bool(witness["source_unit_id"].strip())
        and isinstance(witness.get("exact_quote"), str)
        and bool(witness["exact_quote"].strip())
        for witness in witnesses
    )


def period_relation(required, actual):
    """Preserve complete-table semantics; recover only partial positive hits.

    Explicit-date precedence, active-dimension matching and all VERIFIED-table
    behavior are delegated unchanged to the original helper. For an overall
    UNRESOLVED table, an individually VERIFIED source state must establish the
    whole requested relation by that same helper. Partial nonmatches stay
    UNKNOWN; they never become negative evidence or a filter.
    """
    status = actual.get("status")
    if status == "VERIFIED":
        return base._period_relation(required, actual)
    if status != "UNRESOLVED":
        return "UNKNOWN"
    for state in actual.get("states", []):
        if _positive_state(state) and base._period_relation(
            required, {"status": "VERIFIED", "states": [state]}
        ) == "MATCH":
            return "MATCH"
    return "UNKNOWN"


def _compose_reranker():
    """Clone only the globals dictionary; the original function stays intact."""
    original = base.rerank_pool
    namespace = dict(original.__globals__)
    namespace["_period_relation"] = period_relation
    composed = FunctionType(original.__code__, namespace, original.__name__,
                            original.__defaults__, original.__closure__)
    composed.__kwdefaults__ = original.__kwdefaults__
    return composed


_rerank_with_partial_period = _compose_reranker()


def rerank_partial_period(question, *, pool, metadata):
    """Same pool, policy and tie-break; only the period-relation helper differs."""
    return _rerank_with_partial_period(question, pool=pool, metadata=metadata)
