"""Exact cell20 evaluation-only numeric atoms/text diagnostics; not production guard."""
import re
import unicodedata
from decimal import Decimal, InvalidOperation

NUMBER_PATTERN = re.compile('(?<![\\w])[-+]?\\d+(?:[\\.,]\\d+)*(?![\\w])')
ABSTENTION_PATTERNS = ['chưa đủ thông tin', 'không đủ thông tin', 'chưa đủ bằng chứng', 'không đủ bằng chứng', 'không thể xác định', 'không thể trả lời']

def normalize_text(text):
    text = str(text or '')
    text = unicodedata.normalize('NFKC', text)
    text = text.replace('\xa0', ' ').replace('“', '"').replace('”', '"')
    return re.sub('\\s+', ' ', text).strip()

def normalize_compare_text(text):
    text = normalize_text(text).lower()
    text = re.sub('[^\\w%]+', ' ', text, flags=re.UNICODE)
    return re.sub('\\s+', ' ', text).strip()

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
        if len(parts) > 2 and all((len(x) == 3 for x in parts[1:])):
            token = ''.join(parts)
        elif len(parts) == 2 and len(parts[1]) == 3 and (len(parts[0]) >= 3):
            token = ''.join(parts)
    elif ',' in token:
        parts = token.split(',')
        if len(parts) > 2 and all((len(x) == 3 for x in parts[1:])):
            token = ''.join(parts)
        elif len(parts) == 2:
            if len(parts[1]) == 3 and len(parts[0]) >= 3:
                token = ''.join(parts)
            else:
                token = parts[0] + '.' + parts[1]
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
        value = parse_number_token(token)
        if value is not None:
            values.add(value)
    return values

def numeric_gold_match(answer_text, gold_answer):
    gold_values = numeric_atoms(gold_answer)
    answer_values = numeric_atoms(answer_text)
    if not gold_values:
        return None
    return bool(gold_values.issubset(answer_values))

def token_list(text):
    return [x for x in normalize_compare_text(text).split() if x]

def token_f1(prediction, reference):
    pred = token_list(prediction)
    ref = token_list(reference)
    if not pred or not ref:
        return 0.0
    pred_count = {}
    for token in pred:
        pred_count[token] = pred_count.get(token, 0) + 1
    ref_count = {}
    for token in ref:
        ref_count[token] = ref_count.get(token, 0) + 1
    overlap = sum((min(count, ref_count.get(token, 0)) for token, count in pred_count.items()))
    precision = overlap / len(pred)
    recall = overlap / len(ref)
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)

def is_abstention(text):
    normalized = normalize_compare_text(text)
    return any((normalize_compare_text(p) in normalized for p in ABSTENTION_PATTERNS))

