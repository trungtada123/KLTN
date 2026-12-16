"""Independently render a proved scalar; never repair a model's source ID."""
from copy import deepcopy
from datetime import date
import re

from finagent_primary_scope import refine_answer, _plain
from finagent_query_dialogue.state import needs_comparison

VERSION = 'canonical_primary_after_model_contract_v1'


def reconstruct(prepared, parsed, original_question, *, confirmed=(), parse=None):
    """The invalid model claim stays in audit and contributes no operand.

    Only one monetary lookup independently proved by the existing source-role,
    metric/date/unit selector is eligible. Comparisons, calculations, narrative,
    ambiguous rows, missing source and other contract defects stay unchanged.
    """
    if parse is None:
        from source_id_contract_v1 import parse_id_answer as parse
    keep = {'action': 'PRESERVE', 'reason': 'OUTSIDE_INDEPENDENT_CANONICAL_PRIMARY', 'version': VERSION}
    if parsed.get('status') != 'CITATION_INVALID_DRAFT':
        return parsed, keep
    errors = parsed.get('citation_validation', {}).get('errors', [])
    if not errors or any(error.get('code') != 'SOURCE_ID_NOT_IN_INPUT' for error in errors):
        return parsed, keep
    user = ' '.join((original_question, *(x for x in confirmed if isinstance(x, str))))
    folded = re.sub(r'(?<=[a-z])(?=\d)', ' ', _plain(user))
    dates = set()
    for day, month, year in re.findall(r'(?<!\d)(\d{1,2})[/.-](\d{1,2})[/.-](20\d{2})(?!\d)', user):
        try:
            dates.add(date(int(year), int(month), int(day)))
        except ValueError:
            return parsed, keep | {'reason': 'INVALID_EXPLICIT_CALENDAR'}
    if ('%' in user or len(dates) > 1 or needs_comparison(folded, {}) or
            re.search(r'\b(?:ty le|ty trong|ty suat|phan tram|chenh|tang|giam|binh quan|trung binh|cong thuc|chia|nhan|phep tinh|tinh tong|tong hai|gia tri rong|truoc du phong|sau du phong|sau khi tru|gross|net|cong (?!ty\b)|tru (?!du phong\b))\b', folded)):
        return parsed, keep | {'reason': 'NON_SCALAR_TASK_NOT_RECONSTRUCTED'}
    abstain = parse({'status': 'ABSTAIN', 'claims': []}, prepared)
    result, source_decision = refine_answer(prepared, abstain, original_question,
        confirmed=confirmed, parse=parse)
    if (source_decision.get('action') != 'REPLACE_PRIMARY' or result.get('status') != 'ANSWER_DRAFT'
            or result.get('citation_validation', {}).get('valid') is not True):
        return parsed, keep | {'source_decision': source_decision}
    audit = {'action': 'CANONICAL_PRIMARY_RENDER', 'version': VERSION,
             'source_decision': source_decision, 'model_operands_used': False,
             'model_source_id_repaired': False, 'model_contract_failure_retained': True}
    return {**result, 'canonical_primary_render': audit,
            'original_model_contract': {'status': parsed['status'], 'errors': deepcopy(errors),
                                        'raw_model_output': deepcopy(parsed.get('raw_model_output'))}}, audit


__all__ = ['reconstruct', 'VERSION']
