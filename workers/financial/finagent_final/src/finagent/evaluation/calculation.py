"""Exact Phase9.4 calculation evaluation; arithmetic != operand correctness."""
import re
import math
import numpy as np
import unicodedata
from decimal import Decimal, InvalidOperation

OPERATION_ALIASES = {'growth_rate': 'growth_rate', 'growth': 'growth_rate', 'percentage_change': 'growth_rate', 'percent_change': 'growth_rate', 'growth_percentage': 'growth_rate', 'difference': 'difference', 'subtract': 'difference', 'subtraction': 'difference', 'ratio_percentage': 'ratio_percentage', 'percentage_ratio': 'ratio_percentage', 'margin': 'margin', 'profit_margin': 'margin', 'share_percentage': 'share_percentage', 'percentage_share': 'share_percentage', 'ratio': 'ratio', 'divide': 'ratio', 'division': 'ratio', 'sum': 'sum', 'addition': 'sum', 'average': 'average', 'mean': 'average'}

def fold_text(text):
    text = str(text or '').lower()
    text = text.replace('đ', 'd')
    text = unicodedata.normalize('NFD', text)
    text = ''.join((char for char in text if unicodedata.category(char) != 'Mn'))
    text = re.sub('\\s+', ' ', text)
    return text.strip()

def parse_decimal(value):
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, np.integer)):
        return Decimal(int(value))
    if isinstance(value, (float, np.floating)):
        if not math.isfinite(float(value)):
            return None
        return Decimal(str(value))
    text = str(value).strip()
    if not text:
        return None
    negative = False
    if text.startswith('(') and text.endswith(')'):
        negative = True
        text = text[1:-1]
    text = text.replace('−', '-').replace('–', '-').replace('%', '').replace(' ', '')
    text = re.sub('[^0-9,.\\-+]', '', text)
    if not text:
        return None
    if '.' in text and ',' in text:
        if text.rfind(',') > text.rfind('.'):
            text = text.replace('.', '')
            text = text.replace(',', '.')
        else:
            text = text.replace(',', '')
    elif '.' in text:
        parts = text.split('.')
        if len(parts) > 2 and all((len(part) == 3 for part in parts[1:])):
            text = ''.join(parts)
        elif len(parts) == 2 and len(parts[1]) == 3 and (len(parts[0].lstrip('+-')) >= 1):
            text = ''.join(parts)
    elif ',' in text:
        parts = text.split(',')
        if len(parts) > 2 and all((len(part) == 3 for part in parts[1:])):
            text = ''.join(parts)
        elif len(parts) == 2 and len(parts[1]) == 3:
            text = ''.join(parts)
        else:
            text = text.replace(',', '.')
    try:
        number = Decimal(text)
        if negative:
            number = -number
        return number
    except InvalidOperation:
        return None

def recursive_get_first(obj, keys):
    if isinstance(obj, dict):
        for key in keys:
            if key in obj and obj[key] is not None:
                return obj[key]
        for value in obj.values():
            result = recursive_get_first(value, keys)
            if result is not None:
                return result
    elif isinstance(obj, list):
        for item in obj:
            result = recursive_get_first(item, keys)
            if result is not None:
                return result
    return None

def normalize_operation(operation):
    if operation is None:
        return None
    key = fold_text(operation)
    key = re.sub('[^a-z0-9]+', '_', key).strip('_')
    return OPERATION_ALIASES.get(key, key)

def trace_inputs(trace):
    inputs = recursive_get_first(trace, ['inputs', 'operands'])
    if isinstance(inputs, list):
        return inputs
    return []

def input_source_unit_id(item):
    if not isinstance(item, dict):
        return None
    return item.get('source_unit_id') or item.get('candidate_id') or item.get('cell_id')

def gold_evidence_ids_from_trace(trace):
    ids = []
    for item in trace_inputs(trace):
        source_id = input_source_unit_id(item)
        if source_id:
            ids.append(source_id)
    return list(dict.fromkeys(ids))

def normalize_gold_role(raw_role, operation):
    role = fold_text(raw_role)
    if operation in {'growth_rate', 'difference'}:
        if any((key in role for key in ['current', 'nam nay', 'ky nay', 'this', 'new', 'present'])):
            return 'current'
        if any((key in role for key in ['previous', 'prior', 'nam truoc', 'ky truoc', 'old', 'baseline'])):
            return 'previous'
    if operation == 'margin':
        if 'profit' in role or 'loi nhuan' in role:
            return 'profit'
        if 'revenue' in role or 'doanh thu' in role:
            return 'revenue'
    if operation == 'share_percentage':
        if 'part' in role or 'component' in role or 'phan' in role:
            return 'part'
        if 'total' in role or 'tong' in role:
            return 'total'
    if operation in {'ratio', 'ratio_percentage'}:
        if 'numerator' in role or 'tu so' in role:
            return 'numerator'
        if 'denominator' in role or 'mau so' in role:
            return 'denominator'
    return None

