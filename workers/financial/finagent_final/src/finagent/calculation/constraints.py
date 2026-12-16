"""Exact E1_CONSTRAINT_AWARE_K20 and Decimal formula execution."""
import json
import math
import re
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from difflib import SequenceMatcher
import numpy as np
SOURCE_PROVENANCE = {'classification': 'EXACT_VERIFIED_FUNCTIONS_LEXICAL_CONTEXT_PACKAGING', 'artifact': 'phase9_9_reconstruction_audit/blocker_resolution/verified_component_bundle.json', 'artifact_sha256': 'c1d1dd19364802b4f60a2b7162abaf0c1a7712dd5e05555f660ee4451cb4cdd9', 'fragments': [{'name': 'EXPERIMENT_K', 'kind': 'Assign', 'source_line': 237, 'sha256': '865751b49d41bf8d28578cbfd78b156ff44f7b400aad76ac2c453c43b4ff656c'}, {'name': 'json_safe', 'kind': 'FunctionDef', 'source_line': 430, 'sha256': '37ea4cee000a61367f0f8b919aaa47da1fc9ab71f5ea7717cfd1923eef5b5526'}, {'name': 'fold_text', 'kind': 'FunctionDef', 'source_line': 493, 'sha256': 'b95be150478b24508d45d1d771a59cfb5e64c7ae21476218ede00f73b2592022'}, {'name': 'parse_decimal', 'kind': 'FunctionDef', 'source_line': 529, 'sha256': '22521a43e5a3b0688341c0b587bc29086e294279659a2f3925abf13ab384e452'}, {'name': 'to_text_list', 'kind': 'FunctionDef', 'source_line': 881, 'sha256': 'a80ff2bc97bbf46746c5265154570ae4ece99d54b582814e7aa4b5953e9bca35'}, {'name': 'get_topk_candidates', 'kind': 'FunctionDef', 'source_line': 903, 'sha256': 'af84c3ba720455ea68c04abc577bfbe4db328909ec41b9ee89bef92be1ba55a3'}, {'name': 'candidate_descriptor', 'kind': 'FunctionDef', 'source_line': 1042, 'sha256': 'c5d6a7c2e34b382ed5c39c7a15de67df54b2d54b8205a00da2f4662ad0ae6e90'}, {'name': 'GENERIC_TOKENS', 'kind': 'Assign', 'source_line': 1108, 'sha256': 'bfebb63323eb0737987ea0fe861f651853d89020e615b054f57977d1f2b2fade'}, {'name': 'metric_tokens', 'kind': 'FunctionDef', 'source_line': 1154, 'sha256': '7d85d022cecdb47a9c55839590f85eb04abbbd53e98d081437c7a3d7ff23aef1'}, {'name': 'token_f1', 'kind': 'FunctionDef', 'source_line': 1196, 'sha256': 'decba24c96bc766c797c85208d7d978ff812568b36af2ac0441ba95db9bdf783'}, {'name': 'metric_similarity', 'kind': 'FunctionDef', 'source_line': 1273, 'sha256': '1a03c22c1fee1a0e77ab3b1a645ff605cf883637fe667775da05c19eaf21b8b5'}, {'name': 'period_info', 'kind': 'FunctionDef', 'source_line': 1368, 'sha256': 'ad71c44c08ae61c3a97ca49a993c84328d73662b30d66d17ea75c00a0ab79340'}, {'name': 'candidate_period_info', 'kind': 'FunctionDef', 'source_line': 1477, 'sha256': '1e96a21bd3a6392e46e0c76129d71302b701a067334eedc55a9d1b7749137f34'}, {'name': 'period_focus_compatible', 'kind': 'FunctionDef', 'source_line': 1488, 'sha256': 'd17fb1409e781f85b72e410228a7ec769166c1e65fead4c00dbc2fbf1392c9f0'}, {'name': 'period_focus_score', 'kind': 'FunctionDef', 'source_line': 1614, 'sha256': '997a6bf275e4edc1f00f361bc7dd9dfb5668d9869e1c8a0244727247ea84070c'}, {'name': 'normalize_metric_label', 'kind': 'FunctionDef', 'source_line': 1757, 'sha256': 'fe7432d89f17e0cfbfa3307ad3fda47f3a45c9046fc509fd542534c05c7cd1b9'}, {'name': 'same_logical_metric', 'kind': 'FunctionDef', 'source_line': 1766, 'sha256': '2e63b33895c53d772f88d7d312dae56b42c5f8868b6cdedfd6f00619886af6f8'}, {'name': 'same_table', 'kind': 'FunctionDef', 'source_line': 1828, 'sha256': '9a4cad59bc88d44fc9122562da7d293bc1d3e643d893901aa6a049d5787ce1b3'}, {'name': 'same_row', 'kind': 'FunctionDef', 'source_line': 1849, 'sha256': '2bb8936148e2c146977c43d9a8d36522e3981db1d95ec8b899b8696bc7d83c04'}, {'name': 'same_period', 'kind': 'FunctionDef', 'source_line': 1875, 'sha256': '77481b685355c43784940905371878c6f48aa7d20696c44e0dace5eaa3ce5085'}, {'name': 'split_first', 'kind': 'FunctionDef', 'source_line': 2012, 'sha256': '07ae1c5eea6c00a82edf24f9e9043d975ef3c33a8d039eb69b76cb1a0c56cf9f'}, {'name': 'clean_focus', 'kind': 'FunctionDef', 'source_line': 2044, 'sha256': '83166c33f31cfc0e9fdbb927ef03831d288b215125648c6d935574c03dcb87f4'}, {'name': 'comparison_segments', 'kind': 'FunctionDef', 'source_line': 2091, 'sha256': '53aee541e21d0f785bf781e9cd79122f72f02c4f1957bad4a0a5633bf4c03829'}, {'name': 'difference_segments', 'kind': 'FunctionDef', 'source_line': 2103, 'sha256': '98e619c34d5106d80ba669c1fe1093b22a15944b1c597052c2ff6b94dc0e9b2d'}, {'name': 'share_segments', 'kind': 'FunctionDef', 'source_line': 2167, 'sha256': 'a4a82a5d347c261589dbea298eca0d63a0c4afc35cc2f130c5069c100d5cce7e'}, {'name': 'sum_segments', 'kind': 'FunctionDef', 'source_line': 2221, 'sha256': '026c3a0d053cfdc996d6859891b9a5464639c981fd1d9f89828b8e6298f9fbfb'}, {'name': 'build_operand_spec', 'kind': 'FunctionDef', 'source_line': 2284, 'sha256': 'c15aedcdc1e39d3f9545d552b4d2a52dd483dac39ed054cb04d735a324b812e3'}, {'name': 'role_category_ok', 'kind': 'FunctionDef', 'source_line': 2559, 'sha256': '434b8c3800031bbf8d9315352675c50cfee555a532e472c5a2f786984e3179ee'}, {'name': 'role_candidate_compatible', 'kind': 'FunctionDef', 'source_line': 2639, 'sha256': '40734ca74f418ae6aafe04ddabdae8740011ac769eb5b7a24c2fc7333e2d9210'}, {'name': 'assignment_pair_compatible', 'kind': 'FunctionDef', 'source_line': 2735, 'sha256': '4e88b60c18205f99986e6ae127a5dd251cc6260cb375569bf58ad7fefca6520b'}, {'name': 'role_category_score', 'kind': 'FunctionDef', 'source_line': 2869, 'sha256': '3b583878d469b565197efe832baf6a554ebd8f42b43ad4e25b04eade8bbd16a1'}, {'name': 'operand_role_score', 'kind': 'FunctionDef', 'source_line': 2936, 'sha256': '3947033b1e86752f4289a7cddee4b18793397709c2447c6aa80badd7097080ae'}, {'name': 'pair_bonus', 'kind': 'FunctionDef', 'source_line': 3029, 'sha256': 'e710292e5097c7465ecd0180f3514d2f387128cb499f7149e490b67b59931298'}, {'name': 'find_constraint_assignment', 'kind': 'FunctionDef', 'source_line': 3104, 'sha256': 'f17dbcbb57ac3be38a9f7c342de6db8efe43f94fb597382da93910b2d6343025'}, {'name': 'FORMULA_REGISTRY', 'kind': 'Assign', 'source_line': 3664, 'sha256': 'e89c79f9e01065e7bcad0f07e91dd358fa7118053eaedacb9f29cd5e077f5e43'}, {'name': 'execute_formula', 'kind': 'FunctionDef', 'source_line': 3695, 'sha256': '403d6bf71bd0e9074959ee96e1ef258bdf73d1dcb9e49727aa9a777bcfb6a371'}, {'name': 'rounded_result', 'kind': 'FunctionDef', 'source_line': 3946, 'sha256': '4511350fe4e6f73c4670ae17ddf563f6eb31c185f7e2fd340d6fe725cbc2952f'}, {'name': 'build_constraint_plan', 'kind': 'FunctionDef', 'source_line': 3977, 'sha256': 'e0a0ee67e348dce78b17c6822ef7ff4191fb1ca89ddddd3c37f0684e353caaef'}], 'transformation': 'AST unparse; identical statements/functions nested in explicit lexical context; no dynamic notebook execution'}

