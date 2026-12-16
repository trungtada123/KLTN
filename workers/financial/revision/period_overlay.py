"""A local revision of period interpretation; the pinned worker stays untouched."""

from calendar import monthrange
from copy import deepcopy
from datetime import date
import re
from types import FunctionType
import unicodedata


VERSION = 'explicit_reporting_period_overlay_v1'
OUTSIDE = 'REQUESTED_PERIOD_AFTER_SELECTED_REPORT'
_MONTH_NAMES = {'mot': 1, 'hai': 2, 'ba': 3, 'bon': 4, 'tu': 4, 'nam': 5,
                'sau': 6, 'bay': 7, 'tam': 8, 'chin': 9, 'muoi': 10,
                'muoi mot': 11, 'muoi hai': 12}
_MONTHS = r'(?:muoi (?:mot|hai)|mot|hai|ba|bon|tu|nam|sau|bay|tam|chin|muoi|1[0-2]|[1-9])'
_DATE = r'(?P<day>\d{1,2})(?:[/.-]|\s+thang\s+)(?P<month>\d{1,2})(?:[/.-]|\s+(?:nam\s+)?)(?P<year>20\d{2})'
_DATE_MENTION = re.compile(r'(?<![\w/.-])' + _DATE + r'(?![\w/.-])')
_DURATION = re.compile(r'\b(?P<length>' + _MONTHS + r')\s+thang\s+(?:ket thuc|cham dut)'
                       r'\s+(?:vao\s+)?(?:ngay\s+)?' + _DATE + r'(?![\w/.-])')
_NEGATION = re.compile(r'\b(?:khong|dung)\s+(?:lay|dung|xem|hoi|tinh|chon)|\bloai tru\b')
_FORECAST = re.compile(r'\b(?:du bao|du kien|ke hoach|muc tieu|du phong|den han|dao han|tuong lai|du phat sinh)\b')
_POINT_METRIC = re.compile(r'\b(?:tai san|no phai tra|von chu so huu|so du|tien gui|phai thu|phai tra|hang ton kho)\b')
_CASH_TIMEPOINT_FILLER = re.compile(r'\b(?:tai thoi diem|tai) (?=(?:dau|cuoi) (?:ky|nam|quy|thang)\b)')


def _fold(text):
    text = unicodedata.normalize('NFD', text.casefold().replace('đ', 'd'))
    return ''.join(char for char in text if not unicodedata.combining(char))


def _date(match):
    try:
        return date(*(int(match[key]) for key in ('year', 'month', 'day')))
    except ValueError:
        return None


