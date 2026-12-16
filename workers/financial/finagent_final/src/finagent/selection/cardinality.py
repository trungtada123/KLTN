"""Exact question-only cardinality rules from Phase9.3c."""
import re
import unicodedata
SOURCE_PROVENANCE = {'classification': 'EXACT_VERIFIED_FUNCTIONS_LEXICAL_CONTEXT_PACKAGING', 'artifact': 'phase9_9_reconstruction_audit/blocker_resolution/verified_component_bundle.json', 'artifact_sha256': 'c1d1dd19364802b4f60a2b7162abaf0c1a7712dd5e05555f660ee4451cb4cdd9', 'fragments': [{'name': 'fold_text', 'kind': 'FunctionDef', 'source_line': 473, 'sha256': '84c0d3cee40445c7573c7a7070ba455425a59aad1efc096819d58c05f1775e05'}, {'name': 'PAIR_PATTERNS', 'kind': 'Assign', 'source_line': 761, 'sha256': '06eb9a8d4e4ce2b098a28295d38494e6883c1ac3f7ba5218254b28c178b6fd50'}, {'name': 'RATIO_PATTERNS', 'kind': 'Assign', 'source_line': 781, 'sha256': '858388b074d411711c931970834ebce75c683d1c1af1e59c500a6100d933e9c7'}, {'name': 'MULTI_PATTERNS', 'kind': 'Assign', 'source_line': 805, 'sha256': 'a37c9c6e04614074814d37b562ba0cbe9d695c75394249e8ad4ce7273870a4b8'}, {'name': 'EXPLICIT_TWO_PATTERNS', 'kind': 'Assign', 'source_line': 817, 'sha256': 'd41283f9874fcb50bc3e505e7193deba07910c6e662eb288473532e055df907b'}, {'name': 'EXPLICIT_THREE_PATTERNS', 'kind': 'Assign', 'source_line': 825, 'sha256': '77d692e43f3d97e43e222938deb62c66c1bc488b0f4119591954f22946720aa3'}, {'name': 'regex_any', 'kind': 'FunctionDef', 'source_line': 833, 'sha256': 'f011579d95219258a0d389f9af7e11521df4c07cbaee3de14037286370c43b95'}, {'name': 'extract_period_features', 'kind': 'FunctionDef', 'source_line': 850, 'sha256': '155281d4eef5b19b2767d7b50755fa161247518b4e662dd929b390e8e9b68583'}, {'name': 'infer_question_cardinality', 'kind': 'FunctionDef', 'source_line': 910, 'sha256': '3db04b0e1026e7c6f61f390d36b32d00e754f0b2ff87ce98ed00137d7dc657f2'}], 'transformation': 'AST unparse; identical statements/functions nested in explicit lexical context; no dynamic notebook execution'}

def fold_text(text):
    """
    Vietnamese-friendly lowercase ASCII form
    for deterministic pattern matching.
    """
    text = str(text or '').lower()
    text = text.replace('đ', 'd')
    text = unicodedata.normalize('NFD', text)
    text = ''.join((char for char in text if unicodedata.category(char) != 'Mn'))
    text = re.sub('\\s+', ' ', text)
    return text.strip()
PAIR_PATTERNS = ['\\bso voi\\b', '\\bchenh lech\\b', '\\btang bao nhieu\\b', '\\bgiam bao nhieu\\b', '\\btang truong\\b', '\\bthay doi bao nhieu\\b', '\\bgap bao nhieu\\b', '\\bbao nhieu lan\\b']
RATIO_PATTERNS = ['\\bty le\\b', '\\bty suat\\b', '\\bbien loi nhuan\\b', '\\bmargin\\b', '\\bchiem bao nhieu\\b', '\\bchiem ty trong\\b', '\\btren doanh thu\\b', '\\btren tong\\b', '\\bhe so\\b', '\\bratio\\b']
MULTI_PATTERNS = ['\\blan luot\\b', '\\bdong thoi\\b', '\\bca\\b.+\\bva\\b', '\\bcho biet\\b.+\\bva\\b']
EXPLICIT_TWO_PATTERNS = ['\\bhai\\s+(chi tieu|khoan|gia tri|so lieu|muc|thong tin)\\b', '\\b2\\s+(chi tieu|khoan|gia tri|so lieu|muc|thong tin)\\b']
EXPLICIT_THREE_PATTERNS = ['\\bba\\s+(chi tieu|khoan|gia tri|so lieu|muc|thong tin)\\b', '\\b3\\s+(chi tieu|khoan|gia tri|so lieu|muc|thong tin)\\b']

def regex_any(patterns, text):
    return any((re.search(pattern, text) for pattern in patterns))

def extract_period_features(question_folded):
    years = sorted(set(re.findall('\\b20\\d{2}\\b', question_folded)))
    quarters = sorted(set(re.findall('\\bquy\\s*[1-4]\\b', question_folded)))
    month_periods = sorted(set(re.findall('\\b(?:luy ke\\s+)?(?:3|6|9|12)\\s+thang\\b', question_folded)))
    quarter_year_pairs = sorted(set(re.findall('\\bquy\\s*[1-4]\\s+(?:nam\\s+)?20\\d{2}\\b', question_folded)))
    return {'years': years, 'quarters': quarters, 'month_periods': month_periods, 'quarter_year_pairs': quarter_year_pairs}

def infer_question_cardinality(question):
    q = fold_text(question)
    period = extract_period_features(q)
    reasons = []
    target = 1
    mode = 'single'
    if regex_any(EXPLICIT_THREE_PATTERNS, q):
        target = max(target, 3)
        mode = 'multi_metric'
        reasons.append('explicit_three_items')
    elif regex_any(EXPLICIT_TWO_PATTERNS, q):
        target = max(target, 2)
        mode = 'multi_metric'
        reasons.append('explicit_two_items')
    if len(period['years']) >= 2:
        target = max(target, 2)
        mode = 'same_row_period'
        reasons.append('multiple_years')
    if len(period['quarter_year_pairs']) >= 2:
        target = max(target, 2)
        mode = 'same_row_period'
        reasons.append('multiple_quarter_year_periods')
    if regex_any(RATIO_PATTERNS, q):
        target = max(target, 2)
        mode = 'different_row_pair'
        reasons.append('ratio_or_margin')
    if regex_any(PAIR_PATTERNS, q):
        target = max(target, 2)
        if len(period['years']) >= 2 or len(period['quarter_year_pairs']) >= 2:
            mode = 'same_row_period'
        elif mode == 'single':
            mode = 'pair_unknown'
        reasons.append('comparison_or_growth')
    if regex_any(MULTI_PATTERNS, q):
        target = max(target, 2)
        if mode == 'single':
            mode = 'different_row_pair'
        reasons.append('multi_evidence_language')
    if ' va ' in f' {q} ' and ('bao nhieu' in q or 'cho biet' in q or 'lan luot' in q or ('gia tri cua' in q)):
        if len(period['years']) < 2:
            target = max(target, 2)
            if mode == 'single':
                mode = 'different_row_pair'
            reasons.append('question_contains_and')
    target = min(target, 3)
    if not reasons:
        reasons.append('default_single')
    return {'question': question, 'question_folded': q, 'target_cardinality': int(target), 'intent_mode': mode, 'reasons': reasons, 'period_features': period}
