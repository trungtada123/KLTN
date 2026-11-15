"""Source-preserving presentation aliases at the scoped cell-choice seam.

Vietnamese users may omit the possessive 'của' in a financial row label.
Never change the source catalog, original question, query, periods or values.
The existing source-role, maximal-label, period and unit checks remain in force.
"""

from __future__ import annotations

import re
from copy import deepcopy
from types import FunctionType

VERSION = "source_label_optional_possessive_v1"


def possessive_alias(folded: str) -> str:
    """Drop only a standalone possessive; retain direction/scope qualifiers."""
    return re.sub(r"\s+", " ", re.sub(r"(?<!\w)cua(?!\w)", " ", folded)).strip()


def bind(function, **overrides):
    result = FunctionType(
        function.__code__, {**function.__globals__, **overrides},
        function.__name__, function.__defaults__, function.__closure__,
    )
    result.__kwdefaults__ = deepcopy(function.__kwdefaults__)
    return result


def install_source_label_aliases():
    """Bind private functions in the disposable worker, not sealed source files."""
    import finagent_pilot_flash31_scope as current
    import finagent_pilot_input_repair.scope as repair
    import finagent_primary_scope_v2 as primary

    if getattr(current.refine_answer, "source_label_alias_version", None) == VERSION:
        return

    def label(text):
        return possessive_alias(primary._label(text))

    primary_choices = bind(primary._choices, _label=label)

    def choices(index, prepared, question, *args):
        # Both the source label and the affirmed question use the same narrow
        # presentation alias; ambiguity still reaches the original hold policy.
        return primary_choices(index, prepared, possessive_alias(question), *args)

    repair_choices = bind(repair._choices, previous_choices=choices)

    def plain(text):
        return possessive_alias(current._plain(text))

    basis = bind(current._basis_qualifies_metric, _plain=plain)
    scoped_choices = bind(
        current._choices, previous_choices=repair_choices, _basis_qualifies_metric=basis,
    )
    previous = bind(current.refine_answer, _choices=scoped_choices)

    def refine(*args, **kwargs):
        result, selection = previous(*args, **kwargs)
        return result, {**selection, "source_label_alias_version": VERSION}

    refine.source_label_alias_version = VERSION
    current.refine_answer = refine
