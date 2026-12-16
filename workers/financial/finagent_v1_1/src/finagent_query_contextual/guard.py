"""Check material assumptions added by an AI question interpreter.

The model still interprets language.  This bounded guard checks a few financial
distinctions against literal user/history constraints and the source label
catalog.  Catalog presence is availability, never proof of user preference.
No questions, company names, answers, financial values or benchmark IDs occur
in the rules.  A supported interpretation is not a verified financial answer.
"""
from __future__ import annotations

from calendar import monthrange
from copy import deepcopy
from datetime import date
import html
import re
import unicodedata

VERSION = 'material_intent_assumption_guard_v3_contextual'
_FIELDS = ('metric', 'period', 'scope')


def fold(value):
    text = html.unescape(re.sub(r'<[^>]*>', ' ', str(value or ''))).casefold().replace('đ', 'd')
    text = ''.join(c for c in unicodedata.normalize('NFD', text) if not unicodedata.combining(c))
    for pattern, replacement in ((r'\blnst\b', 'loi nhuan sau thue'), (r'\blntt\b', 'loi nhuan truoc thue'),
                                  (r'\bdt\b', 'doanh thu'), (r'\bkh\b', 'khach hang'),
                                  (r'\bnhnn\b', 'ngan hang nha nuoc'), (r'\btctd\b', 'to chuc tin dung')):
        text = re.sub(pattern, replacement, text)
    return ' '.join(re.findall(r'[a-z0-9]+', text))


def _clean_label(value):
    value = html.unescape(re.sub(r'<[^>]*>', ' ', str(value or '')))
    value = re.sub(r'^\s*(?:\d+[.)]?|[IVXLCDM]+[.)])\s*', '', value)
    value = re.sub(r'\s*\([^)]*\d\s*=.*?\)\s*$', '', value)
    return ' '.join(value.split()).strip(' -*')


def _family(text):
    text = fold(text)
    # Accent folding makes 'lại' collide with 'lãi'. Common correction verbs
    # are conversational instructions, not a request for a profit metric.
    text = re.sub(r'\b(?:sua|hoi|tro|xem|ghi|chon|lay) lai\b', ' ', text)
    if 'phai thu' in text and 'cho vay' in text:
        return 'loan_receivable'
    if 'phai thu' in text:
        return 'receivable'
    if re.search(r'\bloi nhuan\b|\blai gop\b|\bloi\b|\blai\b', text) and not re.search(r'\b(?:lai vay|lai suat|thu nhap lai|chi phi lai|lai tien gui|thu lai)\b', text):
        return 'profit'
    if 'doanh thu' in text:
        return 'revenue'
    if 'tien gui' in text:
        return 'deposit'
    if 'chung khoan' in text:
        return 'security'
    if 'cho vay' in text:
        return 'loan'
    if re.search(r'\bvon\b', text) and not re.search(r'\b(?:gia von|von luu dong|luu chuyen|gop von vao|dau tu gop von)\b', text):
        return 'capital'
    if re.search(r'\bno\b', text) and not re.search(r'\b(?:no thue|no xau|no qua han)\b', text):
        return 'debt'
    return None


def _path(family, text):
    """Source-independent distinctions; return None for an unqualified parent."""
    text = fold(text)
    if family == 'profit':
        if 'chua phan phoi' in text:
            return 'retained'
        if 'truoc thue' in text:
            return 'before_tax'
        if 'sau thue' in text:
            return 'after_tax'
        if 'gop' in text:
            return 'gross'
        if 'hoat dong kinh doanh' in text:
            return 'operating'
        if 'khac' in text:
            return 'other'
    elif family == 'revenue':
        # A pre-deduction qualifier describes the revenue, not a request for
        # the deductions themselves. Remove only that relation before testing
        # the other metric qualifiers; a separate net/financial/deferred label
        # must retain its own meaning.
        revenue_text, gross_relations = re.subn(
            r'\b(?:truoc|chua tru)(?: cac)?(?: khoan)? giam tru\b', '', text)
        if 'chua thuc hien' in revenue_text or 'giam tru' in revenue_text:
            return 'deferred_or_deduction'
        if 'tai chinh' in revenue_text:
            return 'financial'
        if 'thuan' in revenue_text:
            return 'net_sales_services'
        if gross_relations or 'ban hang' in revenue_text or 'cung cap dich vu' in revenue_text or 'dich vu' in revenue_text:
            return 'sales_services'
    elif family == 'capital':
        if 'von gop' in text:
            return 'contributed'
        if 'dieu le' in text:
            return 'charter'
        if 'von cua to chuc tin dung' in text:
            return 'institution_capital'
        if 'chu so huu' in text:
            return 'equity'
    elif family == 'deposit':
        if 'ngan hang nha nuoc' in text:
            return 'central_bank'
        if 'khach hang' in text:
            return 'customers'
        if 'to chuc tin dung' in text:
            return 'at_credit_institutions' if 'tai' in text else 'from_credit_institutions' if 'cua' in text else 'credit_institutions'
    elif family == 'loan':
        if 'du phong' in text:
            return 'provision'
        if 'khach hang' in text:
            return 'customers'
        if 'to chuc tin dung' in text:
            return 'credit_institutions'
    elif family == 'loan_receivable':
        if 'ngan han' in text:
            return 'short_term'
        if 'dai han' in text:
            return 'long_term'
    elif family == 'receivable':
        if 'khach hang' in text:
            return 'customers'
        if 'noi bo' in text:
            return 'internal'
        if 'nha nuoc' in text:
            return 'state'
        if 'khac' in text:
            return 'other'
        if 'ngan han' in text:
            return 'short_term'
        if 'dai han' in text:
            return 'long_term'
    elif family == 'debt':
        if 'von chu so huu' in text:
            return 'liabilities_and_equity'
        if 'vay' in text:
            return 'borrowings'
        if 'ngan han' in text:
            return 'short_term'
        if 'dai han' in text:
            return 'long_term'
        if 'no phai tra' in text:
            return 'total_liabilities'
    elif family == 'security':
        if 'kinh doanh' in text:
            return 'trading'
        if 'san sang de ban' in text:
            return 'available_for_sale'
        if 'giu den ngay dao han' in text or 'den ngay dao han' in text:
            return 'held_to_maturity'
    return None


