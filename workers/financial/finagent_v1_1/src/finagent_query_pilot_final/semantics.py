"""C4 source proofs, with an explicit entire-row request for a proved parent.

The canonical C4 ownership/attestation checks are reused unchanged. Availability
alone still cannot select an ambiguous parent or any child of that parent.
"""
import re

from finagent_query_cashflow_semantics.semantics import (
    build_facts, prompt_facts, verified_rows, temporal_resolution,
    _statement, _scoped_temporal, _cash_balance_row)
from finagent_query_cashflow_semantics.guard import fold, _clean_label

_NEGATIVE = re.compile(r'\bkhong (?:lay|dung|tinh|hoi|thay(?: bang)?)\b|'
                       r'(?:^|\bzzclauseboundaryzz\s+)(?:bo|loai)\b')


def _marked_text(text):
    return fold(re.sub(r'[,;.!?]', ' zzclauseboundaryzz ', str(text)))


def affirmative_prefix(text):
    """A name inside an exclusion cannot grant a positive source-row proof."""
    # Keep clause positions while folding. Bare 'bộ' in 'toàn bộ mục' and
    # 'loại' in 'các loại' are nouns, not negative commands.
    marked = _marked_text(text)
    marker = r'\bzzclauseboundaryzz\b'
    negative = _NEGATIVE.search(marked)
    prefix = marked[:negative.start()] if negative else marked
    return ' '.join(re.sub(marker, ' ', prefix).split())


def negative_clauses(text):
    """Only explicit negative commands, bounded by their own text clause."""
    marked = _marked_text(text)
    for negative in _NEGATIVE.finditer(marked):
        yield re.split(r'\b(?:zzclauseboundaryzz|di|nua)\b',
                       marked[negative.end():], maxsplit=1)[0].strip()


def literal_mentions(text, labels):
    mentions = [(match.start(), match.end(), key) for key in labels
                for match in re.finditer(r'(?<!\w)' + re.escape(key) + r'(?!\w)', text)]
    return [mention for mention in mentions if not any(
        other[0] <= mention[0] and other[1] >= mention[1]
        and other[:2] != mention[:2] for other in mentions)]


def exact_metric_proofs(metrics, texts, context, *, history_texts=()):
    """Prove literal maximal labels, including an explicitly requested whole row.

    A generic source parent remains ambiguous. Only an entire-item instruction
    such as 'cả mục' or 'tổng mục này' can select that exact canonical row; it
    never authorizes an aggregation or a narrower child label.
    """
    rows = {fold(_clean_label(row['label'])): row for row in verified_rows(context)}
    wanted = [fold(_clean_label(metric)) for metric in metrics]
    if not wanted or any(key not in rows for key in wanted):
        return []
    requested_statements = next((kinds for value in reversed(texts)
                                 if (kinds := _statement(value))), set())
    for text, basis in [*((value, 'USER_TEXT') for value in reversed(texts)),
                        *((value, 'CONFIRMED_HISTORY') for value in reversed(history_texts))]:
        affirmative = affirmative_prefix(text)
        maximal = literal_mentions(affirmative, rows)
        if set(wanted) != {mention[2] for mention in maximal}:
            continue
        whole_item = bool(re.search(
            r'\b(?:ca muc|toan bo muc|tong muc|ca chi tieu|toan bo chi tieu|tong chi tieu)\b',
            affirmative))
        if not whole_item and any(sum(bool(re.search(
                r'(?<!\w)' + re.escape(key) + r'(?!\w)', other))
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
