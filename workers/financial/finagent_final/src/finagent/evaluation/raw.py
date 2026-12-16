"""Exact Phase6 evaluator: raw chunk coverage, not atomic coverage."""
import html
import re
import numpy as np

def normalize_text(text):
    if text is None:
        return ''
    text = str(text)
    text = re.sub('<br\\s*/?>', ' ', text, flags=re.IGNORECASE)
    text = re.sub('<[^>]+>', ' ', text)
    text = html.unescape(text)
    text = text.lower()
    text = re.sub('\\s+', ' ', text)
    return text.strip()

def compact_numeric_text(text):
    text = normalize_text(text)
    text = re.sub('(?<=\\d)[.,\\s](?=\\d)', '', text)
    return text

def page_matches(result, evidence):
    gold_page = evidence.get('page')
    retrieved_page = result.get('page')
    if gold_page is None:
        return True
    return retrieved_page == gold_page

def matches_table_evidence(result, evidence):
    """
    Phase 6 corpus cố định = C1 whole-table.

    Vì vậy:
        correct table_id
        + correct page
    => evidence cell nằm trong retrieved table chunk.

    Có content fallback để evaluator robust hơn.
    """
    if not page_matches(result, evidence):
        return False
    gold_table = evidence.get('table_id')
    result_table = result.get('table_id')
    if result_table is not None and gold_table is not None:
        return result_table == gold_table
    content = normalize_text(result.get('content'))
    compact_content = compact_numeric_text(result.get('content'))
    row_label = evidence.get('normalized_row_label')
    normalized_value = evidence.get('normalized_value')
    numeric_value = evidence.get('numeric_value')
    label_match = True
    if row_label:
        label_match = row_label in content
    value_match = False
    if numeric_value:
        compact_gold = str(numeric_value).replace('.', '').replace(',', '').replace(' ', '')
        value_match = compact_gold in compact_content
    elif normalized_value:
        value_match = normalized_value in content
    else:
        value_match = True
    return label_match and value_match

def matches_text_evidence(result, evidence):
    if not page_matches(result, evidence):
        return False
    quote = evidence.get('normalized_quote')
    if not quote:
        return False
    content = normalize_text(result.get('content'))
    return quote in content

def matches_evidence(result, evidence):
    source_type = evidence.get('source_type')
    if source_type == 'table':
        return matches_table_evidence(result, evidence)
    if source_type == 'text':
        return matches_text_evidence(result, evidence)
    return False

def matched_evidence_indices(result, evidence_targets):
    matched = []
    for idx, evidence in enumerate(evidence_targets):
        if matches_evidence(result, evidence):
            matched.append(idx)
    return matched

def evaluate_question(retriever, gold, record):
    evidence_targets = gold['evidence_targets']
    n_evidence = len(evidence_targets)
    results = record.get('results') or []
    rank_matches = {}
    for result in results:
        rank = result['rank']
        rank_matches[rank] = matched_evidence_indices(result, evidence_targets)
    p_at_1 = 1.0 if rank_matches.get(1, []) else 0.0
    first_relevant_rank = None
    for rank in sorted(rank_matches):
        if rank_matches[rank]:
            first_relevant_rank = rank
            break
    mrr = 1.0 / first_relevant_rank if first_relevant_rank else 0.0

    def coverage_at(k):
        covered = set()
        for rank, matches in rank_matches.items():
            if rank <= k:
                covered.update(matches)
        hit = 1.0 if covered else 0.0
        evidence_recall = len(covered) / n_evidence if n_evidence else 0.0
        complete = 1.0 if n_evidence > 0 and len(covered) == n_evidence else 0.0
        return (hit, evidence_recall, complete, sorted(covered))
    hit_at_3, evidence_recall_at_3, complete_at_3, covered_at_3 = coverage_at(3)
    hit_at_5, evidence_recall_at_5, complete_at_5, covered_at_5 = coverage_at(5)
    gold_pages = {evidence.get('page') for evidence in evidence_targets if evidence.get('page') is not None}
    if results:
        top1_page = results[0].get('page')
        correct_page_at_1 = 1.0 if top1_page in gold_pages else 0.0
    else:
        correct_page_at_1 = 0.0
    gold_table_ids = {evidence.get('table_id') for evidence in evidence_targets if evidence.get('source_type') == 'table' and evidence.get('table_id') is not None}
    if gold_table_ids:
        correct_table_at_5 = float(any((result.get('table_id') in gold_table_ids for result in results[:5])))
    else:
        correct_table_at_5 = np.nan
    return {'retriever': retriever, 'qa_id': gold['qa_id'], 'category': gold.get('category'), 'n_gold_evidence': n_evidence, 'P@1': p_at_1, 'Hit@3': hit_at_3, 'Hit@5': hit_at_5, 'MRR': mrr, 'EvidenceRecall@3': evidence_recall_at_3, 'EvidenceRecall@5': evidence_recall_at_5, 'CompleteCoverage@3': complete_at_3, 'CompleteCoverage@5': complete_at_5, 'CorrectPage@1': correct_page_at_1, 'CorrectTable@5': correct_table_at_5, 'first_relevant_rank': first_relevant_rank, 'covered_evidence_at_3': covered_at_3, 'covered_evidence_at_5': covered_at_5, 'search_latency_ms': record.get('search_latency_ms')}