def _paths(family, text):
    """Keep explicitly named sibling paths instead of selecting one priority.

    Separate metric mentions can request gross and net values together. This
    does not authorize all children for a generic parent: every accepted path
    still needs an explicit mention in the user's text.
    """
    text = fold(text)
    starts = {'profit': r'\bloi nhuan\b|\blai gop\b', 'revenue': r'\bdoanh thu\b',
              'deposit': r'\btien gui\b', 'capital': r'\bvon\b',
              'loan': r'\bcho vay\b', 'loan_receivable': r'\bphai thu\b',
              'receivable': r'\bphai thu\b', 'security': r'\bchung khoan\b',
              'debt': r'\bno\b'}
    matches = list(re.finditer(starts.get(family, r'(?!)'), text))
    segments = [text[m.start():matches[i+1].start() if i+1 < len(matches) else len(text)]
                for i, m in enumerate(matches)] or [text]
    result = {_path(family, segment) for segment in segments}
    result.discard(None)
    if family == 'profit' and re.search(r'\btruoc va sau thue\b|\bsau va truoc thue\b', text):
        result.update(('before_tax', 'after_tax'))
    if family in {'loan_receivable', 'receivable', 'debt'} and re.search(r'\bngan han va dai han\b|\bdai han va ngan han\b', text):
        result.update(('short_term', 'long_term'))
    return result


def _catalog_choices(context, family):
    result, seen = [], set()
    for item in context.get('metric_catalog', context.get('metric_options', ())):
        if not isinstance(item, dict):
            continue
        label = _clean_label(item.get('label'))
        if not label or len(label) > 240 or _family(label) != family:
            continue
        path = _path(family, label)
        key = (path, 'short' if 'ngan han' in fold(label) else 'long' if 'dai han' in fold(label) else '') if family == 'receivable' else path
        if not path or key in seen or path in {'retained', 'deferred_or_deduction', 'provision', 'liabilities_and_equity'}:
            continue
        seen.add(key)
        result.append({'label': label, 'path': path, 'value': label})
    return result


def _canonical_period(kind, start, end):
    try:
        if not end:
            return None
        date.fromisoformat(end)
        if start:
            date.fromisoformat(start)
            if start > end:
                return None
    except (ValueError, TypeError):
        return None
    return {'kind': kind, 'start': start, 'end': end}


def parse_periods(text, *, flow=False):
    """Recognize explicit calendar constraints, not today's reporting period."""
    text = fold(text)
    found = []
    number = {'mot': 1, 'hai': 2, 'ba': 3, 'bon': 4, 'i': 1, 'ii': 2, 'iii': 3, 'iv': 4}
    for match in re.finditer(r'\b(?:quy\s*|q)(iii|ii|iv|i|mot|hai|ba|bon|[1-4])\s*(?:nam\s*)?(20\d{2})\b', text):
        raw, year = match.groups(); quarter = number.get(raw, int(raw) if raw.isdigit() else 0); year = int(year)
        end_month = quarter * 3
        kind = 'duration' if flow else 'instant'
        found.append(_canonical_period(kind, f'{year}-{end_month-2:02d}-01' if flow else None,
                                       f'{year}-{end_month:02d}-{monthrange(year, end_month)[1]}'))
    for match in re.finditer(r'\b(sau|chin|ba|muoi hai|6|9|3|12)\s*(?:thang|t(?=\s+dau\b))\s*(?:dau\s*(?:nam\s*)?|luy ke\s*(?:nam\s*)?)(20\d{2})\b', text):
        raw, year = match.groups(); month = {'sau': 6, 'chin': 9, 'ba': 3, 'muoi hai': 12}.get(raw, int(raw) if raw.isdigit() else 0)
        found.append(_canonical_period('duration', f'{year}-01-01', f'{year}-{month:02d}-{monthrange(int(year), month)[1]}'))
    for match in re.finditer(r'\b(?:nua dau(?: nam)?|ban nien|h1)\s*(20\d{2})\b', text):
        year = match[1]; found.append(_canonical_period('duration', f'{year}-01-01', f'{year}-06-30'))
    for match in re.finditer(r'\btu thang (\d{1,2}) den (?:het )?thang (\d{1,2})(?: nam)? (20\d{2})\b', text):
        first, last, year = map(int, match.groups())
        if 1 <= first <= last <= 12:
            found.append(_canonical_period('duration', f'{year}-{first:02d}-01', f'{year}-{last:02d}-{monthrange(year, last)[1]}'))
    explicit_dates = []
    for match in re.finditer(r'\b(\d{1,2}) (\d{1,2}) (20\d{2})\b', text):
        day, month, year = map(int, match.groups())
        value = _canonical_period('instant', None, f'{year}-{month:02d}-{day:02d}')
        if value:
            explicit_dates.append(value)
    for match in re.finditer(r'\b(?:ngay )?(\d{1,2}) thang (\d{1,2})(?: nam)? (20\d{2})\b', text):
        day, month, year = map(int, match.groups())
        value = _canonical_period('instant', None, f'{year}-{month:02d}-{day:02d}')
        if value:
            explicit_dates.append(value)
    months = {'mot': 1, 'gieng': 1, 'hai': 2, 'ba': 3, 'tu': 4, 'nam': 5, 'sau': 6,
              'bay': 7, 'tam': 8, 'chin': 9, 'muoi': 10, 'muoi mot': 11, 'muoi hai': 12}
    for match in re.finditer(r'\btu dau nam (20\d{2}) den (?:het |cuoi )?thang (muoi mot|muoi hai|mot|gieng|hai|ba|tu|nam|sau|bay|tam|chin|muoi|\d{1,2})\b', text):
        year, raw = match.groups(); year = int(year)
        month = months.get(raw, int(raw) if raw.isdigit() else 0)
        if 1 <= month <= 12:
            found.append(_canonical_period('duration', f'{year}-01-01', f'{year}-{month:02d}-{monthrange(year, month)[1]}'))
    for match in re.finditer(r'\b(cuoi|het|dau) thang (muoi mot|muoi hai|mot|gieng|hai|ba|tu|nam|sau|bay|tam|chin|muoi|\d{1,2})(?: nam)? (20\d{2})\b', text):
        direction, raw, year = match.groups(); month = months.get(raw, int(raw) if raw.isdigit() else 0); year = int(year)
        if 1 <= month <= 12:
            explicit_dates.append(_canonical_period('instant', None,
                f'{year}-{month:02d}-{1 if direction == "dau" else monthrange(year, month)[1]:02d}'))
    for match in re.finditer(r'\b(dau|cuoi|het) nam (20\d{2})\b', text):
        direction, year = match.groups()
        explicit_dates.append(_canonical_period('instant', None,
            f'{year}-01-01' if direction == 'dau' else f'{year}-12-31'))
    if flow and len(explicit_dates) == 2 and re.search(r'\btu\b.*\bden\b', text):
        first, last = sorted(explicit_dates, key=lambda p: p['end'])
        found.append(_canonical_period('duration', first['end'], last['end']))
    elif not found:
        found.extend(explicit_dates)
    if not found and flow and not re.search(r'\b(?:quy|thang|nua|h1|ban nien)\b', text):
        for match in re.finditer(r'\bnam (20\d{2})\b', text):
            year = match[1]; found.append(_canonical_period('duration', f'{year}-01-01', f'{year}-12-31'))
    unique = {}
    for value in found:
        if value:
            unique[tuple(value.values())] = value
    return list(unique.values())


