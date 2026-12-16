"""Bounded private C4 guard revision; frozen modules are never monkeypatched."""
from calendar import monthrange
from copy import deepcopy
from datetime import date
import re
from types import FunctionType

from finagent_query_cashflow_semantics import guard as previous
from .semantics import (affirmative_prefix, negative_clauses, literal_mentions, exact_metric_proofs,
                        temporal_resolution, verified_rows)

VERSION = 'pilot_final_material_guard_v1'
fold = previous.fold
_clean_label = previous._clean_label


def _family(value):
    # 'lại' in an excluded carrying-value phrase is not the metric 'lãi'.
    # Resolve the affirmative request before the coarse accounting taxonomy.
    text = affirmative_prefix(value)
    text = re.sub(r'\b(?:gia tri con lai|tra loi|lam lai|noi lai)\b', ' ', text)
    return previous._family(text)


def parse_periods(text, *, flow=False):
    """Add literal cumulative intervals and explicit same-period year relations.

    Interval shape comes from the user's calendar words, never the source's
    current period. 'cùng kỳ năm YYYY' requires one explicit interval anchor.
    A bare expense end date remains an instant and still needs clarification.
    """
    folded = fold(text)
    result = previous.parse_periods(text, flow=flow)
    added = []
    for match in re.finditer(
            r'\b(?:luy ke\s+)?(muoi hai|chin|sau|ba|12|9|6|3)\s+thang'
            r'(?:\s+(?:dau(?:\s+nam)?|luy ke))?\s+(?:nam\s+)?(20\d{2})\b', folded):
        raw, year = match.groups()
        month = {'muoi hai': 12, 'chin': 9, 'sau': 6, 'ba': 3}.get(raw)
        month = month if month is not None else int(raw)
        added.append({'kind': 'duration', 'start': f'{year}-01-01',
                      'end': f'{year}-{month:02d}-{monthrange(int(year), month)[1]}'})
    # An explicitly named interval takes precedence over a coincident date
    # mentioned in surrounding explanatory text, as in the inherited parser.
    if added:
        result = [period for period in result if period['kind'] == 'duration'] + added
    anchors = {previous._period_key(period): period for period in result
               if period['kind'] == 'duration'}
    relations = list(re.finditer(r'\bcung ky(?:\s+(?:cua\s+)?nam)?\s+(20\d{2})\b', folded))
    if relations and len(anchors) == 1:
        anchor = next(iter(anchors.values()))
        for relation in relations:
            year = int(relation[1])
            shifted = deepcopy(anchor)
            for field in ('start', 'end'):
                old = date.fromisoformat(anchor[field])
                shifted[field] = old.replace(year=year,
                    day=min(old.day, monthrange(year, old.month)[1])).isoformat()
            result.append(shifted)
    # A relative same-period year by itself does not mean a whole calendar year.
    if relations and not added and not re.search(r'\b(?:quy|q[1-4]|thang|ban nien|h1)\b', folded):
        result = [period for period in result if period['kind'] != 'duration']
    return list({previous._period_key(period): period for period in result}.values())


def _excluded_history_metrics(metrics, question, context):
    """Match excluded canonical labels maximally, so a child is not its parent.

    The old substring test excluded 'Tài sản cố định' when the user excluded
    'Tài sản cố định hữu hình'. A negative literal full label selects only
    that source row. Generic negative references still retain the old family
    check when no canonical label is named at all.
    """
    text = fold(question)
    labels = {fold(_clean_label(row['label'])) for row in verified_rows(context)}
    excluded = []
    for clause in negative_clauses(question):
        mentions = literal_mentions(clause, labels)
        names = {mention[2] for mention in mentions}
        for metric in metrics:
            name = fold(_clean_label(metric))
            if names:
                if name in names:
                    excluded.append(metric)
            else:
                core = re.sub(r'^(?:tong cong |tong |cac khoan |cac )', '', name)
                family = _family(metric)
                if (core and re.search(r'(?<!\w)' + re.escape(core) + r'(?!\w)', clause)) or (family and _family(clause) == family):
                    excluded.append(metric)
    current_family = _family(question)
    multiple_reference = bool(re.search(r'\b(?:hai|ca hai|cac chi tieu|nhung chi tieu|tung chi tieu)\b', text))
    if len(metrics) > 1 and current_family and not multiple_reference:
        excluded.extend(metric for metric in metrics if _family(metric) != current_family)
    return list(dict.fromkeys(excluded))


_ENV = dict(previous.__dict__)
for _name, _function in list(previous.__dict__.items()):
    if isinstance(_function, FunctionType) and _function.__module__ == previous.__name__:
        _bound = FunctionType(_function.__code__, _ENV, _function.__name__,
                              _function.__defaults__, _function.__closure__)
        _bound.__kwdefaults__ = deepcopy(_function.__kwdefaults__)
        _ENV[_name] = _bound
_ENV.update(VERSION=VERSION, _family=_family, parse_periods=parse_periods,
            exact_metric_proofs=exact_metric_proofs, temporal_resolution=temporal_resolution)
_path = _ENV['_path']
_scope = _ENV['_scope']


def guard_proposal(proposal, question, context, history=()):
    # The bound exclusion helper captures this call's source context. No shared
    # global, frozen module or another concurrent request is modified.
    environment = dict(_ENV)
    environment['_excluded_history_metrics'] = lambda metrics, text: _excluded_history_metrics(metrics, text, context)
    guard = FunctionType(previous.guard_proposal.__code__, environment,
                         previous.guard_proposal.__name__, previous.guard_proposal.__defaults__)
    return guard(proposal, question, context, history)
