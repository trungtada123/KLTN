"""Exact C2_TARGET; context never depends on Gold."""
import re
import unicodedata
SELECTION_WINDOW = 5
SOURCE_PROVENANCE = {'classification': 'EXACT_VERIFIED_FUNCTIONS_LEXICAL_CONTEXT_PACKAGING', 'artifact': 'phase9_9_reconstruction_audit/blocker_resolution/verified_component_bundle.json', 'artifact_sha256': 'c1d1dd19364802b4f60a2b7162abaf0c1a7712dd5e05555f660ee4451cb4cdd9', 'fragments': [{'name': 'fold_text', 'kind': 'FunctionDef', 'source_line': 473, 'sha256': '84c0d3cee40445c7573c7a7070ba455425a59aad1efc096819d58c05f1775e05'}, {'name': 'PAIR_PATTERNS', 'kind': 'Assign', 'source_line': 761, 'sha256': '06eb9a8d4e4ce2b098a28295d38494e6883c1ac3f7ba5218254b28c178b6fd50'}, {'name': 'RATIO_PATTERNS', 'kind': 'Assign', 'source_line': 781, 'sha256': '858388b074d411711c931970834ebce75c683d1c1af1e59c500a6100d933e9c7'}, {'name': 'MULTI_PATTERNS', 'kind': 'Assign', 'source_line': 805, 'sha256': 'a37c9c6e04614074814d37b562ba0cbe9d695c75394249e8ad4ce7273870a4b8'}, {'name': 'EXPLICIT_TWO_PATTERNS', 'kind': 'Assign', 'source_line': 817, 'sha256': 'd41283f9874fcb50bc3e505e7193deba07910c6e662eb288473532e055df907b'}, {'name': 'EXPLICIT_THREE_PATTERNS', 'kind': 'Assign', 'source_line': 825, 'sha256': '77d692e43f3d97e43e222938deb62c66c1bc488b0f4119591954f22946720aa3'}, {'name': 'regex_any', 'kind': 'FunctionDef', 'source_line': 833, 'sha256': 'f011579d95219258a0d389f9af7e11521df4c07cbaee3de14037286370c43b95'}, {'name': 'extract_period_features', 'kind': 'FunctionDef', 'source_line': 850, 'sha256': '155281d4eef5b19b2767d7b50755fa161247518b4e662dd929b390e8e9b68583'}, {'name': 'infer_question_cardinality', 'kind': 'FunctionDef', 'source_line': 910, 'sha256': '3db04b0e1026e7c6f61f390d36b32d00e754f0b2ff87ce98ed00137d7dc657f2'}, {'name': 'get_top5', 'kind': 'FunctionDef', 'source_line': 1289, 'sha256': 'cb68f67cd306446b374da30d90d7fa313c03065af2e63fc4014a238430b9ddff'}, {'name': 'baseline_ids', 'kind': 'FunctionDef', 'source_line': 1317, 'sha256': '66a4a744ffd990a5ea9046f830f08c88c1f0516ec571dd14215dd8694ee03c4c'}, {'name': 'get_candidate_meta', 'kind': 'FunctionDef', 'source_line': 1336, 'sha256': 'b6503a591285b3d4cf77cb5d3dd17d462472e084e753101b6096e7b23604b347'}, {'name': 'table_row_key', 'kind': 'FunctionDef', 'source_line': 1353, 'sha256': '3d3761293c542f51664c5601aa4f074fb9389fbc90db95e6a57e137628c9ed11'}, {'name': 'candidate_kind', 'kind': 'FunctionDef', 'source_line': 1398, 'sha256': '27bc5f0987068422d9950d475a046b95ecb400df26ddd95930d31c9488053101'}, {'name': 'period_match_score', 'kind': 'FunctionDef', 'source_line': 1425, 'sha256': '3166fd4f981a7aeb920822ff21bb279625bc2b631bc97c931dcdea2e843b1399'}, {'name': 'ranked_candidate_objects', 'kind': 'FunctionDef', 'source_line': 1558, 'sha256': '00030c53c04cd7bf691748f0e60eaa5c0a7a2981e0db3b15bd139f17448e7b74'}, {'name': 'augmentation_candidates', 'kind': 'FunctionDef', 'source_line': 1611, 'sha256': '2d48276372bd8ed6794aed081132111dfdfb2950635e3dd6971beb4910936ef0'}, {'name': 'predict_c2', 'kind': 'FunctionDef', 'source_line': 1933, 'sha256': '16489db61fd35ba201fcdb069703f86e600f2796a838ba04adeca32689878a0c'}], 'transformation': 'AST unparse; identical statements/functions nested in explicit lexical context; no dynamic notebook execution'}