def _period_key(period):
    return period.get('kind'), period.get('start') or None, period.get('end')


def _periods(context, flow):
    result = []
    for item in context.get('period_options', ()):
        if isinstance(item, dict) and isinstance(item.get('value'), dict):
            value = item['value']
            if value.get('kind') == ('duration' if flow else 'instant'):
                result.append({'label': item.get('label') or value['end'], 'value': value})
    report = context.get('report_period') or {}
    report = report.get('value', report)
    if report.get('kind') == ('duration' if flow else 'instant') and not any(_period_key(p['value']) == _period_key(report) for p in result):
        result.append({'label': _period_label(report), 'value': report})
    return result


def _period_label(period):
    if period['kind'] == 'instant':
        return 'Tại ngày ' + date.fromisoformat(period['end']).strftime('%d/%m/%Y')
    return 'Từ ' + date.fromisoformat(period['start']).strftime('%d/%m/%Y') + ' đến ' + date.fromisoformat(period['end']).strftime('%d/%m/%Y')


def _scope(text):
    text = fold(text)
    if 'hop nhat' in text:
        return 'consolidated'
    if re.search(r'\brieng\b|\bcong ty me\b|\bme [a-z]', text):
        return 'separate'
    return None


def _history_parts(history, document_id):
    clarifications, confirmed = [], None
    for item in history:
        if not isinstance(item, dict) or item.get('confirmed') is not True or item.get('document_id') != document_id:
            continue
        if item.get('kind') == 'user_clarification' and isinstance(item.get('value'), str):
            clarifications.append(item['value'])
        elif item.get('kind') == 'confirmed_intent':
            confirmed = item
    return clarifications, confirmed


def _is_followup(text):
    return bool(re.search(r'^vay (?:tang|giam|chenh)\b|\b(?:con|cung ky|cung ngay|cung thoi diem|vua hoi|vua neu|vua nhac|vua noi|vua xem|van|doi sang|sua sang|sua lai|quy do|muc|phan .* nua|the .* truoc)\b', fold(text)))


def source_expense_label(question, context):
    """Recognize an expense abbreviation only with an exact catalog label."""
    words = fold(question)
    match = re.search(r'\bcp (quan ly dn|hoat dong)(?=\s+(?:rieng|hop nhat|q[1-4]|quy|[369]t|12t|[369] thang|12 thang|bao nhieu|bn)\b|$)', words)
    if not match:
        return None
    wanted = {'quan ly dn': 'chi phi quan ly doanh nghiep', 'hoat dong': 'chi phi hoat dong'}[match[1]]
    labels = {}
    for entry in context.get('metric_catalog', context.get('metric_options', ())):
        if isinstance(entry, dict):
            label = _clean_label(entry.get('label'))
            if label:
                clean = re.sub(r'^\s*\d+[.)]\s*', '', label).strip()
                if fold(clean) == wanted:
                    labels[fold(clean)] = clean
    return next(iter(labels.values()), None)


def classification_request(question):
    return bool(re.search(r'\bphan loai\b.*\b(?:nhung |cac )?(?:nhom|loai) nao\b', fold(question)))


