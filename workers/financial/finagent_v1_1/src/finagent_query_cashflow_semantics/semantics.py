"""Source-owned row identity and temporal kind, without financial values.

Only the canonical registry/table links prove a row or statement heading. The
metadata's normalized phrases and claimed proof kinds are never authority.
Serialized audit dictionaries cannot grant the in-process verification token.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import html
import json
import re

from finagent_query_dialogue.guard import fold, _clean_label

_TOKEN = object()


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf8')).hexdigest()


class _VerifiedFacts(dict):
    """JSON-auditable facts with an internal, content-bound attestation."""
    def __init__(self, value, token=None):
        if token is not _TOKEN:
            raise ValueError('SOURCE_FACTS_REQUIRE_CANONICAL_VERIFICATION')
        super().__init__(value)
        self._token = token
        self._digest = _digest(value)

    def __deepcopy__(self, memo):
        if self._token is not _TOKEN or self._digest != _digest(self):
            return deepcopy(dict(self), memo)
        result = _VerifiedFacts(deepcopy(dict(self), memo), _TOKEN)
        memo[id(self)] = result
        return result


def verified_rows(context):
    facts = context.get('source_semantic_facts')
    if (not isinstance(facts, _VerifiedFacts) or facts._token is not _TOKEN
            or facts.get('document_id') != context.get('document_id')
            or facts.get('source_document_id') != context.get('source_document_id')
            or facts._digest != _digest(facts)):
        return []
    return facts.get('rows', [])


def _visible(value):
    return ' '.join(html.unescape(re.sub(r'<[^>]*>', ' ', str(value or ''))).split())


def _safe_label(value):
    text = _visible(value)
    if (not text or len(text) > 300 or not any(c.isalpha() for c in text)
            or re.search(r'\d[.,]\d{3}|\d{5,}', text)):
        return None
    return text


def _proof(raw, registry, source_id):
    if not isinstance(raw, dict):
        return None
    identity = raw.get('source_unit_id', raw.get('source_id'))
    row = registry.get(identity)
    quote = raw.get('exact_quote')
    if (not row or row.get('source_document_id') != source_id
            or raw.get('source_document_id', source_id) != source_id
            or not isinstance(quote, str) or not quote.strip()
            or quote not in str(row.get('text', ''))):
        return None
    start, end = raw.get('quote_start'), raw.get('quote_end')
    if start is not None or end is not None:
        if (type(start) is not int or type(end) is not int
                or row['text'][start:end] != quote):
            return None
    return {'source_unit_id': identity, 'source_document_id': source_id,
            'page': row.get('page'), 'exact_quote': quote}


def _statement(value):
    text = fold(value)
    kinds = set()
    for kind, pattern in (
        ('balance_sheet', r'\b(?:bang can doi ke toan|bao cao tinh hinh tai chinh|balance sheet|statement of financial position)\b'),
        ('income_statement', r'\b(?:bao cao ket qua (?:hoat dong(?: kinh doanh)?|kinh doanh)|income statement|statement of (?:comprehensive )?income|profit and loss)\b'),
        ('cash_flow', r'\b(?:bao cao luu chuyen tien te|cash flow statement|statement of cash flows?)\b')):
        if re.search(pattern, text):
            kinds.add(kind)
    return kinds


def _cash_balance_row(value):
    """Recognize a complete cash balance label, never a movement substring.

    A cash-flow statement contains both interval movements and opening/closing
    balances. The canonical row label proves which kind of measure this is.
    This function recognizes timepoint wording; it does not produce a date.
    Full matching preserves qualifiers such as net change, FX effect, payment,
    or reconciliation instead of treating their cash mention as a balance.
    """
    text = fold(_clean_label(value))
    # Source note references are presentation suffixes, like the cross-sum
    # formulas already removed by _clean_label; no accounting qualifier is
    # removed. A bare trailing number is retained rather than guessed away.
    text = re.sub(r'\s+(?:notes?|thuyet minh)(?: so)?\s+\d+$', '', text)
    cash_vi = r'(?:tien(?: mat)?(?: va (?:cac khoan )?tuong duong tien)?|(?:cac khoan )?tuong duong tien)'
    period_vi = r'(?:ky(?: bao cao)?|nam(?: tai chinh)?|quy|thang)'
    edge_vi = r'(?:dau|cuoi) ' + period_vi
    vi_point = r'(?:(?:tai (?:thoi diem )?)?(?:so du )?' + edge_vi + r'|tai (?:thoi diem )?(?:ngay )?\d{1,2} (?:thang )?\d{1,2} (?:nam )?\d{4})'
    cash_en = r'(?:cash(?: and (?:cash )?equivalents?)?|cash equivalents?)'
    period_en = r'(?:the )?(?:(?:reporting|financial|fiscal) )?(?:period|year|quarter|month)'
    edge_en = r'(?:beginning|start|end|close) of ' + period_en
    months = r'(?:january|february|march|april|may|june|july|august|september|october|november|december)'
    en_date = r'(?:\d{1,2} ' + months + r' \d{4}|' + months + r' \d{1,2} \d{4}|\d{1,2} \d{1,2} \d{4}|\d{4} \d{1,2} \d{1,2})'
    en_point = r'(?:(?:at |at the |as at |as of )?' + edge_en + r'|(?:at|as at|as of) (?:the )?(?:' + en_date + r'|(?:balance sheet|reporting) date))'
    patterns = (
        r'(?:so du (?:cua )?)?' + cash_vi + r' ' + vi_point,
        r'so du ' + edge_vi + r' (?:cua )?' + cash_vi,
        r'(?:balance of )?' + cash_en + r'(?: balance)? ' + en_point,
        r'(?:opening|closing) (?:balance (?:of )?)?' + cash_en + r'(?: balance)?',
        cash_en + r' (?:opening|closing) balance',
    )
    return any(re.fullmatch(pattern, text) for pattern in patterns)


def build_facts(engine, context):
    """Recheck exact metric/heading ownership and actual canonical headers.

    Temporal kind belongs to the proved statement and complete canonical row
    meaning. Cash-flow movements are durations; its explicitly named opening,
    closing or timepoint cash balances are instants. Notes with no statement
    proof stay unknown. Conflicting occurrences remain conflicts.
    """
    from source_context_resolver_v1 import build_context_index, _canonical_cell
    from source_witness_period_catalog_v2 import _body_rows

    document = engine.document
    source = engine.source_document_id
    index = build_context_index(document.tables, document.registry, document.manifest)
    if index['source_document_id'] != source:
        raise ValueError('SOURCE_FACT_DOCUMENT_IDENTITY_DRIFT')
    registry = index['registry']
    candidates = (getattr(document, 'metadata', {}) or {}).get('candidates', {})
    if not isinstance(candidates, dict):
        raise ValueError('INVALID_SOURCE_METADATA')
    occurrences = {}
    catalog = {fold(_clean_label(row['label'])) for row in context['metric_catalog']}
    for candidate in candidates.values():
        if (not isinstance(candidate, dict) or candidate.get('status') != 'VERIFIED'
                or candidate.get('source_document_id', source) != source):
            continue
        table = index['tables'].get(candidate.get('table_id'))
        if table is None:
            continue
        canonical = [cell for cell in table.get('cells', []) if _canonical_cell(index, cell, table)]
        body = _body_rows(canonical)
        if not body:
            continue
        boundary = min(body)
        cells = {cell.get('id', cell.get('cell_id')): cell for cell in canonical}
        headers = {identity for identity, cell in cells.items() if cell['row'] < boundary}
        owned = {row.get('source_unit_id', row.get('source_id'))
                 for row in index['contexts'][table['table_id']]['rows']}
        statements, heading_proofs = set(), []
        for feature in candidate.get('headings', []):
            proof = _proof(feature.get('proof'), registry, source) if isinstance(feature, dict) else None
            if not proof or proof['source_unit_id'] not in owned | headers:
                continue
            kinds = _statement(proof['exact_quote'])
            if kinds:
                statements.update(kinds)
                heading_proofs.append(proof)
        # Read real header cells too: a metadata list can omit a table title.
        for identity in headers:
            quote = registry[identity]['text']
            kinds = _statement(quote)
            if kinds:
                statements.update(kinds)
                heading_proofs.append(_proof({'source_unit_id': identity, 'exact_quote': quote}, registry, source))
        for feature in candidate.get('metrics', []):
            proof = _proof(feature.get('proof'), registry, source) if isinstance(feature, dict) else None
            if not proof:
                continue
            identity = proof['source_unit_id']
            cell = cells.get(identity)
            # A substring proof is not a full row label. Row coordinates and
            # registry text must already agree with this canonical table.
            if (cell is None or cell['row'] < boundary
                    or _visible(proof['exact_quote']) != _visible(registry[identity]['text'])):
                continue
            label = _safe_label(proof['exact_quote'])
            key = fold(_clean_label(label)) if label else ''
            if not key or key not in catalog:
                continue
            cash_balance = _cash_balance_row(label)
            temporal = {'instant' if kind == 'balance_sheet'
                        or (kind == 'cash_flow' and cash_balance) else 'duration'
                        for kind in statements}
            occurrence = {'table_id': table['table_id'], 'label_proof': proof,
                'statement_types': sorted(statements), 'temporal_kinds': sorted(temporal),
                'cash_timepoint_balance': cash_balance and 'cash_flow' in statements,
                'heading_proofs': list({ _digest(p): p for p in heading_proofs }.values())}
            row = occurrences.setdefault(key, {'label': label, 'occurrences': []})
            if occurrence not in row['occurrences']:
                row['occurrences'].append(occurrence)
    rows = []
    for item in occurrences.values():
        kinds = {kind for occurrence in item['occurrences'] for kind in occurrence['temporal_kinds']}
        unknown = any(not occurrence['temporal_kinds'] for occurrence in item['occurrences'])
        status = 'CONFLICT' if len(kinds) > 1 else 'UNKNOWN' if unknown or not kinds else 'VERIFIED'
        rows.append({**item, 'status': status,
                     'temporal_kind': next(iter(kinds)) if status == 'VERIFIED' else None})
    return _VerifiedFacts({'version': 'source_cashflow_row_semantics_v1',
        'document_id': context['document_id'], 'source_document_id': source,
        'rows': rows}, _TOKEN)


def prompt_facts(context):
    """Nonnumeric identity/type facts only; no registry body or amount cells."""
    result = {}
    for row in verified_rows(context):
        fact = {'source_temporal_kind': row['temporal_kind'] or row['status'].lower()}
        if row['status'] != 'VERIFIED':
            kinds = sorted({kind for occurrence in row['occurrences']
                            for kind in occurrence['statement_types']})
            if kinds:
                fact['source_statement_types'] = kinds
        result[fold(_clean_label(row['label']))] = fact
    return result


def _scoped_temporal(row, requested_statements):
    if not requested_statements:
        return row['status'], row['temporal_kind'], row['occurrences']
    owned = [occurrence for occurrence in row['occurrences']
             if requested_statements & set(occurrence['statement_types'])]
    if not owned:
        return 'UNKNOWN', None, row['occurrences']
    kinds = {kind for occurrence in owned for kind in occurrence['temporal_kinds']}
    unknown = any(not occurrence['temporal_kinds'] for occurrence in owned)
    status = 'CONFLICT' if len(kinds) > 1 else 'UNKNOWN' if unknown or not kinds else 'VERIFIED'
    return status, next(iter(kinds)) if status == 'VERIFIED' else None, owned


def exact_metric_proofs(metrics, texts, context, *, history_texts=()):
    """Each proposed label must equal a maximal literal source-label mention.

    Keeping maximal mentions prevents splitting a compound row label into
    component metrics, or silently dropping one of two explicit row labels.
    Catalog availability alone never proves a user selection.
    """
    rows = {fold(_clean_label(row['label'])): row for row in verified_rows(context)}
    wanted = [fold(_clean_label(metric)) for metric in metrics]
    if not wanted or any(key not in rows for key in wanted):
        return []
    requested_statements = next((kinds for value in reversed(texts)
                                 if (kinds := _statement(value))), set())
    for text, basis in [*((value, 'USER_TEXT') for value in reversed(texts)),
                        *((value, 'CONFIRMED_HISTORY') for value in reversed(history_texts))]:
        folded = fold(text)
        # A positive request followed by an exclusion is still explicit. Only
        # the prefix before the first exclusion may grant a source-label
        # match; an excluded name never becomes an additional requested row.
        # More complex negative-first/correction language stays with V10.
        affirmative = re.split(r'\b(?:khong lay|khong dung|khong tinh|loai|bo)\b',
                               folded, maxsplit=1)[0]
        mentions = [(match.start(), match.end(), key) for key in rows
                    for match in re.finditer(r'(?<!\w)' + re.escape(key) + r'(?!\w)', affirmative)]
        maximal = [mention for mention in mentions if not any(
            other[0] <= mention[0] and other[1] >= mention[1]
            and other[:2] != mention[:2] for other in mentions)]
        if set(wanted) != {mention[2] for mention in maximal}:
            continue
        # A literal generic parent that is also a source row still cannot
        # select among multiple qualified children in the source hierarchy.
        if any(sum(bool(re.search(r'(?<!\w)' + re.escape(key) + r'(?!\w)', other))
                   for other in rows if other != key) >= 2 for key in wanted):
            continue
        result = []
        for key in wanted:
            status, kind, owned = _scoped_temporal(rows[key], requested_statements or _statement(text))
            result.append({'metric': rows[key]['label'], 'basis': basis, 'quote': text,
                'source_label_proofs': [o['label_proof'] for o in owned],
                'temporal_status': status, 'temporal_kind': kind})
        return result
    return []


def temporal_resolution(proofs):
    if not proofs:
        return {'status': 'UNKNOWN', 'kind': None}
    if any(proof['temporal_status'] == 'CONFLICT' for proof in proofs):
        return {'status': 'CONFLICT', 'kind': None}
    kinds = {proof['temporal_kind'] for proof in proofs}
    if None in kinds:
        return {'status': 'UNKNOWN', 'kind': None}
    if len(kinds) > 1:
        return {'status': 'CONFLICT', 'kind': None}
    return {'status': 'VERIFIED', 'kind': next(iter(kinds))}
