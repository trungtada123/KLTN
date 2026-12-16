"""Exact Phase9.5 cell17 post-hoc predicates and failure attribution."""

def normalize_id_list(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        output = []
        for item in value:
            if isinstance(item, str):
                output.append(item)
            elif isinstance(item, dict):
                for key in ['candidate_id', 'evidence_id', 'source_unit_id', 'cell_id', 'block_id']:
                    if item.get(key):
                        output.append(str(item[key]))
                        break
        return output
    return []

def row_qa_id(row):
    return row.get('qa_id') or row.get('id')

def set_metrics(predicted, gold):
    predicted = set(predicted)
    gold = set(gold)
    intersection = predicted & gold
    precision = len(intersection) / len(predicted) if predicted else 0.0
    recall = len(intersection) / len(gold) if gold else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {'exact': predicted == gold, 'complete': bool(gold and gold.issubset(predicted)), 'precision': precision, 'recall': recall, 'f1': f1}

def candidate_has_grounding(qa_id, evidence_id, candidate_meta_by_qa):
    meta = candidate_meta_by_qa.get(qa_id, {}).get(evidence_id)
    if meta is None:
        return False
    for field in ['page', 'page_number', 'grounding', 'source_grounding', 'source_groundings', 'table_id', 'block_id', 'source_unit_id']:
        if meta.get(field) is not None:
            return True
    return False

def evaluate_layered(trace_by_qa, gold_by_qa, gold_evidence_by_qa, gold_calc_ids, calculation_metrics_by_qa, candidate_meta_by_qa):
    QA_IDS = sorted(gold_by_qa)
    PER_QUESTION_ROWS = []
    for qa_id in QA_IDS:
        trace = trace_by_qa[qa_id]
        gold_ids = set(gold_evidence_by_qa[qa_id])
        retrieved_ids = set(trace.get('retrieved_evidence_ids') or [])
        selected_ids = set(trace.get('selected_evidence_ids') or [])
        candidate_ids = set(candidate_meta_by_qa.get(qa_id, {}).keys())
        gold_calc = qa_id in gold_calc_ids
        pred_calc = bool(trace.get('predicted_calculation'))
        route_correct = gold_calc == pred_calc
        candidate_complete = bool(gold_ids.issubset(candidate_ids))
        candidate_recall = len(gold_ids & candidate_ids) / len(gold_ids)
        retrieval_complete = bool(gold_ids.issubset(retrieved_ids))
        retrieval_recall = len(gold_ids & retrieved_ids) / len(gold_ids)
        selection = set_metrics(selected_ids, gold_ids)
        operation_accuracy = None
        formula_accuracy = None
        operand_exact = None
        operand_role_accuracy = None
        arithmetic_accuracy = None
        plan_exact = None
        calculation_accuracy = None
        if gold_calc:
            calc_row = calculation_metrics_by_qa[qa_id]
            operation_accuracy = bool(calc_row.get('OperationAccuracy'))
            formula_accuracy = bool(calc_row.get('FormulaTemplateAccuracy'))
            operand_exact = bool(calc_row.get('OperandEvidenceExactMatch'))
            role_value = calc_row.get('OperandRoleAccuracy')
            operand_role_accuracy = None if role_value is None else bool(role_value)
            arithmetic_value = calc_row.get('ArithmeticAccuracy')
            arithmetic_accuracy = None if arithmetic_value is None else bool(arithmetic_value)
            plan_exact = bool(calc_row.get('PlanExactMatch'))
            calculation_accuracy = bool(calc_row.get('CalculationAccuracy'))
        selected_candidate_resolvable = bool(selected_ids and all((evidence_id in candidate_ids for evidence_id in selected_ids)))
        selected_grounding_resolvable = bool(selected_ids and all((candidate_has_grounding(qa_id, evidence_id, candidate_meta_by_qa) for evidence_id in selected_ids)))
        if gold_calc:
            grounded_plan_complete = bool(route_correct and selection['complete'] and calculation_accuracy and selected_grounding_resolvable)
            grounded_plan_exact = bool(route_correct and plan_exact and selected_grounding_resolvable)
        else:
            grounded_plan_complete = bool(route_correct and selection['complete'] and selected_grounding_resolvable)
            grounded_plan_exact = bool(route_correct and selection['exact'] and selected_grounding_resolvable)
        failure_flags = []
        if not candidate_complete:
            failure_flags.append('candidate_generation_failure')
        if not route_correct:
            failure_flags.append('routing_failure')
        if candidate_complete and (not retrieval_complete):
            failure_flags.append('ranking_failure')
        if gold_calc:
            if pred_calc and operation_accuracy is False:
                failure_flags.append('operation_detection_failure')
            if pred_calc and retrieval_complete and (operand_exact is False):
                failure_flags.append('operand_selection_failure')
            if pred_calc and formula_accuracy is False:
                failure_flags.append('formula_failure')
            if pred_calc and arithmetic_accuracy is False:
                failure_flags.append('arithmetic_failure')
        elif route_correct and retrieval_complete and (not selection['complete']):
            failure_flags.append('evidence_selection_failure')
        if not selected_grounding_resolvable:
            failure_flags.append('grounding_failure')
        if grounded_plan_complete:
            primary_failure = 'success'
        elif not candidate_complete:
            primary_failure = 'candidate_generation_failure'
        elif not route_correct:
            primary_failure = 'routing_failure'
        elif not retrieval_complete:
            primary_failure = 'ranking_failure'
        elif gold_calc and operation_accuracy is False:
            primary_failure = 'operation_detection_failure'
        elif gold_calc and operand_exact is False:
            primary_failure = 'operand_selection_failure'
        elif not gold_calc and (not selection['complete']):
            primary_failure = 'evidence_selection_failure'
        elif gold_calc and formula_accuracy is False:
            primary_failure = 'formula_failure'
        elif gold_calc and arithmetic_accuracy is False:
            primary_failure = 'arithmetic_failure'
        elif not selected_grounding_resolvable:
            primary_failure = 'grounding_failure'
        else:
            primary_failure = 'unsupported_or_other'
        PER_QUESTION_ROWS.append({'qa_id': qa_id, 'category': gold_by_qa[qa_id].get('category', 'unknown'), 'question': gold_by_qa[qa_id].get('question'), 'gold_calculation': gold_calc, 'predicted_calculation': pred_calc, 'route_correct': route_correct, 'retrieval_k': trace.get('retrieval_k'), 'gold_evidence_ids': sorted(gold_ids), 'retrieved_evidence_ids': sorted(retrieved_ids), 'selected_evidence_ids': sorted(selected_ids), 'CandidateGenerationComplete': candidate_complete, 'CandidateEvidenceRecall': candidate_recall, 'RetrievalComplete': retrieval_complete, 'RetrievalEvidenceRecall': retrieval_recall, 'EvidenceExactSetMatch': selection['exact'], 'EvidenceCompleteSelection': selection['complete'], 'EvidencePrecision': selection['precision'], 'EvidenceRecall': selection['recall'], 'EvidenceF1': selection['f1'], 'OperationAccuracy': operation_accuracy, 'FormulaTemplateAccuracy': formula_accuracy, 'OperandEvidenceExactMatch': operand_exact, 'OperandRoleAccuracy': operand_role_accuracy, 'ArithmeticAccuracy': arithmetic_accuracy, 'CalculationPlanExactMatch': plan_exact, 'CalculationAccuracy': calculation_accuracy, 'SelectedCandidateResolvable': selected_candidate_resolvable, 'SelectedGroundingResolvable': selected_grounding_resolvable, 'GroundedPlanComplete': grounded_plan_complete, 'GroundedPlanExact': grounded_plan_exact, 'primary_failure_stage': primary_failure, 'failure_flags': failure_flags})
    return PER_QUESTION_ROWS