def gold_role_map(trace, operation):
    role_map = {}
    for item in trace_inputs(trace):
        if not isinstance(item, dict):
            continue
        source_id = input_source_unit_id(item)
        raw_role = item.get('role') or item.get('name') or item.get('variable')
        normalized = normalize_gold_role(raw_role, operation)
        if normalized and source_id:
            role_map[normalized] = source_id
    return role_map

def gold_operation(qa_id, trace, gold_by_id):
    operation = recursive_get_first(trace, ['operation', 'operation_type'])
    if operation is None:
        qa = gold_by_id.get(qa_id, {})
        calculation = qa.get('calculation')
        if isinstance(calculation, dict):
            operation = calculation.get('operation') or calculation.get('operation_type')
    return normalize_operation(operation)

def expected_result_from_trace(qa_id, trace, gold_by_id):
    value = recursive_get_first(trace, ['result', 'expected_result', 'gold_result', 'calculated_result'])
    parsed = parse_decimal(value)
    if parsed is not None:
        return parsed
    qa = gold_by_id.get(qa_id, {})
    for key in ['gold_answer', 'answer', 'expected_answer']:
        parsed = parse_decimal(qa.get(key))
        if parsed is not None:
            return parsed
    calculation = qa.get('calculation')
    if isinstance(calculation, dict):
        for key in ['result', 'answer', 'expected_result']:
            parsed = parse_decimal(calculation.get(key))
            if parsed is not None:
                return parsed
    return None

def numeric_close(predicted, expected):
    if predicted is None or expected is None:
        return None
    diff = abs(predicted - expected)
    if diff <= Decimal('0.02'):
        return True
    denominator = max(abs(expected), Decimal('1'))
    relative_error = diff / denominator
    return bool(relative_error <= Decimal('0.000001'))

def predicted_role_map(plan):
    return {operand['role']: operand['evidence_id'] for operand in plan.get('operands') or []}

def predicted_operand_set(plan):
    return {operand['evidence_id'] for operand in plan.get('operands') or []}

def evaluate_plan(qa_id, plan, trace, mode, gold_by_id):
    gold_op = gold_operation(qa_id, trace, gold_by_id)
    gold_ids = set(gold_evidence_ids_from_trace(trace))
    predicted_op = plan.get('operation')
    predicted_formula = plan.get('formula_id')
    operation_accuracy = predicted_op == gold_op
    formula_accuracy = predicted_formula == gold_op
    predicted_ids = predicted_operand_set(plan)
    operand_evidence_exact = predicted_ids == gold_ids
    gold_roles = gold_role_map(trace, gold_op)
    predicted_roles = predicted_role_map(plan)
    if gold_roles:
        role_matches = [predicted_roles.get(role) == evidence_id for role, evidence_id in gold_roles.items()]
        operand_role_accuracy = all(role_matches) if role_matches else None
    else:
        operand_role_accuracy = None
    expected_result = expected_result_from_trace(qa_id, trace, gold_by_id)
    predicted_result = plan.get('rounded_result')
    if isinstance(predicted_result, str):
        predicted_result = parse_decimal(predicted_result)
    if isinstance(predicted_result, Decimal):
        pass
    elif predicted_result is not None:
        predicted_result = parse_decimal(predicted_result)
    arithmetic_accuracy = numeric_close(predicted_result, expected_result)
    plan_exact = bool(operation_accuracy and formula_accuracy and operand_evidence_exact)
    calculation_correct = bool(arithmetic_accuracy is True)
    return {'qa_id': qa_id, 'mode': mode, 'gold_operation': gold_op, 'predicted_operation': predicted_op, 'OperationAccuracy': operation_accuracy, 'FormulaTemplateAccuracy': formula_accuracy, 'gold_evidence_ids': sorted(gold_ids), 'predicted_operand_evidence_ids': sorted(predicted_ids), 'OperandEvidenceExactMatch': operand_evidence_exact, 'gold_role_map': gold_roles, 'predicted_role_map': predicted_roles, 'OperandRoleAccuracy': operand_role_accuracy, 'PlannerReady': bool(plan.get('planner_ready')), 'execution_status': plan.get('execution_status'), 'expected_result': expected_result, 'predicted_result': predicted_result, 'ArithmeticAccuracy': arithmetic_accuracy, 'PlanExactMatch': plan_exact, 'CalculationAccuracy': calculation_correct}
