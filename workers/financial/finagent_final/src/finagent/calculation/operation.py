"""Exact question-only Phase9.4 operation detection."""
import re
import unicodedata
SOURCE_PROVENANCE = {'classification': 'EXACT_VERIFIED_FUNCTIONS_LEXICAL_CONTEXT_PACKAGING', 'artifact': 'phase9_9_reconstruction_audit/blocker_resolution/verified_component_bundle.json', 'artifact_sha256': 'c1d1dd19364802b4f60a2b7162abaf0c1a7712dd5e05555f660ee4451cb4cdd9', 'fragments': [{'name': 'fold_text', 'kind': 'FunctionDef', 'source_line': 512, 'sha256': '040d76409b44d524384a44d80dfacce812bdcc1ca675ea8d523806ca30ed019a'}, {'name': 'detect_operation', 'kind': 'FunctionDef', 'source_line': 1744, 'sha256': '19c7a9c943999e967010375a48597ab6125977db7c648f904bebe7acaea6dac4'}], 'transformation': 'AST unparse; identical statements/functions nested in explicit lexical context; no dynamic notebook execution'}

def fold_text(text):
    text = str(text or '').lower()
    text = text.replace('đ', 'd')
    text = unicodedata.normalize('NFD', text)
    text = ''.join((char for char in text if unicodedata.category(char) != 'Mn'))
    text = re.sub('\\s+', ' ', text)
    return text.strip()

def detect_operation(question):
    q = fold_text(question)
    percent_query = '%' in question or 'phan tram' in q
    if 'so voi' in q and percent_query and ('tang' in q or 'giam' in q or 'thay doi' in q or ('chenh' in q)):
        return ('growth_rate', 'percentage_change_vs')
    if 'tang truong' in q:
        return ('growth_rate', 'growth_keyword')
    if 'bien loi nhuan' in q or 'margin' in q or ('loi nhuan' in q and 'tren doanh thu' in q):
        return ('margin', 'margin_keyword')
    if 'ty trong' in q or 'chiem bao nhieu phan tram' in q or ('chiem' in q and percent_query):
        return ('share_percentage', 'share_keyword')
    if 'ty le' in q and percent_query:
        return ('ratio_percentage', 'ratio_percentage_keyword')
    if 'gap bao nhieu lan' in q or 'bao nhieu lan' in q or 'he so' in q or ('ty so' in q) or ('ratio' in q):
        return ('ratio', 'ratio_keyword')
    if 'chenh lech' in q or ('so voi' in q and 'bao nhieu' in q and (not percent_query)) or (('tang bao nhieu' in q or 'giam bao nhieu' in q) and (not percent_query)):
        return ('difference', 'difference_keyword')
    if 'trung binh' in q or 'binh quan' in q:
        return ('average', 'average_keyword')
    if 'tong cong' in q or 'cong lai' in q or (q.startswith('tong ') and 'bao nhieu' in q):
        return ('sum', 'sum_keyword')
    return (None, 'no_calculation_pattern')
