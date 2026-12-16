"""Cell18 plan builder: notebook maps become explicit deterministic inputs."""
from .common import normalize_text,sha256_object

OPERATION_UNIT_HINT = {'growth_rate': '%', 'ratio_percentage': '%', 'margin': '%', 'share_percentage': '%', 'ratio': 'lần', 'difference': None, 'sum': None, 'average': None}

def evidence_text(qa_id, evidence_id, candidate_meta_by_qa):
    candidate = candidate_meta_by_qa.get(qa_id, {}).get(evidence_id)
    if candidate is None:
        return {'candidate_found': False, 'text': ''}
    candidate_role = candidate.get('candidate_role')
    candidate_type = candidate.get('candidate_type')
    if candidate_role == 'data_cell' or candidate_type == 'table_cell':
        pieces = []
        row_label = candidate.get('row_label')
        if row_label:
            pieces.append(f'Chỉ tiêu: {row_label}')
        column_path = candidate.get('column_path') or []
        if isinstance(column_path, str):
            column_path = [column_path]
        if column_path:
            pieces.append('Cột: ' + ' > '.join((str(item) for item in column_path)))
        period_aliases = candidate.get('period_aliases') or []
        if isinstance(period_aliases, str):
            period_aliases = [period_aliases]
        if period_aliases:
            pieces.append('Kỳ: ' + ' | '.join((str(item) for item in period_aliases)))
        value = candidate.get('value')
        if value is not None:
            pieces.append(f'Giá trị: {value}')
        text = '\n'.join(pieces)
        if not text:
            text = str(candidate.get('selector_text') or '')
    else:
        text = str(candidate.get('selector_text') or candidate.get('text') or candidate.get('content') or candidate.get('markdown') or '')
    return {'candidate_found': True, 'candidate_role': candidate_role, 'candidate_type': candidate_type, 'page': candidate.get('page') or candidate.get('page_number'), 'table_id': candidate.get('table_id'), 'row': candidate.get('row'), 'col': candidate.get('col'), 'value': candidate.get('value'), 'text': normalize_text(text)}

def build_plan(qa_id, trace_by_qa, calc_plan_by_qa, candidate_meta_by_qa):
    trace = trace_by_qa[qa_id]
    question = str(trace.get('question') or '')
    route = trace.get('route')
    selected_ids = list(trace.get('selected_evidence_ids') or [])
    evidence = []
    for index, evidence_id in enumerate(selected_ids, start=1):
        rendered = evidence_text(qa_id, evidence_id, candidate_meta_by_qa)
        evidence.append({'label': f'E{index}', 'evidence_id': evidence_id, **rendered})
    if route == 'calculation':
        calc = calc_plan_by_qa.get(qa_id, {})
        operation = calc.get('operation')
        result = calc.get('rounded_result') if calc.get('rounded_result') is not None else calc.get('result')
        planner_ready = bool(calc.get('planner_ready'))
        ready = bool(planner_ready and result is not None and evidence)
        answer_mode = 'calculation'
        status = 'ready' if ready else 'insufficient_support'
        calculation = {'operation': operation, 'formula_id': calc.get('formula_id'), 'formula': calc.get('formula'), 'operands': calc.get('operands') or [], 'result': result, 'unit_hint': OPERATION_UNIT_HINT.get(operation), 'planner_ready': planner_ready, 'constraint_level': calc.get('constraint_level'), 'relation': calc.get('relation')}
    else:
        answer_mode = 'evidence'
        calculation = None
        ready = bool(evidence)
        status = 'ready' if ready else 'insufficient_support'
    canonical_direct_value = None
    if answer_mode == 'evidence' and len(evidence) == 1:
        canonical_direct_value = evidence[0].get('value')
    plan = {'qa_id': qa_id, 'question': question, 'frozen_route': route, 'answer_mode': answer_mode, 'status': status, 'allowed_evidence': evidence, 'allowed_evidence_labels': [item['label'] for item in evidence], 'allowed_evidence_ids': [item['evidence_id'] for item in evidence], 'canonical_direct_value': canonical_direct_value, 'calculation': calculation, 'verbalization_contract': {'may_retrieve': False, 'may_change_route': False, 'may_change_evidence': False, 'may_change_operation': False, 'may_change_formula': False, 'may_recompute': False, 'may_add_external_facts': False, 'must_cite_only_allowed_evidence': True}}
    plan['plan_fingerprint'] = sha256_object(plan)
    return plan

def build_structured_plans(traces, candidate_sets, e1_plans):
    trace_by_qa = {row["qa_id"]: row for row in traces}
    calc_plan_by_qa = {row["qa_id"]: row for row in e1_plans}
    candidate_meta_by_qa = {row["qa_id"]: {item["candidate_id"]: item for item in row.get("candidates", []) if item.get("candidate_id")} for row in candidate_sets}
    if len(trace_by_qa) != len(traces):
        raise ValueError("Duplicate trace qa_id")
    return [build_plan(row["qa_id"], trace_by_qa, calc_plan_by_qa, candidate_meta_by_qa) for row in traces]

