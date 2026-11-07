"""Separate disclosure meaning from quantitative period selection in a staged worker.

This changes an intent proposal, never retrieval, answer values or source IDs.
The existing independent guard still runs after this normalization.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date
import json
import re
import unicodedata

VERSION = 'disclosure_period_role_v1'
GUIDANCE = '''
Phân biệt yêu cầu đọc chính sách/định nghĩa với yêu cầu lấy số liệu. Khi người dùng hỏi
nguyên tắc ghi nhận, phương pháp khấu hao, cơ sở lập báo cáo hoặc một khái niệm gồm
những gì trong thuyết minh, task=narrative. Kỳ ghi trong tên báo cáo xác định tài liệu;
không tự thêm ngày đầu/cuối kỳ để biến câu này thành tra cứu số. Có thể để periods=[]
nếu không có số liệu theo thời gian cần chọn. Giữ nguyên mọi kỳ/phạm vi người dùng đã nêu
trong query. Với tra cứu số, lợi nhuận, phép tính, thay đổi hoặc so sánh, vẫn phải làm rõ
ngày/khoảng thời gian nếu có nhiều nghĩa. Chỉ hỏi phần còn thiếu; lời làm rõ đã xác nhận
không bị mất vì model diễn đạt ngày khác. Không tạo số liệu trả lời hoặc ID nguồn.
'''


def _fold(text):
    value = unicodedata.normalize('NFD', text.casefold().replace('đ', 'd'))
    return ' '.join(''.join(c for c in value if not unicodedata.combining(c)).split())


_POLICY = re.compile(r'\b(?:chinh sach|nguyen tac|phuong phap|co so lap|dinh nghia|duoc hieu nhu the nao)\b')
_DEFINITION = re.compile(r'\b(?:gom nhung gi|bao gom nhung gi|la nhung gi|la gi)\b')
_QUANTITATIVE = re.compile(
    r'\b(?:bao nhieu|gia tri|so du|so tien|so luong|so lieu|ty le|ty trong|ty suat|'
    r'tang|giam|thay doi|so sanh|so voi|doi chieu|chenh|tru|cong hai|tinh|'
    r'cung ky|ky truoc|nam truoc|quy truoc|nam ngoai|phan tram|%|dan hai o)\b|%'
)
_REFERENCE = re.compile(r'\b(?:chi tieu|khoan|muc|chinh sach|phuong phap)(?: [a-z]+){0,3} (?:nay|do|tren)\b')
_NEGATED = re.compile(r'\b(?:khong|dung|bo qua) (?:hoi |noi ve |can )?(?:chinh sach|nguyen tac|phuong phap|dinh nghia)\b')


def _calendar_matches_report(text, context):
    years = set(re.findall(r'\b20\d{2}\b', text))
    if not years:
        return not re.search(r'\b(?:quy|q[1-4])\b|\d[./-]\d|\bnam (?:hai nghin|hai ngan)', text)
    period = context.get('report_period') or {}
    period = period.get('value', period)
    try:
        end = date.fromisoformat(period['end'])
        start = date.fromisoformat(period.get('start') or period['end'])
    except (KeyError, TypeError, ValueError):
        return False
    if not years <= {str(start.year), str(end.year)}:
        return False
    if re.search(r'(?<![\d./-])\d{1,2}[./-]\d{1,2}(?![\d./-])', text):
        return False  # A two-part date is not assigned a year from the report.
    for match in re.finditer(r'(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](20\d{2})(?!\d)', text):
        try:
            requested = date(int(match[3]), int(match[2]), int(match[1]))
        except ValueError:
            return False
        if not start <= requested <= end:
            return False
    for match in re.finditer(r'(?<!\d)(\d{1,2})\s+thang\s+(\d{1,2})\s+(?:nam\s+)?(20\d{2})\b', text):
        try:
            requested = date(int(match[3]), int(match[2]), int(match[1]))
        except ValueError:
            return False
        if not start <= requested <= end:
            return False
    for match in re.finditer(r'\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b', text):
        try:
            requested = date(int(match[1]), int(match[2]), int(match[3]))
        except ValueError:
            return False
        if not start <= requested <= end:
            return False
    quarter_names = {'i':1, 'ii':2, 'iii':3, 'iv':4, 'mot':1, 'nhat':1, 'hai':2, 'ba':3, 'tu':4, 'bon':4}
    quarters = list(re.finditer(r'\b(?:quy|q)\s*([1-4]|iv|iii|ii|i|mot|nhat|hai|ba|tu|bon)(?:/|\s+(?:nam\s+)?)(20\d{2})\b', text))
    if any(not any(match.start() <= item.start() < match.end() for match in quarters)
           for item in re.finditer(r'\bquy\b|\bq[1-4]\b', text)):
        return False
    for match in quarters:
        quarter = int(match[1]) if match[1].isdigit() else quarter_names[match[1]]
        if (quarter, int(match[2])) != ((end.month + 2) // 3, end.year):
            return False
    return True


def normalize_disclosure(proposal, question, context, history=()):
    if (
        not isinstance(proposal, dict) or proposal.get('action') not in {'SEARCH', 'CLARIFY'}
        or proposal.get('original_question') != question
        or context.get('source_only') is not True or not context.get('source_document_id')
    ):
        return proposal
    text = _fold(question)
    clear_disclosure = bool(_POLICY.search(text) or ('thuyet minh' in text and _DEFINITION.search(text)))
    if not clear_disclosure or _QUANTITATIVE.search(text) or _REFERENCE.search(text) or _NEGATED.search(text):
        return proposal
    intent = proposal.get('ai_interpretation', {}).get('intent') or proposal.get('intent') or {}
    if intent.get('task') not in {'lookup', 'narrative'}:
        return proposal
    missing = set(proposal.get('missing_fields') or [])
    if proposal['action'] == 'CLARIFY' and (not missing or missing - {'period'}):
        return proposal
    # Validate document, confirmation flag, roles and sizes before using history.
    from finagent_query_dialogue.state import project_history

    prepared = project_history(history, context['document_id'])
    clarifications = [item['value'] for item in prepared if item.get('kind') == 'user_clarification']
    if any(_QUANTITATIVE.search(_fold(value)) or _NEGATED.search(_fold(value)) for value in clarifications):
        return proposal
    query = '\n'.join([question, *clarifications])
    if len(query) > 4000 or not _calendar_matches_report(_fold(query), context):
        return proposal
    value = deepcopy(proposal)
    old_periods = deepcopy(intent.get('periods', []))
    normalized = {**deepcopy(intent), 'task': 'narrative', 'periods': []}
    value.setdefault('ai_interpretation', {})['intent'] = normalized
    if 'intent' in value:
        value['intent'] = deepcopy(normalized)
    value.update(action='SEARCH', resolved_question=query, missing_fields=[], prompt='', options=[],
                 clarification_target='none')
    value['grounding'] = [item for item in value.get('grounding', []) if item.get('field') != 'period']
    if isinstance(value.get('facts', {}).get('period'), dict):
        value['facts']['period'].update(status='UNKNOWN', value=None, origin='NOT_REQUIRED_FOR_DISCLOSURE')
    value['disclosure_period_role'] = {
        'version': VERSION, 'task_basis': 'LITERAL_USER_DISCLOSURE_REQUEST',
        'removed_model_periods': old_periods, 'original_text_preserved': True,
        'period_is_not_a_numeric_operand': True, 'financial_answer_generated': False,
        'source_document_id': context['source_document_id'],
    }
    return value


def augment_request(builder, question, context, history=()):
    body = deepcopy(builder(question, context, history))
    parts = body.setdefault('systemInstruction', {}).setdefault('parts', [])
    parts.append({'text': GUIDANCE})
    if len(json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf-8')) > 65536:
        raise ValueError('DISCLOSURE_REQUEST_BUDGET_EXCEEDED')
    return body