def constraint_context(RANKING_BY_QA, CANDIDATE_META_BY_QA, CARDINALITY_BY_QA, AUTO94_BY_QA):
    EXPERIMENT_K = 20

    def json_safe(value):
        if isinstance(value, dict):
            return {key: json_safe(item) for key, item in value.items()}
        if isinstance(value, list):
            return [json_safe(item) for item in value]
        if isinstance(value, tuple):
            return [json_safe(item) for item in value]
        if isinstance(value, set):
            return sorted((json_safe(item) for item in value))
        if isinstance(value, Decimal):
            return format(value, 'f')
        if isinstance(value, np.integer):
            return int(value)
        if isinstance(value, np.floating):
            value = float(value)
        if isinstance(value, float):
            if math.isnan(value) or math.isinf(value):
                return None
        return value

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
            elif len(parts) == 2 and len(parts[1]) == 3:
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
            result = Decimal(text)
            if negative:
                result = -result
            return result
        except InvalidOperation:
            return None

    def to_text_list(value):
        if value is None:
            return []
        if isinstance(value, list):
            return [str(item) for item in value if item is not None]
        return [str(value)]

    def get_topk_candidates(qa_id, k=EXPERIMENT_K):
        ranking = (RANKING_BY_QA[qa_id].get('ranked_candidates') or [])[:k]
        output = []
        for fallback_rank, ranked in enumerate(ranking, start=1):
            candidate_id = ranked['candidate_id']
            meta = CANDIDATE_META_BY_QA.get(qa_id, {}).get(candidate_id)
            if meta is None:
                continue
            numeric_value = parse_decimal(meta.get('value'))
            if numeric_value is None:
                continue
            output.append({'candidate_id': candidate_id, 'rank': int(ranked.get('rank') or fallback_rank), 'rrf_score': float(ranked.get('score') or 0.0), 'table_id': meta.get('table_id'), 'row': meta.get('row'), 'col': meta.get('col'), 'row_label': str(meta.get('row_label') or ''), 'column_path': to_text_list(meta.get('column_path')), 'period_aliases': to_text_list(meta.get('period_aliases')), 'selector_text': str(meta.get('selector_text') or ''), 'value': meta.get('value'), 'numeric_value': numeric_value})
        return output

    def candidate_descriptor(candidate):
        pieces = []
        if candidate.get('row_label'):
            pieces.append(candidate['row_label'])
        if candidate.get('column_path'):
            pieces.append(' > '.join(candidate['column_path']))
        if candidate.get('period_aliases'):
            pieces.append(' | '.join(candidate['period_aliases']))
        if candidate.get('selector_text') and (not pieces):
            pieces.append(candidate['selector_text'])
        return ' | '.join(pieces)
    GENERIC_TOKENS = {'la', 'bao', 'nhieu', 'cua', 'va', 'voi', 'so', 'tai', 'trong', 'theo', 'cho', 'biet', 'gia', 'tri', 'phan', 'tram', 'ky', 'nam', 'quy', 'tang', 'giam', 'chenh', 'lech', 'ty', 'le', 'suat', 'bien', 'bao', 'gom', 'hien', 'tai', 'truoc', 'nay', 'duoc', 'tinh'}

    def metric_tokens(text):
        text = fold_text(text)
        text = re.sub('\\b\\d{1,2}/\\d{1,2}/20\\d{2}\\b', ' ', text)
        text = re.sub('\\b20\\d{2}\\b', ' ', text)
        tokens = re.findall('[a-z0-9]+', text)
        return [token for token in tokens if token not in GENERIC_TOKENS and (not token.isdigit()) and (len(token) > 1)]

    def token_f1(first, second):
        a = set(metric_tokens(first))
        b = set(metric_tokens(second))
        if not a or not b:
            return 0.0
        overlap = len(a & b)
        precision = overlap / len(b)
        recall = overlap / len(a)
        if precision + recall == 0:
            return 0.0
        return 2 * precision * recall / (precision + recall)

    def metric_similarity(focus, candidate):
        row_label = candidate.get('row_label') or ''
        focus_fold = fold_text(focus)
        row_fold = fold_text(row_label)
        token_score = token_f1(focus, row_label)
        sequence_score = SequenceMatcher(None, focus_fold, row_fold).ratio()
        substring_bonus = 0.0
        focus_tokens = metric_tokens(focus)
        if focus_tokens:
            compact_focus = ' '.join(focus_tokens)
            compact_row = ' '.join(metric_tokens(row_label))
            if compact_focus and (compact_focus in compact_row or compact_row in compact_focus):
                substring_bonus = 0.2
        return min(1.0, 0.75 * token_score + 0.25 * sequence_score + substring_bonus)

    def period_info(text):
        text = fold_text(text)
        dates = set(re.findall('\\b\\d{1,2}/\\d{1,2}/20\\d{2}\\b', text))
        years = set(re.findall('\\b20\\d{2}\\b', text))
        quarters = set(re.findall('\\bquy\\s*([1-4])\\b', text))
        relative = set()
        if 'nam nay' in text:
            relative.add('nam_nay')
        if 'nam truoc' in text:
            relative.add('nam_truoc')
        if 'ky nay' in text:
            relative.add('ky_nay')
        if 'ky truoc' in text:
            relative.add('ky_truoc')
        cumulative = bool('luy ke' in text or re.search('\\b[1-9]\\s*thang\\b', text))
        has_signal = bool(dates or years or quarters or relative or cumulative)
        return {'dates': dates, 'years': years, 'quarters': quarters, 'relative': relative, 'cumulative': cumulative, 'has_signal': has_signal}

    def candidate_period_info(candidate):
        return period_info(candidate_descriptor(candidate))

    def period_focus_compatible(focus, candidate):
        query = period_info(focus)
        cand = candidate_period_info(candidate)
        if not query['has_signal']:
            return True
        if not cand['has_signal']:
            return True
        if query['dates']:
            if cand['dates']:
                if not query['dates'] & cand['dates']:
                    return False
        if query['years']:
            if cand['years']:
                if not query['years'] & cand['years']:
                    return False
        if query['quarters']:
            if cand['quarters']:
                if not query['quarters'] & cand['quarters']:
                    return False
        if query['cumulative'] and (not cand['cumulative']):
            return False
        if query['quarters'] and (not query['cumulative']) and cand['cumulative']:
            return False
        return True

    def period_focus_score(focus, candidate):
        query = period_info(focus)
        cand = candidate_period_info(candidate)
        if not query['has_signal']:
            return 0.0
        if not cand['has_signal']:
            return 0.0
        score = 0.0
        if query['dates'] and cand['dates']:
            if query['dates'] & cand['dates']:
                score += 1.0
        if query['years'] and cand['years']:
            if query['years'] & cand['years']:
                score += 0.7
        if query['quarters'] and cand['quarters']:
            if query['quarters'] & cand['quarters']:
                score += 0.6
        if query['relative'] and cand['relative']:
            if query['relative'] & cand['relative']:
                score += 0.4
        if query['cumulative'] == cand['cumulative']:
            score += 0.2
        return score

    def normalize_metric_label(text):
        return ' '.join(metric_tokens(text))

    def same_logical_metric(first, second):
        if first.get('table_id') is not None and first.get('table_id') == second.get('table_id') and (first.get('row') is not None) and (first.get('row') == second.get('row')):
            return True
        label_a = normalize_metric_label(first.get('row_label') or '')
        label_b = normalize_metric_label(second.get('row_label') or '')
        return bool(label_a and label_b and (label_a == label_b))

    def same_table(first, second):
        return bool(first.get('table_id') is not None and first.get('table_id') == second.get('table_id'))

    def same_row(first, second):
        return bool(same_table(first, second) and first.get('row') is not None and (first.get('row') == second.get('row')))

    def same_period(first, second):
        a = candidate_period_info(first)
        b = candidate_period_info(second)
        if not a['has_signal'] or not b['has_signal']:
            return True
        if a['dates'] and b['dates']:
            return bool(a['dates'] & b['dates'])
        if a['quarters'] and b['quarters']:
            if not a['quarters'] & b['quarters']:
                return False
        if a['years'] and b['years']:
            if not a['years'] & b['years']:
                return False
        if a['relative'] and b['relative']:
            if not a['relative'] & b['relative']:
                return False
        if a['cumulative'] != b['cumulative']:
            return False
        return True

    def split_first(text, separators):
        folded = fold_text(text)
        for separator in separators:
            if separator in folded:
                left, right = folded.split(separator, 1)
                return (left.strip(), right.strip())
        return (folded, folded)

    def clean_focus(text):
        text = fold_text(text)
        text = re.sub('^(cho biet|hay cho biet)\\s+', '', text)
        text = re.sub('^(chenh lech)\\s+', '', text)
        text = re.sub('^(ty le|ty suat|ty trong)\\s+', '', text)
        text = re.sub('^bien\\s+', '', text)
        text = re.sub('\\b(la bao nhieu|bao nhieu|la gi)\\b.*$', '', text)
        return text.strip(' ,.;:?')

    def comparison_segments(question):
        return split_first(question, [' so voi ', ' tren ', ' va '])

    def difference_segments(question):
        q = fold_text(question)
        if ' tru ' in q:
            left, right = q.split(' tru ', 1)
            return (clean_focus(left), clean_focus(right), 'different_metric_same_period')
        left, right = comparison_segments(question)
        if ' so voi ' in q or 'tang' in q or 'giam' in q:
            return (clean_focus(left), clean_focus(right), 'same_metric_different_period')
        return (clean_focus(left), clean_focus(right), 'generic_pair')

    def share_segments(question):
        q = fold_text(question)
        if ' chiem ' in q:
            left, right = q.split(' chiem ', 1)
            for separator in [' cua ', ' tren ', ' trong ']:
                if separator in right:
                    _, total = right.split(separator, 1)
                    return (clean_focus(left), clean_focus(total))
        left, right = comparison_segments(question)
        return (clean_focus(left), clean_focus(right))

    def sum_segments(question, target_n):
        q = fold_text(question)
        q = re.sub('^(cho biet\\s+)?(tong|tong cong|cong lai|tong cua)\\s+', '', q)
        parts = re.split('\\s+va\\s+|,|;', q)
        parts = [clean_focus(part) for part in parts]
        parts = [part for part in parts if part]
        if len(parts) >= target_n:
            return parts[:target_n]
        while len(parts) < target_n:
            parts.append(clean_focus(q))
        return parts[:target_n]

    def build_operand_spec(question, operation, target_cardinality):
        q = fold_text(question)
        if operation == 'growth_rate':
            left, right = split_first(question, [' so voi '])
            return {'relation': 'same_metric_different_period', 'roles': [{'role': 'current', 'focus': clean_focus(left)}, {'role': 'previous', 'focus': clean_focus(right)}]}
        if operation == 'difference':
            first, second, relation = difference_segments(question)
            return {'relation': relation, 'roles': [{'role': 'current', 'focus': first}, {'role': 'previous', 'focus': second}]}
        if operation == 'margin':
            left, right = split_first(question, [' tren '])
            return {'relation': 'different_metric_same_period', 'roles': [{'role': 'profit', 'focus': clean_focus(left)}, {'role': 'revenue', 'focus': clean_focus(right)}]}
        if operation == 'share_percentage':
            part, total = share_segments(question)
            return {'relation': 'different_metric_same_period', 'roles': [{'role': 'part', 'focus': part}, {'role': 'total', 'focus': total}]}
        if operation in {'ratio', 'ratio_percentage'}:
            first, second = split_first(question, [' tren ', ' so voi ', ' va '])
            return {'relation': 'different_metric_same_period', 'roles': [{'role': 'numerator', 'focus': clean_focus(first)}, {'role': 'denominator', 'focus': clean_focus(second)}]}
        if operation in {'sum', 'average'}:
            n = int(target_cardinality or 2)
            n = max(2, n)
            n = min(3, n)
            pieces = sum_segments(question, n)
            return {'relation': 'different_metric_same_period', 'roles': [{'role': f'item_{index + 1}', 'focus': piece} for index, piece in enumerate(pieces)]}
        return {'relation': 'unsupported', 'roles': []}

    def role_category_ok(role, candidate, focus, level):
        if level >= 3:
            return True
        label = fold_text(candidate.get('row_label') or '')
        if role == 'profit':
            return bool('loi nhuan' in label or re.search('\\blai\\b', label))
        if role == 'revenue':
            return 'doanh thu' in label
        if role == 'total':
            focus_fold = fold_text(focus)
            if 'tong' in focus_fold:
                if level <= 1:
                    return 'tong' in label
        return True

    def role_candidate_compatible(role_spec, candidate, level):
        role = role_spec['role']
        focus = role_spec['focus']
        if not role_category_ok(role, candidate, focus, level):
            return False
        similarity = metric_similarity(focus, candidate)
        if level == 0:
            focus_tokens = metric_tokens(focus)
            if focus_tokens and similarity < 0.12:
                return False
        elif level == 1:
            focus_tokens = metric_tokens(focus)
            if focus_tokens and similarity < 0.06:
                return False
        if level <= 1:
            if not period_focus_compatible(focus, candidate):
                return False
        return True

    def assignment_pair_compatible(relation, candidates, level):
        if len(candidates) < 2:
            return True
        ids = [candidate['candidate_id'] for candidate in candidates]
        if len(ids) != len(set(ids)):
            return False
        first = candidates[0]
        second = candidates[1]
        if relation == 'same_metric_different_period':
            if level <= 1:
                if not same_logical_metric(first, second):
                    return False
            elif level == 2:
                if not same_logical_metric(first, second) and (not same_table(first, second)):
                    return False
            return True
        if relation == 'different_metric_same_period':
            if level <= 2:
                if same_row(first, second):
                    return False
            if level == 0:
                if not same_table(first, second):
                    return False
                if not same_period(first, second):
                    return False
            elif level == 1:
                if not same_period(first, second):
                    return False
            return True
        return True

    def role_category_score(role, candidate):
        label = fold_text(candidate.get('row_label') or '')
        score = 0.0
        if role == 'profit':
            if 'loi nhuan sau thue' in label:
                score += 1.5
            elif 'loi nhuan' in label:
                score += 1.0
        elif role == 'revenue':
            if 'doanh thu thuan' in label:
                score += 1.5
            elif 'doanh thu' in label:
                score += 1.0
        elif role == 'total':
            if 'tong cong' in label:
                score += 1.0
            elif 'tong' in label:
                score += 0.6
        elif role == 'part':
            if label.startswith('tong '):
                score -= 0.5
        return score

    def operand_role_score(role_spec, candidate):
        role = role_spec['role']
        focus = role_spec['focus']
        metric_score = metric_similarity(focus, candidate)
        period_score = period_focus_score(focus, candidate)
        category_score = role_category_score(role, candidate)
        rank_prior = 1.0 / max(1, candidate['rank'])
        total = 10.0 * metric_score + 3.0 * period_score + category_score + 0.5 * rank_prior
        return {'total': float(total), 'metric_score': float(metric_score), 'period_score': float(period_score), 'category_score': float(category_score), 'rank_prior': float(rank_prior)}

    def pair_bonus(relation, candidates):
        if len(candidates) < 2:
            return 0.0
        first = candidates[0]
        second = candidates[1]
        bonus = 0.0
        if relation == 'same_metric_different_period':
            if same_logical_metric(first, second):
                bonus += 2.0
            if same_table(first, second):
                bonus += 0.5
        elif relation == 'different_metric_same_period':
            if same_table(first, second):
                bonus += 0.6
            if same_period(first, second):
                bonus += 1.2
            if not same_row(first, second):
                bonus += 0.4
        return bonus

    def find_constraint_assignment(qa_id, question, operation, target_cardinality, candidates):
        spec = build_operand_spec(question=question, operation=operation, target_cardinality=target_cardinality)
        role_specs = spec['roles']
        relation = spec['relation']
        if not role_specs:
            return {'status': 'unsupported_operation', 'constraint_level': None, 'relation': relation, 'operands': [], 'constraint_audit': [], 'assignment_audit': []}
        required_n = len(role_specs)
        if len(candidates) < required_n:
            return {'status': 'insufficient_numeric_candidates', 'constraint_level': None, 'relation': relation, 'operands': [], 'constraint_audit': [], 'assignment_audit': []}
        all_constraint_audit = []
        all_assignment_audit = []
        for level in [0, 1, 2, 3]:
            compatible_by_role = {}
            for role_spec in role_specs:
                role = role_spec['role']
                compatible = []
                for candidate in candidates:
                    ok = role_candidate_compatible(role_spec=role_spec, candidate=candidate, level=level)
                    score_parts = operand_role_score(role_spec, candidate)
                    all_constraint_audit.append({'qa_id': qa_id, 'operation': operation, 'relation': relation, 'constraint_level': level, 'role': role, 'focus': role_spec['focus'], 'candidate_id': candidate['candidate_id'], 'rank': candidate['rank'], 'row_label': candidate['row_label'], 'column_path': candidate['column_path'], 'period_aliases': candidate['period_aliases'], 'compatible': ok, **score_parts})
                    if ok:
                        compatible.append(candidate)
                compatible_by_role[role] = compatible
            if any((len(compatible_by_role[role_spec['role']]) == 0 for role_spec in role_specs)):
                continue
            candidate_lists = [compatible_by_role[role_spec['role']] for role_spec in role_specs]
            best = None

            def recurse(index, chosen):
                nonlocal best
                if index == len(role_specs):
                    if not assignment_pair_compatible(relation=relation, candidates=chosen, level=level):
                        return
                    unary_total = 0.0
                    score_details = []
                    for role_spec, candidate in zip(role_specs, chosen):
                        score_parts = operand_role_score(role_spec, candidate)
                        unary_total += score_parts['total']
                        score_details.append(score_parts)
                    relation_bonus = pair_bonus(relation, chosen)
                    total_score = unary_total + relation_bonus
                    rank_sum = sum((candidate['rank'] for candidate in chosen))
                    audit_row = {'qa_id': qa_id, 'operation': operation, 'relation': relation, 'constraint_level': level, 'evidence_ids': [candidate['candidate_id'] for candidate in chosen], 'roles': [role_spec['role'] for role_spec in role_specs], 'unary_total': unary_total, 'pair_bonus': relation_bonus, 'total_score': total_score, 'rank_sum': rank_sum}
                    all_assignment_audit.append(audit_row)
                    candidate_result = {'score': total_score, 'rank_sum': rank_sum, 'chosen': list(chosen), 'score_details': score_details}
                    if best is None:
                        best = candidate_result
                    elif candidate_result['score'] > best['score']:
                        best = candidate_result
                    elif math.isclose(candidate_result['score'], best['score'], rel_tol=1e-12, abs_tol=1e-12) and candidate_result['rank_sum'] < best['rank_sum']:
                        best = candidate_result
                    return
                role = role_specs[index]['role']
                for candidate in compatible_by_role[role]:
                    candidate_id = candidate['candidate_id']
                    if any((existing['candidate_id'] == candidate_id for existing in chosen)):
                        continue
                    recurse(index + 1, chosen + [candidate])
            recurse(0, [])
            if best is None:
                continue
            operands = []
            for role_spec, candidate, score_parts in zip(role_specs, best['chosen'], best['score_details']):
                operands.append({'role': role_spec['role'], 'focus': role_spec['focus'], 'evidence_id': candidate['candidate_id'], 'value': candidate['numeric_value'], 'rank': candidate['rank'], **score_parts})
            return {'status': 'success', 'constraint_level': level, 'relation': relation, 'assignment_score': best['score'], 'operands': operands, 'constraint_audit': all_constraint_audit, 'assignment_audit': all_assignment_audit}
        return {'status': 'assignment_failed', 'constraint_level': None, 'relation': relation, 'operands': [], 'constraint_audit': all_constraint_audit, 'assignment_audit': all_assignment_audit}
    FORMULA_REGISTRY = {'growth_rate': '(current - previous) / previous * 100', 'difference': 'current - previous', 'ratio_percentage': 'numerator / denominator * 100', 'margin': 'profit / revenue * 100', 'share_percentage': 'part / total * 100', 'ratio': 'numerator / denominator', 'sum': 'sum(items)', 'average': 'sum(items) / n'}

    def execute_formula(operation, operands):
        role_values = {operand['role']: operand['value'] for operand in operands}
        try:
            if operation == 'growth_rate':
                current = role_values['current']
                previous = role_values['previous']
                if previous == 0:
                    return (None, 'division_by_zero')
                return ((current - previous) / previous * Decimal('100'), 'success')
            if operation == 'difference':
                return (role_values['current'] - role_values['previous'], 'success')
            if operation == 'ratio_percentage':
                numerator = role_values['numerator']
                denominator = role_values['denominator']
                if denominator == 0:
                    return (None, 'division_by_zero')
                return (numerator / denominator * Decimal('100'), 'success')
            if operation == 'margin':
                profit = role_values['profit']
                revenue = role_values['revenue']
                if revenue == 0:
                    return (None, 'division_by_zero')
                return (profit / revenue * Decimal('100'), 'success')
            if operation == 'share_percentage':
                part = role_values['part']
                total = role_values['total']
                if total == 0:
                    return (None, 'division_by_zero')
                return (part / total * Decimal('100'), 'success')
            if operation == 'ratio':
                numerator = role_values['numerator']
                denominator = role_values['denominator']
                if denominator == 0:
                    return (None, 'division_by_zero')
                return (numerator / denominator, 'success')
            if operation == 'sum':
                values = [operand['value'] for operand in operands]
                return (sum(values, Decimal('0')), 'success')
            if operation == 'average':
                values = [operand['value'] for operand in operands]
                if not values:
                    return (None, 'empty_operands')
                return (sum(values, Decimal('0')) / Decimal(len(values)), 'success')
            return (None, 'unsupported_operation')
        except Exception as e:
            return (None, f'executor_error:{type(e).__name__}')

    def rounded_result(operation, result):
        if result is None:
            return None
        if operation in {'growth_rate', 'ratio_percentage', 'margin', 'share_percentage', 'ratio'}:
            return result.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        return result

    def build_constraint_plan(qa_id):
        baseline_plan = AUTO94_BY_QA[qa_id]
        question = baseline_plan.get('question') or ''
        operation = baseline_plan.get('operation')
        if operation is None:
            return ({'qa_id': qa_id, 'strategy': 'E1_CONSTRAINT_AWARE_K20', 'candidate_window': EXPERIMENT_K, 'question': question, 'operation': None, 'status': 'not_calculation', 'constraint_level': None, 'operands': [], 'planner_ready': False, 'result': None, 'rounded_result': None}, [], [])
        if operation not in FORMULA_REGISTRY:
            return ({'qa_id': qa_id, 'strategy': 'E1_CONSTRAINT_AWARE_K20', 'candidate_window': EXPERIMENT_K, 'question': question, 'operation': operation, 'status': 'unsupported_operation', 'constraint_level': None, 'operands': [], 'planner_ready': False, 'result': None, 'rounded_result': None}, [], [])
        target_cardinality = CARDINALITY_BY_QA.get(qa_id, {}).get('target_cardinality')
        candidates = get_topk_candidates(qa_id, EXPERIMENT_K)
        assignment = find_constraint_assignment(qa_id=qa_id, question=question, operation=operation, target_cardinality=target_cardinality, candidates=candidates)
        if assignment['status'] != 'success':
            return ({'qa_id': qa_id, 'strategy': 'E1_CONSTRAINT_AWARE_K20', 'candidate_window': EXPERIMENT_K, 'question': question, 'operation': operation, 'formula_id': operation, 'formula': FORMULA_REGISTRY[operation], 'relation': assignment['relation'], 'status': assignment['status'], 'constraint_level': assignment['constraint_level'], 'operands': [], 'selected_evidence_ids': [], 'planner_ready': False, 'execution_status': 'operand_assignment_failed', 'result': None, 'rounded_result': None}, assignment['constraint_audit'], assignment['assignment_audit'])
        operands = assignment['operands']
        result, execution_status = execute_formula(operation=operation, operands=operands)
        plan = {'qa_id': qa_id, 'strategy': 'E1_CONSTRAINT_AWARE_K20', 'candidate_window': EXPERIMENT_K, 'question': question, 'operation': operation, 'formula_id': operation, 'formula': FORMULA_REGISTRY[operation], 'relation': assignment['relation'], 'constraint_level': assignment['constraint_level'], 'assignment_score': assignment['assignment_score'], 'selected_evidence_ids': [operand['evidence_id'] for operand in operands], 'operands': operands, 'planner_ready': bool(result is not None and execution_status == 'success'), 'execution_status': execution_status, 'result': result, 'rounded_result': rounded_result(operation, result)}
        return (plan, assignment['constraint_audit'], assignment['assignment_audit'])
    return {'build_constraint_plan': build_constraint_plan, 'json_safe': json_safe,
            'parse_decimal': parse_decimal, 'execute_formula': execute_formula,
            'rounded_result': rounded_result, 'formula_registry': dict(FORMULA_REGISTRY)}