def _iso(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _eligible_durations(text):
    folded = _fold(text)
    output = []
    for match in _DURATION.finditer(folded):
        # A negated period cannot become a positive request. Restrict this
        # extension to a local clause and leave the inherited guard in charge.
        clause = re.split(r'[;,!?\n]', folded[:match.start()])[-1]
        if _NEGATION.search(clause):
            continue
        end = _date(match)
        if end is None or end.day != monthrange(end.year, end.month)[1]:
            continue  # no assumption about a stub period ending mid-month
        raw = match['length']
        months = int(raw) if raw.isdecimal() else _MONTH_NAMES[raw]
        year, month = divmod(end.year * 12 + end.month - months, 12)
        start = date(year, month + 1, 1)
        output.append(({'kind': 'duration', 'start': start.isoformat(), 'end': end.isoformat()},
                       match.span('day'), end))
    return folded, output


def parse_periods(text, *, flow=False):
    """Recognize N complete months ending on an explicit last day of a month."""
    from finagent_query_pilot_final.guard import parse_periods as baseline

    result = baseline(text, flow=flow)
    if not flow or not isinstance(text, str):
        return result
    folded, intervals = _eligible_durations(text)
    if not intervals:
        return result
    owned = {span for _, span, _ in intervals}
    other_dates = {_date(match) for match in _DATE_MENTION.finditer(folded)
                   if match.span('day') not in owned}
    ends = {end.isoformat() for _, _, end in intervals if end not in other_dates}
    result = [p for p in result if not (p['kind'] == 'instant' and p['end'] in ends)]
    result.extend(period for period, _, _ in intervals)
    return list({(p['kind'], p.get('start'), p['end']): p for p in result}.values())


def explicit_outside_period(question, context, history=()):
    """Decline only a literal single as-of historical date beyond report cover."""
    if (history or not isinstance(question, str) or context.get('source_only') is not True
            or not context.get('source_document_id')):
        return None
    folded = _fold(question)
    dates = list(_DATE_MENTION.finditer(folded))
    if (len(dates) != 1 or _FORECAST.search(folded) or _NEGATION.search(folded)
            or not _POINT_METRIC.search(folded)):
        return None
    mention = dates[0]
    # Do not treat a date describing the selected document as the query's as-of
    # date. Require an as-of preposition and a requested stock measure before it.
    prefix = folded[:mention.start()]
    local = re.split(r'[;,!?\n]', prefix)[-1]
    if not re.search(r'\b(?:tai|vao)(?:\s+ngay)?\s*$', local) or not _POINT_METRIC.search(local):
        return None
    report = context.get('report_period') or {}
    report = report.get('value', report)
    requested, report_end = _date(mention), _iso(report.get('end'))
    if not requested or not report_end or requested <= report_end:
        return None
    # A canonical selectable source period must never be suppressed by this
    # narrow rule, even if it unexpectedly lies beyond the cover period.
    for option in context.get('period_options', ()):
        end = _iso(option.get('value', {}).get('end'))
        if end is not None and requested <= end:
            return None
    day = requested.strftime('%d/%m/%Y')
    cover = report_end.strftime('%d/%m/%Y')
    return {'action': 'NEEDS_SOURCE', 'original_question': question, 'resolved_question': None,
            'message': f'Không có số liệu thực tế cho ngày {day} trong kỳ báo cáo đã chọn '
                       f'(kết thúc {cover}). Vui lòng chọn báo cáo có đúng ngày cần tra cứu.',
            'reason': OUTSIDE, 'terminal_source_reason': OUTSIDE,
            'clarification_target': 'none',
            'facts': {'period_boundary': {'version': VERSION, 'requested_date': requested.isoformat(),
                'report_period_end': report_end.isoformat(), 'source_document_id': context['source_document_id'],
                'financial_answer_generated': False, 'basis': 'USER_TEXT_AND_SELECTED_REPORT_PERIOD'}},
            'intent_confirmation': {'needed': False, 'fields': [], 'reason_codes': [OUTSIDE]},
            'ai_interpretation': {'status': 'INTERPRETED', 'version': VERSION, 'provider_called': False}}


def _bind(function, namespace):
    cloned = FunctionType(function.__code__, namespace, function.__name__,
                          function.__defaults__, function.__closure__)
    cloned.__kwdefaults__ = deepcopy(function.__kwdefaults__)
    return cloned


def _cash_balance_label_proofs(metrics, texts, context, *, history_texts=()):
    """Match an omitted 'tại thời điểm' only on a proved point-in-time cash row."""
    from finagent_query_cashflow_semantics.semantics import _cash_balance_row
    from finagent_query_pilot_final import guard as final_guard

    original = final_guard.exact_metric_proofs(metrics, texts, context, history_texts=history_texts)
    if original or len(metrics) != 1 or not _cash_balance_row(metrics[0]):
        return original
    # Keep an exact canonical row selection. Only expand the literal user
    # phrase for the old maximal-label checker, then restore its actual quote.
    label = final_guard.fold(final_guard._clean_label(metrics[0]))
    short = _CASH_TIMEPOINT_FILLER.sub('', label)
    if short == label:
        return original
    pattern = re.compile(r'(?<!\w)' + re.escape(short) + r'(?!\w)')
    for index in reversed(range(len(texts))):
        text = texts[index]
        folded = ' '.join(_fold(text).split())
        if len(list(pattern.finditer(folded))) != 1:
            continue
        expanded = list(texts)
        expanded[index] = pattern.sub(label, folded)
        proofs = final_guard.exact_metric_proofs(metrics, expanded, context, history_texts=history_texts)
        if (len(proofs) == 1 and proofs[0].get('quote') == expanded[index]
                and proofs[0].get('temporal_status') == 'VERIFIED'
                and proofs[0].get('temporal_kind') == 'instant'
                and proofs[0].get('source_label_proofs')):
            return [{**proofs[0], 'quote': text, 'presentation_alias': short}]
    return original


def wrap_interpreter(base):
    """Return the revision's Flash31 interpreter with private bound dependencies."""
    from finagent_query_pilot_final import guard as final_guard

    flash = base.__call__.__globals__
    interpret = flash['_interpret']
    validate = interpret.__globals__['validate_reply']
    guard = _bind(final_guard.guard_proposal, {**final_guard.guard_proposal.__globals__,
        '_ENV': {**final_guard._ENV, 'parse_periods': parse_periods,
                 'exact_metric_proofs': _cash_balance_label_proofs}})
    from dialogue_maintenance import normalize_disclosure, augment_request
    def maintained_guard(proposal, question, context, history=()):
        return guard(normalize_disclosure(proposal, question, context, history),
                     question, context, history)
    original_request = interpret.__globals__['make_request']
    def maintained_request(question, context, history=()):
        return augment_request(original_request, question, context, history)
    new_validate = _bind(validate, {**validate.__globals__, '_apply_guard': maintained_guard})
    new_interpret = _bind(interpret, {**interpret.__globals__, 'validate_reply': new_validate,
                                       'make_request': maintained_request})
    new_call = _bind(base.__call__, {**flash, '_interpret': new_interpret})
    build_context = flash['requirements'].build_context

    class PeriodInterpreter(base):
        def __call__(self, question, engine_or_context, history=(), *, record_id=None):
            context = engine_or_context if isinstance(engine_or_context, dict) else build_context(engine_or_context)
            terminal = explicit_outside_period(question, context, history)
            if terminal is not None:
                return terminal
            return new_call(self, question, context, history, record_id=record_id)

    return PeriodInterpreter