def comparison_history_periods(question, context, history, grounding, requested):
    """Require both slots to be attested in adjacent confirmed source turns."""
    words = fold(question)
    if (len(requested) != 2 or not re.match(r'^(?:vay|the)\b', words)
            or not re.search(r'\b(?:tang hay giam|tang giam|chenh nhau)\b', words)
            or re.search(r'\b(?:20\d{2}|nam truoc|nam ngoai|ky truoc|ky nay|nam nay|quy nay)\b', words)
            or any(item.get('kind') == 'user_clarification' for item in history if isinstance(item, dict))):
        return []
    turns = [item for item in history if isinstance(item, dict) and item.get('kind') == 'confirmed_intent'
             and item.get('confirmed') is True and item.get('document_id') == context.get('document_id')][-2:]
    if len(turns) != 2:
        return []
    evidence = []
    metric_keys = []
    for turn in turns:
        facts = turn.get('facts', {})
        period, metric = facts.get('period', {}), facts.get('metric', {})
        dates = period.get('value')
        values = metric.get('value')
        if (period.get('status') != 'KNOWN' or not isinstance(dates, list) or len(dates) != 1
                or metric.get('status') != 'KNOWN' or not isinstance(values, list) or len(values) != 1):
            return []
        quote = next((item.get('quote') for item in grounding if item.get('field') == 'period'
                      and item.get('basis') == 'CONFIRMED_HISTORY' and item.get('literal_quote_valid')
                      and item.get('quote') and item['quote'] in turn.get('original_question', '')), None)
        if not quote:
            return []
        evidence.append((dates[0], quote))
        metric_keys.append(fold(values[0]))
    if (len(set(metric_keys)) != 1 or len({quote for _, quote in evidence}) != 2
            or {_period_key(p) for p, _ in evidence} != {_period_key(p) for p in requested}):
        return []
    return evidence


def _confirmed_metric_references(metrics, question, context, history, grounding, clarifications):
    """Prove each referenced metric from actual same-document prior facts.

    A model's CONFIRMED_HISTORY label is not enough: its literal quote must
    name that exact metric in the same prior turn that stored it as KNOWN.
    Current explicit catalog qualifiers and current user corrections take
    precedence over earlier generic parent references.
    """
    if not metrics or not _is_followup(question):
        return []
    current=' '.join([question,*clarifications])
    current_fold=fold(current)
    requested_family=_family(current)
    if requested_family and not any(_family(metric)==requested_family for metric in metrics):
        return []
    names={fold(_clean_label(m)) for m in metrics}
    # Do not reuse an older parent metric when the current request names a
    # distinct, fully spelled source metric (e.g. short-term assets vs total).
    for row in context.get('metric_catalog',()):
        label=fold(_clean_label(row.get('label',''))) if isinstance(row,dict) else ''
        if len(label.split())>=3 and label in current_fold and label not in names:
            return []
    proofs=[]
    for metric in metrics:
        wanted=fold(_clean_label(metric))
        matched=None
        for prior in history:
            if not isinstance(prior,dict) or prior.get('kind')!='confirmed_intent' or prior.get('confirmed') is not True or prior.get('document_id')!=context.get('document_id'):
                continue
            facts=prior.get('facts',prior.get('slots',{})) or {}
            document=(facts.get('document') or {}).get('value') or {}
            if document.get('source_document_id') not in (None,context.get('source_document_id')):
                continue
            item=facts.get('metric') or {}
            values=item.get('value',[]) if item.get('status')=='KNOWN' else []
            values=[values] if isinstance(values,str) else values
            if wanted not in {fold(_clean_label(v)) for v in values if isinstance(v,str)}:
                continue
            turns=[prior.get('original_question',''),prior.get('resolved_question','')]
            for proof in grounding:
                quote=proof.get('quote') if isinstance(proof,dict) else None
                if (proof.get('field')=='metric' and proof.get('basis')=='CONFIRMED_HISTORY'
                        and proof.get('literal_quote_valid') is True and isinstance(quote,str) and quote
                        and wanted in fold(quote) and any(quote in text for text in turns)):
                    matched={'metric':metric,'quote':quote,'basis':'CONFIRMED_HISTORY',
                             'prior_original_question':prior.get('original_question','')}
                    break
            if matched:
                break
        if matched is None:
            return []
        proofs.append(matched)
    return proofs


def _excluded_history_metrics(metrics, question):
    """A current exclusion or narrower reference wins over older facts."""
    text=fold(question)
    excluded=[]
    for clause in re.findall(r'\b(?:bo|loai|khong lay|khong dung|khong tinh)\s+(.+?)(?:\s+di\b|\s+nua\b|$)',text):
        for metric in metrics:
            name=fold(_clean_label(metric))
            core=re.sub(r'^(?:tong cong |tong |cac khoan |cac )','',name)
            family=_family(metric)
            if (core and core in clause) or (family and _family(clause)==family):
                excluded.append(metric)
    current_family=_family(question)
    multiple_reference=bool(re.search(r'\b(?:hai|ca hai|cac chi tieu|nhung chi tieu|tung chi tieu)\b',text))
    if len(metrics)>1 and current_family and not multiple_reference:
        excluded.extend(metric for metric in metrics if _family(metric)!=current_family)
    return list(dict.fromkeys(excluded))


