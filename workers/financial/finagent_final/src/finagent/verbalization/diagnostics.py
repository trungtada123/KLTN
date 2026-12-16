"""Post-persistence DIAGNOSTIC_ONLY guard. Never gate, retry, repair, or mutate."""
import re
from decimal import Decimal, InvalidOperation

CITATION_PATTERN = re.compile('\\[(E\\d+)\\]')
NUMBER_PATTERN = re.compile('(?<![\\w])[-+]?\\d+(?:[\\.,]\\d+)*(?![\\w])')

def citation_labels_from_text(text):
    return CITATION_PATTERN.findall(str(text or ''))

def parse_number_token(token):
    token = str(token).strip()
    if not token:
        return None
    sign = ''
    if token.startswith('-'):
        sign = '-'
        token = token[1:]
    elif token.startswith('+'):
        token = token[1:]
    if '.' in token and ',' in token:
        if token.rfind(',') > token.rfind('.'):
            token = token.replace('.', '').replace(',', '.')
        else:
            token = token.replace(',', '')
    elif '.' in token:
        parts = token.split('.')
        if len(parts) > 2 and all((len(part) == 3 for part in parts[1:])):
            token = ''.join(parts)
        elif len(parts) == 2 and len(parts[1]) == 3 and (len(parts[0]) >= 1):
            token = ''.join(parts)
    elif ',' in token:
        parts = token.split(',')
        if len(parts) > 2 and all((len(part) == 3 for part in parts[1:])):
            token = ''.join(parts)
        elif len(parts) == 2:
            if len(parts[1]) != 3:
                token = parts[0] + '.' + parts[1]
            else:
                token = ''.join(parts)
    token = sign + token
    try:
        number = Decimal(token)
        normalized = format(number.normalize(), 'f')
        if '.' in normalized:
            normalized = normalized.rstrip('0').rstrip('.')
        return normalized
    except InvalidOperation:
        return None

def numeric_atoms(text):
    values = set()
    for token in NUMBER_PATTERN.findall(str(text or '')):
        normalized = parse_number_token(token)
        if normalized is not None:
            values.add(normalized)
    return values

def allowed_numbers_for_plan(plan):
    allowed = set()
    allowed |= numeric_atoms(plan['question'])
    for evidence in plan['allowed_evidence']:
        allowed |= numeric_atoms(evidence.get('text'))
        allowed |= numeric_atoms(evidence.get('value'))
    calculation = plan.get('calculation')
    if calculation:
        allowed |= numeric_atoms(calculation.get('result'))
        allowed |= numeric_atoms(calculation.get('formula'))
        for operand in calculation.get('operands') or []:
            allowed |= numeric_atoms(operand.get('value'))
    return allowed

def same_number(first, second):
    a = parse_number_token(str(first))
    b = parse_number_token(str(second))
    if a is None or b is None:
        return False
    try:
        return Decimal(a) == Decimal(b)
    except Exception:
        return False

def diagnose_answers(plans, answers):
    RUN_QA_IDS = [p['qa_id'] for p in plans]
    PLAN_BY_QA = {p['qa_id']: p for p in plans}
    FINAL_BY_QA = {a['qa_id']: a for a in answers}
    GUARD_ROWS = []
    for qa_id in RUN_QA_IDS:
        plan = PLAN_BY_QA[qa_id]
        answer = FINAL_BY_QA[qa_id]
        answer_text = answer.get('answer_text') or ''
        allowed_labels = set(plan['allowed_evidence_labels'])
        declared_labels = set(answer.get('used_evidence_labels') or [])
        cited_labels = set(citation_labels_from_text(answer_text))
        citation_subset_valid = bool(declared_labels.issubset(allowed_labels) and cited_labels.issubset(allowed_labels))
        citation_declared_matches_text = declared_labels == cited_labels
        if plan['status'] == 'ready':
            citation_complete = cited_labels == allowed_labels
        else:
            citation_complete = len(cited_labels) == 0
        generated_numbers = numeric_atoms(answer_text)
        allowed_numbers = allowed_numbers_for_plan(plan)
        unsupported_numbers = sorted(generated_numbers - allowed_numbers)
        numbers_supported = len(unsupported_numbers) == 0
        if plan['answer_mode'] == 'calculation' and plan['status'] == 'ready':
            frozen_result = plan['calculation']['result']
            copied_result = answer.get('copied_result')
            result_preserved = same_number(frozen_result, copied_result)
            frozen_normalized = parse_number_token(str(frozen_result))
            result_appears_in_answer = frozen_normalized in generated_numbers
        else:
            result_preserved = True
            result_appears_in_answer = True
        plan_fingerprint_unchanged = answer.get('plan_fingerprint') == plan['plan_fingerprint']
        deterministic_faithfulness_guard = bool(citation_subset_valid and citation_declared_matches_text and citation_complete and numbers_supported and result_preserved and result_appears_in_answer and plan_fingerprint_unchanged)
        GUARD_ROWS.append({'qa_id': qa_id, 'answer_mode': plan['answer_mode'], 'status': plan['status'], 'allowed_labels': sorted(allowed_labels), 'declared_labels': sorted(declared_labels), 'cited_labels': sorted(cited_labels), 'CitationSubsetValid': citation_subset_valid, 'CitationDeclaredMatchesText': citation_declared_matches_text, 'CitationComplete': citation_complete, 'NumbersSupported': numbers_supported, 'unsupported_numbers': unsupported_numbers, 'CalculationResultPreserved': result_preserved, 'CalculationResultAppearsInAnswer': result_appears_in_answer, 'PlanFingerprintUnchanged': plan_fingerprint_unchanged, 'DeterministicFaithfulnessGuard': deterministic_faithfulness_guard})
    return GUARD_ROWS

