"""Exact P3 baseline needed by frozen C2_TARGET."""
import math
import numpy as np
from collections import defaultdict
SOURCE_PROVENANCE = {'classification': 'EXACT_VERIFIED_FUNCTIONS_LEXICAL_CONTEXT_PACKAGING', 'artifact': 'phase9_9_reconstruction_audit/blocker_resolution/verified_component_bundle.json', 'artifact_sha256': 'c1d1dd19364802b4f60a2b7162abaf0c1a7712dd5e05555f660ee4451cb4cdd9', 'fragments': [{'name': 'SELECTION_WINDOW', 'kind': 'Assign', 'source_line': 296, 'sha256': 'ff797ff7526cd1fa2aad58136a0d82a9b4e14e8abcce4e9a44e643a23f9c448a'}, {'name': 'normalized_top_window', 'kind': 'FunctionDef', 'source_line': 716, 'sha256': '23ab3aa18db463d724f63f34e6a80221c0ebed8802a394d1e3e17f65f35ff7b7'}, {'name': 'gap_prefix', 'kind': 'FunctionDef', 'source_line': 928, 'sha256': '90a6f74d290e3c1fa3bf3bd3819ec3381fb2e2da732deb5454ae934526d796c1'}, {'name': 'group_key', 'kind': 'FunctionDef', 'source_line': 1086, 'sha256': 'afda6280f5f411eccdb50d05325f7bec3edc8d33f08170e19b49d2b0bcd67199'}, {'name': 'build_groups', 'kind': 'FunctionDef', 'source_line': 1127, 'sha256': '92f18a5755a99f17c6adb2f637d9120a6b1a029fa384b928900477dcc8dd1b99'}, {'name': 'selector_p3', 'kind': 'FunctionDef', 'source_line': 1234, 'sha256': 'c5efa4b9a26cdad9a8ce3433a33ad262829237b3ad5985d1d0fee378f1450c40'}], 'transformation': 'AST unparse; identical statements/functions nested in explicit lexical context; no dynamic notebook execution'}

def select_p3(RANKING_BY_QA, return_details=False):
    SELECTION_WINDOW = 5

    def normalized_top_window(ranking_record):
        ranked = [dict(candidate) for candidate in (ranking_record.get('ranked_candidates') or [])[:SELECTION_WINDOW]]
        if not ranked:
            return []
        scores = np.array([float(candidate['score']) for candidate in ranked], dtype=float)
        max_score = float(np.max(scores))
        min_score = float(np.min(scores))
        if math.isclose(max_score, min_score, rel_tol=1e-12, abs_tol=1e-12):
            for candidate in ranked:
                candidate['relative_score'] = 1.0
        else:
            denominator = max_score - min_score
            for candidate in ranked:
                candidate['relative_score'] = (float(candidate['score']) - min_score) / denominator
        return ranked

    def gap_prefix(items, gap_threshold, score_key='relative_score'):
        if not items:
            return []
        if len(items) == 1:
            return [items[0]]
        gaps = []
        for index in range(len(items) - 1):
            current_score = float(items[index][score_key])
            next_score = float(items[index + 1][score_key])
            gaps.append(current_score - next_score)
        largest_gap_index = int(np.argmax(gaps))
        largest_gap = float(gaps[largest_gap_index])
        if largest_gap >= gap_threshold:
            prefix_size = largest_gap_index + 1
        else:
            prefix_size = 1
        return items[:prefix_size]

    def group_key(candidate):
        if candidate.get('candidate_role') == 'data_cell' and candidate.get('table_id') is not None and (candidate.get('row') is not None):
            return ('table_row', candidate.get('table_id'), candidate.get('row'))
        return ('atomic_text', candidate['candidate_id'])

    def build_groups(ranked):
        grouped = defaultdict(list)
        for candidate in ranked:
            grouped[group_key(candidate)].append(candidate)
        groups = []
        for key, members in grouped.items():
            members = sorted(members, key=lambda candidate: (-candidate['relative_score'], candidate['rank']))
            group_score = max((candidate['relative_score'] for candidate in members))
            best_rank = min((candidate['rank'] for candidate in members))
            groups.append({'group_key': key, 'group_type': key[0], 'relative_score': float(group_score), 'best_rank': int(best_rank), 'members': members})
        groups.sort(key=lambda group: (-group['relative_score'], group['best_rank']))
        return groups

    def selector_p3(ranking, row_gap_threshold, cell_gap_threshold):
        ranked = ranking['ranked_candidates']
        if not ranked:
            return []
        groups = build_groups(ranked)
        selected_groups = gap_prefix(items=groups, gap_threshold=row_gap_threshold, score_key='relative_score')
        selected_candidates = []
        for group in selected_groups:
            members = group['members']
            if group['group_type'] == 'atomic_text':
                selected_candidates.append(members[0])
                continue
            selected_cells = gap_prefix(items=members, gap_threshold=cell_gap_threshold, score_key='relative_score')
            selected_candidates.extend(selected_cells)
        dedup = {}
        for candidate in selected_candidates:
            candidate_id = candidate['candidate_id']
            if candidate_id not in dedup:
                dedup[candidate_id] = candidate
        selected_candidates = list(dedup.values())
        selected_candidates.sort(key=lambda candidate: candidate['rank'])
        return selected_candidates[:SELECTION_WINDOW]
    selected = {qa_id: selector_p3(dict(record, ranked_candidates=normalized_top_window(record)), row_gap_threshold=1.0, cell_gap_threshold=0.35) for qa_id, record in RANKING_BY_QA.items()}
    if return_details:
        return selected
    return {qa_id: [candidate['candidate_id'] for candidate in rows] for qa_id, rows in selected.items()}