def select_c2(RANKING_BY_QA, STRUCTURE_BY_QA, BASELINE_BY_QA, CANDIDATE_META_BY_QA, QUESTION_HINTS):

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

    def get_top5(qa_id):
        return [dict(candidate) for candidate in (RANKING_BY_QA[qa_id].get('ranked_candidates') or [])[:SELECTION_WINDOW]]

    def baseline_ids(qa_id):
        return list(BASELINE_BY_QA[qa_id].get('selected_evidence_ids') or [])

    def get_candidate_meta(qa_id, candidate_id):
        return CANDIDATE_META_BY_QA.get(qa_id, {}).get(candidate_id)

    def table_row_key(candidate):
        if candidate is None:
            return None
        if candidate.get('candidate_role') != 'data_cell':
            return None
        table_id = candidate.get('table_id')
        row = candidate.get('row')
        if table_id is None or row is None:
            return None
        return (table_id, row)

    def candidate_kind(candidate):
        if candidate is None:
            return 'unknown'
        if candidate.get('candidate_role') == 'data_cell':
            return 'table'
        return 'text'

    def period_match_score(question_hint, candidate_meta):
        if candidate_meta is None:
            return 0.0
        if candidate_kind(candidate_meta) != 'table':
            return 0.0
        question = question_hint['question_folded']
        aliases = [fold_text(alias) for alias in candidate_meta.get('period_aliases') or []]
        column_path = fold_text(' '.join(candidate_meta.get('column_path') or []))
        score = 0.0
        for alias in aliases:
            if alias and alias in question:
                score += 3.0
        for year in question_hint['period_features']['years']:
            if any((year in alias for alias in aliases)):
                score += 1.0
        asks_quarter = 'quy ' in question
        asks_luy_ke = 'luy ke' in question or ' thang' in question
        candidate_luy_ke = 'luy ke' in column_path
        if asks_quarter and (not asks_luy_ke) and candidate_luy_ke:
            score -= 1.5
        if asks_luy_ke and candidate_luy_ke:
            score += 1.5
        return float(score)

    def ranked_candidate_objects(qa_id):
        result = []
        for ranking_candidate in get_top5(qa_id):
            candidate_id = ranking_candidate['candidate_id']
            meta = get_candidate_meta(qa_id, candidate_id)
            result.append({'candidate_id': candidate_id, 'rank': int(ranking_candidate['rank']), 'raw_score': float(ranking_candidate['score']), 'meta': meta})
        return result

    def augmentation_candidates(qa_id, selected_ids, hint):
        ranked = ranked_candidate_objects(qa_id)
        remaining = [candidate for candidate in ranked if candidate['candidate_id'] not in selected_ids]
        selected_meta = [get_candidate_meta(qa_id, candidate_id) for candidate_id in selected_ids]
        anchor_meta = selected_meta[0] if selected_meta else None
        anchor_row = table_row_key(anchor_meta)
        anchor_kind = candidate_kind(anchor_meta)
        mode = hint['intent_mode']

        def priority(candidate):
            meta = candidate['meta']
            kind = candidate_kind(meta)
            row_key = table_row_key(meta)
            period_score = period_match_score(hint, meta)
            if mode == 'same_row_period':
                same_row_penalty = 0 if anchor_row is not None and row_key == anchor_row else 1
                kind_penalty = 0 if kind == 'table' else 1
                return (same_row_penalty, kind_penalty, -period_score, candidate['rank'])
            if mode in {'different_row_pair', 'multi_metric'}:
                different_row_penalty = 0 if kind == 'table' and (anchor_row is None or row_key != anchor_row) else 1
                same_type_penalty = 0 if kind == anchor_kind else 1
                return (different_row_penalty, same_type_penalty, -period_score, candidate['rank'])
            if mode == 'pair_unknown':
                return (0, -period_score, candidate['rank'])
            return (0, candidate['rank'])
        remaining.sort(key=priority)
        return remaining

    def predict_c2(qa_id):
        hint = QUESTION_HINTS[qa_id]
        target = hint['target_cardinality']
        selected = baseline_ids(qa_id)
        if len(selected) > target:
            ranking_order = {candidate['candidate_id']: int(candidate['rank']) for candidate in get_top5(qa_id)}
            selected = sorted(selected, key=lambda candidate_id: ranking_order.get(candidate_id, 999))[:target]
        if len(selected) < target:
            additions = augmentation_candidates(qa_id=qa_id, selected_ids=selected, hint=hint)
            for candidate in additions:
                if len(selected) >= target:
                    break
                candidate_id = candidate['candidate_id']
                if candidate_id not in selected:
                    selected.append(candidate_id)
        return selected[:SELECTION_WINDOW]
    return {qa_id: predict_c2(qa_id) for qa_id in RANKING_BY_QA}