def _relative_periods(text, anchors, flow):
    """Only explicit relations to a confirmed same-document calendar anchor."""
    text = fold(text)
    result = []
    for anchor in anchors:
        if not isinstance(anchor, dict) or not anchor.get('end'):
            continue
        end = date.fromisoformat(anchor['end'])
        if re.search(r'\b(?:nam lien truoc|nam truoc|nam ngoai)\b', text):
            day_month = re.search(r'\b(\d{1,2}) (\d{1,2})\b', text)
            if day_month and not flow:
                day, month = map(int, day_month.groups())
                result.append(_canonical_period('instant', None, f'{end.year-1}-{month:02d}-{day:02d}'))
            elif 'cung ky' in text or 'nam truoc' in text:
                shifted = deepcopy(anchor)
                for field in ('start', 'end'):
                    if shifted.get(field):
                        old = date.fromisoformat(shifted[field])
                        shifted[field] = old.replace(year=old.year-1,
                            day=min(old.day, monthrange(old.year-1, old.month)[1])).isoformat()
                result.append(shifted)
        elif 'luy ke' in text and 'dau nam' in text and re.search(r'\b(?:quy do|ky do|vua hoi)\b', text):
            result.append(_canonical_period('duration', f'{end.year}-01-01', anchor['end']))
        elif not flow and re.search(r'\bdau nam\b', text):
            result.append(_canonical_period('instant', None, f'{end.year}-01-01'))
        elif not flow and re.search(r'\bcuoi nam\b', text):
            result.append(_canonical_period('instant', None, f'{end.year}-12-31'))
        elif re.search(r'\bquy (?:lien )?truoc\b', text) and anchor.get('kind') == 'duration' and anchor.get('start'):
            start = date.fromisoformat(anchor['start'])
            if end.year == start.year and end.month - start.month == 2:
                year, offset = divmod(start.year * 12 + start.month - 1 - 3, 12)
                month = offset + 1
                result.append(_canonical_period('duration', f'{year}-{month:02d}-01',
                    f'{year}-{month+2:02d}-{monthrange(year, month+2)[1]}'))
    unique = {_period_key(p): p for p in result if p}
    return list(unique.values())


def _state(status, basis, **extra):
    return {'status': status, 'basis': basis, 'semantic_verified': False, **extra}


def _role_periods(question, context, history, flow):
    """Resolve confirmed primary/comparison roles without erasing either one.

    Explicit requested dates need not be present in source metadata. Finding
    their actual evidence is a downstream retrieval responsibility.
    """
    from .state import confirmed_slots, needs_comparison, comparison_cancelled
    allowed_history=[h for h in history if isinstance(h,dict) and h.get('confirmed') is True
                     and h.get('document_id')==context['document_id']]
    slots=confirmed_slots(allowed_history,context['document_id'])
    main=slots.get('primary_period',{})
    compare=slots.get('comparison_period',{})
    relation=slots.get('comparison_relation',{})
    if comparison_cancelled(question,allowed_history):
        compare,relation={},{}
    if not any((main,compare,relation)):
        return None
    primary=parse_periods(main.get('value',''),flow=flow) if main else []
    secondary=parse_periods(compare.get('value',''),flow=flow) if compare else []
    if not primary:
        # An original explicit main date is a valid anchor. Otherwise only a
        # unique source period matching the report end may anchor 'this period'.
        original=parse_periods(question,flow=flow)
        if len(original)==1:
            primary=original
        elif needs_comparison(question,slots):
            report=context.get('report_period') or {}
            report=report.get('value',report)
            candidates=[p['value'] for p in _periods(context,flow)
                        if p['value']['end']==report.get('end')]
            unique={_period_key(p):p for p in candidates}
            if len(unique)==1:
                primary=list(unique.values())
    if relation and not secondary and primary:
        secondary=_relative_periods(relation['value'],primary,flow)
    periods=primary+secondary
    return list({_period_key(p):p for p in periods}.values()) if periods else []


