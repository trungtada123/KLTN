"""V10 confirmed comparison merge, with source temporal kind before keywords."""
from copy import deepcopy
import re
from finagent_query_dialogue.state import needs_comparison, comparison_cancelled
from .semantics import exact_metric_proofs, temporal_resolution
def _complete_confirmed_comparison(payload,question,context,history,slots):
    """Complete only a literal metric and two explicitly confirmed date roles.

    This is a merge of user-selected constraints, not a financial answer or a
    guessed operand. It prevents a later AI proposal erasing confirmed slots.
    Rich calculation/formula requests remain the AI's interpretation task.
    """
    from finagent_query_cashflow_semantics.guard import fold, _clean_label, _family, _path, parse_periods, _scope
    if not all(k in slots for k in ('metric','primary_period','comparison_period')) or not needs_comparison(question,{}):
        return payload,None
    if comparison_cancelled(question,history):
        return payload,None
    if '%' in question or re.search(r'\b(?:ty le|phan tram|cong thuc|binh quan|ty suat|tinh tong|tong cua|tong .+ va|cong (?!ty\b)|lam tron|chia|nhan voi)\b',fold(question)):
        return payload,None
    requested_scope=_scope(question)
    source_scope=(context.get('scope') or {}).get('value')
    if requested_scope and source_scope and requested_scope!=source_scope:
        return payload,None
    selected=slots['metric']['value']
    labels=[m['label'] for m in context.get('metric_catalog',[]) if
            fold(_clean_label(m.get('label')))==fold(_clean_label(selected))]
    if not labels:
        return payload,None
    metric=_clean_label(labels[0])
    family=_family(metric)
    flow=family in {'profit','revenue'} and _path(family,metric) not in {'retained','deferred_or_deduction'}
    flow=flow or bool(re.search(r'\b(?:thu nhap|chi phi|gia von|luu chuyen)\b',fold(metric)))
    source_proofs = exact_metric_proofs([metric], [question, selected], context)
    temporal = temporal_resolution(source_proofs)
    if temporal['status'] == 'CONFLICT':
        return payload,None
    if temporal['status'] == 'VERIFIED':
        flow = temporal['kind'] == 'duration'
    primary=parse_periods(slots['primary_period']['value'],flow=flow)
    comparison=parse_periods(slots['comparison_period']['value'],flow=flow)
    if len(primary)!=1 or len(comparison)!=1 or primary[0]['kind']!=comparison[0]['kind']:
        return payload,None
    if flow and primary[0]['kind']!='duration':
        return payload,None
    result=deepcopy(payload)
    scope='riêng/công ty mẹ' if source_scope=='separate' else 'hợp nhất' if source_scope=='consolidated' else 'đang chọn'
    result.update(action='SEARCH',missing_fields=[],prompt='',options=[],
        query=f"So sánh {metric} theo báo cáo {scope}: kỳ/ngày chính {slots['primary_period']['value']}; kỳ/ngày đối chiếu {slots['comparison_period']['value']}. Cho biết tăng hay giảm và chênh lệch. Yêu cầu gốc: {question}")
    result['intent'].update(metrics=[metric],periods=primary+comparison,scope=source_scope or result['intent']['scope'],task='comparison')
    return result,{'fields':['metric','primary_period','comparison_period'],
        'origin':'SERVER_RENDERED_CONFIRMED_INTENT',
        'evidence':'EXACT_SOURCE_LABEL_AND_EXPLICIT_USER_SELECTIONS','original_request':question,
        'model_proposal_overrode_user':False,'financial_answer_generated':False}


