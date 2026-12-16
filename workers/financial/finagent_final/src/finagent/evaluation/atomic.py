"""Exact Phase9.2b evaluator; MRR spans full ranked pool."""
import numpy as np
EVAL_K_VALUES=[1,3,5]

def gold_row_keys(gold_ids, cell_meta_by_id):
    keys = set()
    for candidate_id in gold_ids:
        meta = cell_meta_by_id.get(candidate_id)
        if meta is None:
            continue
        keys.add((meta['table_id'], meta['row']))
    return keys

def evaluate_record(record, ceiling_by_qa, structure_ceiling_by_qa, cell_meta_by_id):
    qa_id = record['qa_id']
    ceiling = ceiling_by_qa[qa_id]
    structure_ceiling = structure_ceiling_by_qa[qa_id]
    gold_ids = set(ceiling.get('gold_atomic_ids') or [])
    ranked = record.get('ranked_candidates') or []
    ranked_ids = [row['candidate_id'] for row in ranked]
    first_relevant_rank = None
    for rank, candidate_id in enumerate(ranked_ids, start=1):
        if candidate_id in gold_ids:
            first_relevant_rank = rank
            break
    result = {'qa_id': qa_id, 'category': ceiling.get('category'), 'strategy': record['strategy'], 'original_candidate_available': bool(ceiling.get('question_candidate_coverage')), 'structure_candidate_available': bool(structure_ceiling['complete']), 'gold_count': len(gold_ids), 'MRR': 1.0 / first_relevant_rank if first_relevant_rank else 0.0}
    gold_rows = gold_row_keys(gold_ids, cell_meta_by_id)
    is_table_qa = bool(gold_ids and all((candidate_id.startswith('table_cell-') for candidate_id in gold_ids)))
    result['is_table_qa'] = is_table_qa
    for k in EVAL_K_VALUES:
        top_ids = set(ranked_ids[:k])
        found = len(gold_ids & top_ids)
        result[f'EvidenceRecall@{k}'] = found / len(gold_ids) if gold_ids else 1.0
        result[f'CompleteCoverage@{k}'] = bool(gold_ids and gold_ids.issubset(top_ids))
        if is_table_qa:
            predicted_rows = {(candidate.get('table_id'), candidate.get('row')) for candidate in ranked[:k] if candidate.get('candidate_role') == 'data_cell'}
            row_found = len(gold_rows & predicted_rows)
            result[f'GoldRowRecall@{k}'] = row_found / len(gold_rows) if gold_rows else np.nan
            result[f'GoldRowCompleteCoverage@{k}'] = bool(gold_rows and gold_rows.issubset(predicted_rows))
        else:
            result[f'GoldRowRecall@{k}'] = None
            result[f'GoldRowCompleteCoverage@{k}'] = None
    return result