def guard_proposal(proposal, question, context, history=()):
    """Turn unsupported AI additions into a user choice before retrieval.

    Incoming model ``grounding`` is useful as a signal of uncertainty, but its
    claimed quote/basis cannot establish a qualifier that the user never chose.
    """
    if not isinstance(proposal, dict) or proposal.get('action') not in {'SEARCH', 'CLARIFY'}:
        raise ValueError('CONFIRM_GUARD_REQUIRES_VALIDATED_PROPOSAL')
    if not isinstance(context, dict) or context.get('source_only') is not True:
        raise ValueError('CONFIRM_GUARD_REQUIRES_SOURCE_CONTEXT')
    result = deepcopy(proposal)
    ai = result.setdefault('ai_interpretation', {})
    intent = ai.get('intent') or result.get('intent') or {}
    metrics = intent.get('metrics', [])
    metrics = [m.get('text', '') if isinstance(m, dict) else str(m) for m in metrics]
    requested_periods = [p for p in intent.get('periods', []) if isinstance(p, dict)]
    clarifications, prior = _history_parts(history, context.get('document_id'))
    # Read latest explicit clarification per slot: a period-only reply does not
    # erase the selected metric, and a metric-only reply does not erase the date.
    texts = [question, *clarifications]
    original_family = _family(question)
    metric_text = next((value for value in reversed(texts) if _family(value)
                       or (original_family and _path(original_family, value))), question)
    family = _family(metric_text) or original_family
    metric_path = _path(family, metric_text) if family else None
    followup = _is_followup(question)
    facts = (prior or {}).get('facts', (prior or {}).get('slots', {})) or {}
    prior_metric = facts.get('metric', {})
    prior_period = facts.get('period', {})
    prior_metrics = prior_metric.get('value', []) if prior_metric.get('status') == 'KNOWN' else []
    prior_metrics = [prior_metrics] if isinstance(prior_metrics, str) else prior_metrics
    independent_other_metric = bool(re.search(r'\b(?:thu nhap|chi phi|gia von|luu chuyen|hang ton kho|tai san|phai tra nguoi lao dong)\b', fold(question)))
    if followup and family is None and prior_metrics and not independent_other_metric:
        inherited = ' '.join(prior_metrics)
        family = _family(inherited)
        metric_text = question if family and _path(family, question) else inherited
        metric_path = _path(family, metric_text)
    flow = family in {'profit', 'revenue'} and metric_path not in {'retained', 'deferred_or_deduction'}
    flow = flow or bool(re.search(r'\b(?:thu nhap|chi phi|gia von|luu chuyen|tien thuan|tien thu|tien chi)\b', fold(metric_text)))
    expense_label = source_expense_label(question, context) if not clarifications else None
    flow = flow or bool(expense_label)
    constraints = {}
    issues, reasons, option_sets = [], [], {}
    metric_history_proofs=_confirmed_metric_references(metrics,question,context,history,
        result.get('grounding',[]),clarifications)
    if followup and _excluded_history_metrics(metrics,question):
        issues.append('metric');reasons.append('CURRENT_REFERENCE_EXCLUDES_PROPOSED_METRIC')

    # Standard metric paths are checked only when the user asked that family.
    # An unknown but clear metric is not forced through this catalog taxonomy.
    if family:
        choices = _catalog_choices(context, family)
        selected_paths = set().union(*[_paths(family, metric) for metric in metrics if _family(metric) == family]) if metrics else set()
        explicit_paths = _paths(family, metric_text)
        # In a correction, the replacement follows "thành/sang/bằng". The
        # old name in "đổi X thành Y" is not an additional requested metric.
        replacement=re.search(r'\b(?:doi|thay)\b.+?\b(?:thanh|sang|bang)\b\s+(.+)',fold(metric_text))
        if replacement:
            replacement_paths=_paths(family,replacement[1])
            if replacement_paths:
                explicit_paths=replacement_paths
        all_requested = bool(re.search(r'\b(?:ca hai|ca ngan han va dai han|tat ca cac loai|tung loai|cac loai)\b', fold(metric_text)))
        all_requested = all_requested or (not explicit_paths and classification_request(metric_text))
        if explicit_paths:
            if selected_paths and not selected_paths <= explicit_paths and not all_requested:
                issues.append('metric'); reasons.append('EXPLICIT_METRIC_PATH_CONFLICT')
            constraints['metric'] = _state('SUPPORTED', 'USER_TEXT' if metric_text in texts else 'CONFIRMED_HISTORY', quote=metric_text)
        elif metric_history_proofs:
            constraints['metric']=_state('SUPPORTED','CONFIRMED_HISTORY',
                quote=metric_history_proofs[0]['quote'],metric_references=metric_history_proofs)
        elif selected_paths and not all_requested:
            # Generic parent terms are not a license to pick or aggregate their
            # children, even when the AI returns more than one child at once.
            issues.append('metric'); reasons.append('UNCONFIRMED_METRIC_QUALIFIER')
            constraints['metric'] = _state('UNRESOLVED', 'ASSUMPTION', quote=metric_text,
                proposed_qualifiers=sorted(selected_paths), source_competing_paths=[c['path'] for c in choices])
        elif len(choices) >= 2 and not all_requested:
            issues.append('metric'); reasons.append('SOURCE_METRIC_FAMILY_HAS_MULTIPLE_PATHS')
            constraints['metric'] = _state('UNRESOLVED', 'ASSUMPTION', quote=metric_text)
        else:
            constraints['metric'] = _state('SUPPORTED', 'USER_TEXT', quote=metric_text)
        option_choices = choices
        if family == 'receivable':
            # Keep the choice relevant to the unresolved axis. A customer
            # request needs its two maturities, not unrelated other debtors.
            matching = [c for c in choices if c['path'] in explicit_paths]
            if matching:
                option_choices = matching
            else:
                order = {'short_term': 0, 'long_term': 1}
                option_choices = sorted(choices, key=lambda c: order.get(c['path'], 2))
        option_sets['metric'] = [{'label': c['label'], 'value': c['value']} for c in option_choices[:3]]
        if family in {'receivable', 'loan_receivable'} and not all_requested:
            # A named debtor class does not also choose a maturity. Protect
            # additions on either axis even when the other axis is explicit.
            selected_terms = {term for term in ('ngan han', 'dai han') if any(term in fold(metric) for metric in metrics)}
            explicit_terms = {term for term in ('ngan han', 'dai han') if term in fold(metric_text)}
            if selected_terms - explicit_terms:
                issues.append('metric'); reasons.append('UNCONFIRMED_RECEIVABLE_MATURITY')
                constraints['metric'] = _state('UNRESOLVED', 'ASSUMPTION', quote=metric_text,
                    proposed_qualifiers=sorted(selected_terms - explicit_terms))
    else:
        constraints['metric'] = _state('SUPPORTED', 'CONFIRMED_HISTORY' if followup and prior_metrics else 'USER_TEXT', quote=metric_text)
        if expense_label and result['action'] == 'SEARCH' and (
                len(metrics) != 1 or fold(_clean_label(metrics[0])) != fold(expense_label)):
            issues.append('metric'); reasons.append('EXACT_EXPENSE_LABEL_CONFLICT')
            constraints['metric'] = _state('CONFLICT', 'USER_TEXT', quote=question, source_label=expense_label)

    # Material period narrowing is checked separately from metric choice.
    calendar_text = next((value for value in reversed(texts) if parse_periods(value, flow=flow)), question)
    explicit_periods = parse_periods(calendar_text, flow=flow)
    role_periods=_role_periods(question,context,history,flow)
    if role_periods is not None:
        explicit_periods=role_periods
        calendar_text='; '.join(item.get('value','') for item in history
            if item.get('kind')=='user_clarification' and
            item.get('field',item.get('slot_target')) in {'primary_period','comparison_period','comparison_relation'})
    actual_keys = {_period_key(p) for p in requested_periods}
    explicit_keys = {_period_key(p) for p in explicit_periods}
    period_text = ' '.join(texts)
    period_fold = fold(period_text)
    source_periods = _periods(context, flow)
    prior_periods = prior_period.get('value', []) if prior_period.get('status') == 'KNOWN' else []
    prior_keys = {_period_key(p) for p in prior_periods if isinstance(p, dict)}
    history_quote_supported = any(isinstance(item, dict) and item.get('field') == 'period'
        and item.get('basis') == 'CONFIRMED_HISTORY' and item.get('literal_quote_valid') is True
        and isinstance(item.get('quote'), str) and bool(item['quote'])
        and any(item['quote'] in str(text) for text in [question, (prior or {}).get('original_question'),
                                                       (prior or {}).get('resolved_question')])
        for item in result.get('grounding', []))
    no_new_calendar_relation = not re.search(r'\b(?:ky nay|quy nay|nam nay|hien tai|bay gio|hom nay|moi nhat|truoc|nam ngoai|quy sau|nam sau|ky sau|luy ke|dau nam|cuoi nam)\b', period_fold)
    derived_relative = _relative_periods(period_text, prior_periods, flow) if followup else []
    derived_keys = {_period_key(p) for p in derived_relative}
    comparative_history = comparison_history_periods(question, context, history, result.get('grounding', []), requested_periods)
    if comparative_history and (len(metrics) != 1 or len(prior_metrics) != 1
                                or fold(_clean_label(metrics[0])) != fold(_clean_label(prior_metrics[0]))):
        issues.append('metric'); reasons.append('CONFIRMED_COMPARISON_METRIC_CONFLICT')
        constraints['metric'] = _state('CONFLICT', 'CONFIRMED_HISTORY', prior_metrics=prior_metrics)
    if explicit_periods:
        # A flow with only an end date has not specified an interval.
        if flow and all(p['kind'] == 'instant' for p in explicit_periods):
            eligible = [p for p in source_periods if p['value']['end'] in {v['end'] for v in explicit_periods}]
            if len(eligible) == 1 and actual_keys <= {_period_key(eligible[0]['value'])}:
                constraints['period'] = _state('SUPPORTED', 'SOURCE_UNIQUE', source_period=eligible[0]['value'])
            else:
                issues.append('period'); reasons.append('FLOW_END_DATE_REQUIRES_INTERVAL')
                constraints['period'] = _state('UNRESOLVED', 'ASSUMPTION', quote=calendar_text)
                source_periods = eligible or source_periods
        elif actual_keys and not actual_keys <= explicit_keys:
            issues.append('period'); reasons.append('EXPLICIT_PERIOD_CONFLICT')
            constraints['period'] = _state('CONFLICT', 'ASSUMPTION', quote=calendar_text)
        else:
            constraints['period'] = _state('SUPPORTED', 'USER_TEXT', quote=calendar_text)
    elif requested_periods:
        if comparative_history:
            constraints['period'] = _state('SUPPORTED', 'CONFIRMED_HISTORY',
                period_quotes=[{'period': p, 'quote': quote} for p, quote in comparative_history])
        elif derived_keys and actual_keys <= derived_keys:
            constraints['period'] = _state('SUPPORTED', 'CONFIRMED_HISTORY', quote=period_text,
                                           relation_periods=derived_relative)
        elif derived_keys and re.search(r'\bcung ky nam (?:lien )?truoc\b', period_fold):
            issues.append('period'); reasons.append('EXPLICIT_RELATIVE_PERIOD_CONFLICT')
            constraints['period'] = _state('CONFLICT', 'USER_TEXT', quote=period_text)
        elif not prior_keys and re.fullmatch(r'con .+ cung ky(?: (?:la )?bao nhieu)?', period_fold):
            issues.append('period'); reasons.append('MISSING_SAME_PERIOD_ANCHOR')
            constraints['period'] = _state('UNRESOLVED', 'ASSUMPTION', quote=period_text)
        elif re.search(r'\b(?:ky truoc|dot truoc|ky do|dot do|may thang gan day)\b', period_fold):
            issues.append('period'); reasons.append('UNANCHORED_RELATIVE_PERIOD')
            constraints['period'] = _state('UNRESOLVED', 'ASSUMPTION', quote=period_text)
        elif followup and prior_keys and actual_keys <= prior_keys:
            constraints['period'] = _state('SUPPORTED', 'CONFIRMED_HISTORY', quote=(prior or {}).get('original_question'))
        elif prior_keys and actual_keys <= prior_keys and history_quote_supported and no_new_calendar_relation:
            # The model may recognize a reference beyond a finite phrase list.
            # Accept only the exact actual same-document prior period and a
            # real quote; this never overrides explicit new calendar wording.
            constraints['period'] = _state('SUPPORTED', 'CONFIRMED_HISTORY', quote=(prior or {}).get('original_question'))
        else:
            years = set(re.findall(r'\b20\d{2}\b', period_fold))
            candidates = [p for p in source_periods if not years or p['value']['end'][:4] in years]
            report = context.get('report_period') or {}; report = report.get('value', report)
            end = report.get('end')
            current = bool(re.search(r'\b(?:ky nay|quy nay|bao cao nay|tai lieu nay|hien tai|cuoi ky|cuoi bao cao|quy bao cao)\b', period_fold))
            if current and end:
                candidates = [p for p in candidates if p['value']['end'] == end]
                if re.search(r'\b(?:quy bao cao|rieng quy|quy nay)\b', period_fold):
                    candidates = [p for p in candidates if p['value'].get('start')
                        and date.fromisoformat(p['value']['end']).month - date.fromisoformat(p['value']['start']).month == 2]
            unique = {_period_key(p['value']) for p in candidates}
            if len(unique) == 1 and actual_keys <= unique:
                constraints['period'] = _state('SUPPORTED', 'SOURCE_UNIQUE', source_period=candidates[0]['value'])
            else:
                issues.append('period'); reasons.append('UNCONFIRMED_PERIOD_NARROWING')
                constraints['period'] = _state('UNRESOLVED', 'ASSUMPTION', quote=period_text)
                source_periods = candidates or source_periods
    else:
        constraints['period'] = _state('UNRESOLVED', 'ASSUMPTION') if result['action'] == 'CLARIFY' and 'period' in result.get('missing_fields', []) else _state('SUPPORTED', 'USER_TEXT', quote=calendar_text)
    option_sets['period'] = [{'label': p['label'], 'value': _period_label(p['value'])} for p in source_periods[:3]]

    selected_scope = (context.get('scope') or {}).get('value')
    explicit_scope_text = next((text for text in reversed(texts) if _scope(text)), None)
    explicit_scope = _scope(explicit_scope_text) if explicit_scope_text else None
    actual_scope = intent.get('scope', 'unknown')
    if explicit_scope and selected_scope and explicit_scope != selected_scope:
        issues.append('scope'); reasons.append('SELECTED_DOCUMENT_SCOPE_CONFLICT')
        constraints['scope'] = _state('CONFLICT', 'ASSUMPTION', quote=explicit_scope_text)
    elif explicit_scope and actual_scope not in {'unknown', explicit_scope}:
        issues.append('scope'); reasons.append('EXPLICIT_SCOPE_CONFLICT')
        constraints['scope'] = _state('CONFLICT', 'ASSUMPTION', quote=explicit_scope_text)
    elif explicit_scope:
        constraints['scope'] = _state('SUPPORTED', 'USER_TEXT', quote=explicit_scope_text)
    elif actual_scope in {'unknown', selected_scope}:
        constraints['scope'] = _state('SUPPORTED', 'SOURCE_UNIQUE' if selected_scope else 'USER_TEXT', source_scope=selected_scope)
    else:
        issues.append('scope'); reasons.append('UNCONFIRMED_SCOPE_ADDITION')
        constraints['scope'] = _state('UNRESOLVED', 'ASSUMPTION')
    if selected_scope:
        label = 'riêng/công ty mẹ' if selected_scope == 'separate' else 'hợp nhất'
        option_sets['scope'] = [{'label': 'Theo báo cáo ' + label + ' đang chọn',
                               'value': 'Tra cứu theo báo cáo ' + label + ' đang chọn'}]

    # Explicit model uncertainty is preserved even for vocabulary outside this
    # guard's limited protected families. A self-claimed USER_TEXT basis does
    # not override the independent checks above.
    for item in result.get('grounding', []):
        if not isinstance(item, dict) or item.get('field') not in _FIELDS:
            continue
        field = item['field']
        if item.get('basis') == 'ASSUMPTION' and constraints[field]['status'] != 'SUPPORTED':
            issues.append(field); reasons.append('MODEL_REPORTED_ASSUMPTION_' + field.upper())
        elif item.get('basis') == 'ASSUMPTION' and field == 'metric' and not family and metrics and not all(
                fold(_clean_label(metric)) in fold(' '.join(texts)) for metric in metrics):
            issues.append(field); reasons.append('MODEL_REPORTED_ASSUMPTION_METRIC')
            constraints[field] = _state('UNRESOLVED', 'ASSUMPTION', quote=item.get('quote'))
        elif item.get('basis') == 'ASSUMPTION' and item.get('claimed_basis') and constraints[field]['status'] != 'SUPPORTED':
            issues.append(field); reasons.append('MODEL_INVALID_GROUNDING_' + field.upper())
            constraints[field] = _state('UNRESOLVED', 'ASSUMPTION', quote=item.get('quote'))
    issues = list(dict.fromkeys(issues))
    reasons = list(dict.fromkeys(reasons))
    if issues and result['action'] == 'SEARCH':
        first = next(field for field in ('scope', 'metric', 'period') if field in issues)
        prompt = {'metric': 'Bạn muốn xem chỉ tiêu nào? Các mục dưới đây có ý nghĩa khác nhau trong tài liệu.',
                  'period': 'Bạn muốn xem kỳ hoặc ngày nào? Mốc này cần được xác nhận trước khi tìm số liệu.',
                  'scope': 'Phạm vi bạn hỏi chưa khớp tài liệu đang chọn. Bạn muốn dùng báo cáo nào?'}[first]
        result.update(action='CLARIFY', resolved_question=None, prompt=prompt,
                      missing_fields=issues, options=[dict(option, id='confirm_' + str(index))
                          for index, option in enumerate(option_sets.get(first, [])[:3])])
    if result['action'] == 'CLARIFY':
        # Keep the source-backed order and exact option values; these are
        # suggestions, never a preselected answer. Free text remains available
        # in the session API even when additional alternatives are not shown.
        result['options'] = result.get('options', [])[:3]
    existing_missing = result.get('missing_fields', []) if result['action'] == 'CLARIFY' else []
    unresolved = list(dict.fromkeys([*issues, *existing_missing]))
    for field in existing_missing:
        if field in constraints:
            constraints[field] = _state('UNRESOLVED', 'ASSUMPTION')
    result['intent_confirmation'] = {'required': result['action'] == 'CLARIFY', 'fields': unresolved,
        'reason_codes': reasons, 'basis': constraints, 'semantic_verified': False,
        'guard_version': VERSION, 'automatic_financial_release': False}
    ai.update(guard_version=VERSION, guard_assumptions=deepcopy(result['intent_confirmation']),
              semantic_intent_verified=False, semantic_verified=False)
    for field, support in constraints.items():
        fact = result.get('facts', {}).get(field)
        if isinstance(fact, dict):
            fact['support_basis'] = deepcopy(support)
            fact['semantic_verified'] = False
            if support['status'] in {'UNRESOLVED', 'CONFLICT'}:
                fact.update(status='UNKNOWN', value=None, origin='UNCONFIRMED_ASSUMPTION')
    return result
