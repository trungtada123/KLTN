"""Disambiguate a source-proven currency basis from a requested metric.

Only the choice-label seam changes. The existing parser, source-role/period/
unit checks, ambiguity handling and draft renderer remain authoritative.
"""
from copy import deepcopy
import re
from types import FunctionType
import unicodedata

from finagent_pilot_input_repair.scope import (
    refine_answer as previous_refine, _choices as previous_choices)
from finagent_primary_scope import _label, _plain

VERSION = 'pilot_flash31_currency_basis_scope_v1'
_BASIS = 'bang ngoai te'
_DOMESTIC = {'bang dong viet nam', 'bang vnd', 'bang noi te'}


def _source_proves_basis(index):
    """An admitted breakdown names both foreign and domestic currency bases."""
    tables = {}
    for source in index.catalog.values():
        tid = source.get('table_id')
        if (source.get('locator_precision') == 'CELL' and tid in index.tables
                and type(source.get('col')) is int and source['col'] <= 2
                and not index.tables[tid].get('foreign')):
            tables.setdefault(tid, set()).add(_label(source['text']).lstrip('- '))
    return any(_BASIS in labels and labels & _DOMESTIC for labels in tables.values())


def _basis_qualifies_metric(user_text, metric):
    # Preserve the accent: "bảng ngoại tệ" is a table request, whereas
    # "bằng ngoại tệ" is a currency basis. No rewrite/query proposal is used.
    original = unicodedata.normalize('NFC', user_text).casefold()
    occurrences = list(re.finditer(r'(?<!\w)bằng\s+ngoại\s+tệ(?!\w)', original))
    if len(occurrences) != 1:
        return False
    question = _plain(original)
    if len(re.findall(r'(?<!\w)bang ngoai te(?!\w)', question)) != 1:
        return False
    # An independently requested basis ("... và bằng ngoại tệ") must retain
    # the old multiple-metric policy. Only a contiguous qualifier is removed.
    match = re.search(r'(?<!\w)' + re.escape(metric)
        + r'(?:\s+(?:rieng|hop nhat))?\s+bang ngoai te(?!\w)', question)
    if match is None:
        return False
    outside = question[:match.start()] + question[match.end():]
    return not re.search(r'\b(?:va|cung voi|dong thoi)\b|[&+]', outside)


def _choices(index, prepared, user_text, *args):
    result = previous_choices(index, prepared, *args)
    choices, roles, seen_dates, labels = result
    question, role, _equivalent, _scope, _dates = args
    if role != 'FX_TOTAL' or roles != {'FX_TOTAL'} or len(_dates) != 1:
        return result
    metrics = {choice['label'] for choice in choices}
    # A unique supported metric/role/cell is required. Competing rows or
    # periods, genuinely multiple metrics and unknown units stay untouched.
    if (len(metrics) != 1 or len({c['cell']['source_id'] for c in choices}) != 1
            or any(c['kind'] != 'FX_TOTAL' or not c['unit']
                   or c['unit_contradicted'] for c in choices)):
        return result
    metric = next(iter(metrics))
    if (labels != {metric, _BASIS} or metric == _BASIS
            or not _basis_qualifies_metric(user_text, metric)
            or not _source_proves_basis(index)):
        return result
    return choices, roles, seen_dates, {metric}


def refine_answer(prepared, parsed, original_question, *, confirmed=(),
                  resolved_question=None, parse=None):
    """Reuse the exact previous refiner with a per-call, immutable choice seam."""
    user_text = ' '.join((original_question, *(x for x in confirmed if isinstance(x, str))))
    request = prepared.get('evidence_payload', {}).get('user_request') or {}
    bound = (request.get('original_question') == original_question
             and list(confirmed) == request.get('confirmed_clarifications', [])
             and request.get('origin') == 'SERVER_BOUND_SAME_DOCUMENT_USER_TEXT'
             and request.get('model_proposal_is_user_confirmation') is False)

    def choices(index, value, *args):
        return (_choices(index, value, user_text, *args) if bound
                else previous_choices(index, value, *args))

    local = FunctionType(previous_refine.__code__,
        {**previous_refine.__globals__, '_choices': choices},
        previous_refine.__name__, previous_refine.__defaults__, previous_refine.__closure__)
    local.__kwdefaults__ = deepcopy(previous_refine.__kwdefaults__)
    return local(prepared, parsed, original_question, confirmed=confirmed,
                 resolved_question=resolved_question, parse=parse)


__all__ = ['VERSION', 'refine_answer']
