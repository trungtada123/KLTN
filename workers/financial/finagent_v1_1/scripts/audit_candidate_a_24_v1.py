"""Post-lock source audit of Candidate A's 24 non-joint DEV outcomes.

This is evaluation-only. It never imports an inference engine, calls a provider,
changes a prediction, or reads FPT. Existing AI verdicts remain provisional.
"""
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, localcontext, ROUND_HALF_UP
from html import escape
import hashlib
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/pilot_finish_20261102_a/failure_audit'
COMPILED = ROOT / 'runs/m2_source_id_review_compiled_20261101_a'
PACKETS = ROOT / 'runs/m2_source_id_review_20261101_a'
SUITE = ROOT / 'runs/m2_source_id_20261031_a'
COMPARISON = ROOT / 'runs/m1_m2_closeout_20261101_a/comparison.json'
EXPECTED_PREDICTION_LOCK = '678056fb91def64790a53d15bc0e61ebd66f30ee7678d807145ca686055f4d20'
EXPECTED_REVIEW_LOCK = '49fa061e755f0817f82d1aba4e96a0193ef2feea92acc83747daf4c216d26753'
READS = []


def digest(path):
    path = Path(path).resolve()
    assert 'fpt' not in str(path).casefold() and path.name != '.env'
    raw = path.read_bytes()
    value = hashlib.sha256(raw).hexdigest()
    READS.append({'path': str(path), 'sha256': value, 'access': 'HASH_ONLY'})
    return value


def read(path, *, lines=False):
    path = Path(path).resolve()
    assert 'fpt' not in str(path).casefold() and path.name != '.env'
    raw = path.read_bytes()
    READS.append({'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest(),
                 'access': 'POST_PREDICTION_LOCK_EVALUATION_JSON'})
    if lines:
        return [json.loads(line) for line in raw.decode('utf-8-sig').splitlines() if line.strip()]
    return json.loads(raw.decode('utf-8-sig'))


def resolve(value):
    value = str(value).replace('\\', '/')
    if os.name != 'nt' and re.match(r'^[A-Za-z]:/', value):
        value = '/mnt/' + value[0].lower() + value[2:]
    path = Path(value)
    if path.is_absolute():
        return path.resolve()
    return ((ROOT.parent if value.startswith(ROOT.name + '/') else ROOT) / path).resolve()


def write(path, value, *, lines=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8', newline='\n') as stream:
        if isinstance(value, str):
            stream.write(value)
        elif lines:
            for row in value:
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
        else:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')


def verify_lock(folder, lock, *, selected=None):
    pins = lock['artifact_pins']
    for name in selected or pins:
        target = (folder / name).resolve()
        assert target.is_relative_to(folder.resolve()) and digest(target) == pins[name], name


def reference(source, quote, *, present, cited=False, role='review_reference'):
    assert isinstance(quote, str) and quote and quote in source['text']
    table = source.get('table') or {}
    return {'source_id': source['source_unit_id'], 'source_document_id': source['source_document_id'],
            'page': source['page'], 'block_id': source.get('block_id'),
            'table_id': table.get('table_id'), 'row': table.get('row'), 'col': table.get('col'),
            'cell_id': source.get('cell_id'), 'quote': quote, 'source_text': source['text'],
            'grounding': source.get('grounding'), 'in_actual_input': present,
            'actually_cited': cited, 'role': role}


def classify(row):
    errors = set(row['error_types'])
    verdict = row['verdict']
    if verdict == 'ABSTAIN':
        assert row['input_support'] in {'NONE', 'PARTIAL'}
        return ('INPUT_EVIDENCE_MISSING', 'SAFE_ABSTENTION_WITH_INPUT_GAP',
                'Giữ từ chối trong pilot. Kiểm cơ chế tìm đủ từng nguồn/operand trước khi thử thay đổi retrieval; không ép model đoán hoặc thay nguồn bằng chỉ tiêu gần tên.',
                'No new answer or retrieval change in this audit')
    if row['input_support'] in {'NONE', 'PARTIAL'}:
        return ('INPUT_REQUIRED_SOURCE_MISSING', 'UNSUPPORTED_ANSWER' if verdict == 'INCORRECT' else 'CONTENT_WITH_SOURCE_GAP',
                'Chưa công nhận đủ nguồn. Phải có đúng bảng/thuyết minh/kỳ/phạm vi được hỏi; nếu thiếu thì nêu thiếu nguồn hoặc chuyển review, không tự miễn yêu cầu nguồn hay sửa dấu.',
                'Review source-role/coverage before any new candidate')
    if errors.intersection({'rounding_error', 'incorrect_rounding', 'calculation_rounding_error'}):
        return ('CALCULATION_ROUNDING', 'WRONG_PUBLISHED_NUMBER',
                'Chứng minh đúng operands trước, rồi dùng Decimal và quy tắc làm tròn để kiểm kết quả. Không chỉ thay số trong output đã khóa; thay đổi sản phẩm cần revision riêng và đo lại đủ tập.',
                'A new calculation integration, if authorized, must preserve source/unit/period and whole-set behavior')
    if 'wrong_operands' in errors:
        return ('SOURCE_METRIC_SCOPE_SELECTION', 'WRONG_OPERANDS',
                'So scope và cơ sở kế toán của từng tổng trước phép trừ. Có nguồn thay thế đúng trong input nhưng nguồn model chọn thuộc bảng rủi ro; không dùng Decimal để hợp thức hóa cặp số sai.',
                'Fix evidence choice, not arithmetic; retain original outcome')
    if errors.intersection({'missing_requested_total', 'omitted_specific_borrowing_capitalization_exception'}):
        return ('ANSWER_COMPLETENESS', 'MISSING_REQUESTED_COMPONENT',
                'Kiểm đủ các thành phần câu hỏi trước công bố: kết quả tổng hoặc ngoại lệ chính sách cần được nêu. Citation đúng cho phần đã nói không làm câu trả lời thiếu thành đầy đủ.',
                'Completeness review, not broader retrieval when input already complete')
    if 'unsupported_category_expansion' in errors:
        return ('ANSWER_SEMANTIC_EXPANSION', 'UNSUPPORTED_EXTRA_CLAIM',
                'Giữ đúng chủ ngữ/phạm vi định nghĩa trong tài liệu và tránh thêm diễn giải ngoài yêu cầu. Reviewer kiểm phát biểu phụ, không chỉ số hoặc cụm trả lời chính.',
                'Constrain unsupported elaboration in a separately measured revision')
    if 'ambiguous_contra_asset_sign' in errors:
        return ('SIGN_AND_ACCOUNTING_PRESENTATION', 'NEEDS_HUMAN_SIGN_ADJUDICATION',
                'Human phân xử cách trình bày số dư dương so với số giảm trừ âm trong nguồn thay thế. Nếu dùng nguồn signed phải giải thích rõ, không tự abs và không sửa Gold/output.',
                'Human source/sign interpretation pending')
    if 'citation_wrong_period_header' in errors:
        return ('CITATION_PERIOD_ATTRIBUTION', 'WRONG_HEADER_CITATION',
                'Kiểm liên kết cell giá trị với header cột/kỳ nguồn. Giữ đáp án đúng nội dung nhưng không cộng đủ support khi model cite header kỳ khác.',
                'Citation attribution issue, not missing evidence')
    if 'citation_id_contract_failure' in errors:
        return ('CITATION_SCHEMA_CONTRACT', 'INVALID_EXTRA_SOURCE_ID',
                'Giữ trạng thái citation-invalid và chỉ cho review. Source ID phải đúng giá trị trong catalog; không sửa JSON/ID âm thầm hay xem content đúng là contract PASS.',
                'Schema repair would be a new contract revision, not retrospective success')
    if 'required_event_note_not_cited' in errors:
        return ('REQUIRED_SOURCE_SELECTION', 'NEEDS_HUMAN_SOURCE_ADJUDICATION',
                'Human chốt literal source requirement của câu hỏi. Nguồn sự kiện đúng đã có trong input nhưng citation dùng mục cổ tức; giữ điểm nguồn hiện tại cho đến khi có quyết định, không sửa rubric để cứu điểm.',
                'Human literal-source interpretation pending')
    raise AssertionError('Unclassified failure: ' + row['qa_id'])


def decimal_review(packet, registry):
    calculation = packet['gold_record'].get('calculation')
    if not calculation:
        return None
    inputs = calculation.get('inputs')
    assert isinstance(inputs, dict) and inputs
    with localcontext() as context:
        context.prec = calculation.get('decimal_precision', 50)
        numbers = {key: Decimal(str(value)) for key, value in inputs.items()}
        operation = calculation['operation']
        values = list(numbers.values())
        if operation == 'growth_rate':
            result = (numbers['current'] - numbers['previous']) / numbers['previous'] * 100
        elif operation == 'sum':
            result = sum(values, Decimal(0))
        elif operation == 'difference':
            result = numbers['a'] - numbers['b']
        elif operation == 'ratio':
            result = numbers['a'] / numbers['b']
        elif operation == 'ratio_percentage':
            result = numbers['a'] / numbers['b'] * 100
        elif operation == 'share_percentage':
            result = numbers['part'] / numbers['total'] * 100
        elif operation == 'margin':
            result = numbers['profit'] / numbers['revenue'] * 100
        else:
            raise AssertionError('No new calculation operation permitted: ' + operation)
        expected = Decimal(str(packet['gold_record']['gold_answer']).replace('%', ''))
        places = calculation.get('round_decimal_places', max(0, -expected.as_tuple().exponent))
        rounded = result.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
        assert rounded == expected
    refs = calculation.get('input_evidence') or {}
    linked = []
    for index, (key, value) in enumerate(inputs.items()):
        source_id = refs.get(key, {}).get('source_unit_id')
        if source_id is None:
            source_id = packet['canonical_gold_source_ids'][index]
        source = registry[source_id]
        text = re.sub(r'<[^>]+>', '', source['text']).strip()
        normalized = text.replace('.', '').replace(',', '').replace(' ', '')
        if normalized.startswith('(') and normalized.endswith(')'):
            normalized = '-' + normalized[1:-1]
        assert Decimal(normalized) == Decimal(str(value)), (packet['qa_id'], key, source_id)
        linked.append({'input_role': key, 'value': str(value), 'source_id': source_id,
            'quote': source['text'], 'page': source['page'], 'source_document_id': source['source_document_id']})
    return {'operation': operation, 'formula': calculation['formula'], 'canonical_inputs': linked,
            'decimal_result_before_rounding': str(result), 'round_decimal_places': places,
            'rounding': 'ROUND_HALF_UP', 'decimal_result': str(rounded), 'gold_result': str(expected),
            'matches_locked_gold': True, 'evaluation_only_not_generated_answer': True}


def html_report(rows, summary, pdfs):
    cards = []
    for row in rows:
        refs = []
        for source in row['canonical_evidence']:
            url = os.path.relpath(pdfs[row['dataset']], OUT).replace('\\', '/') + '#page=' + str(source['page'])
            locator = f"page {source['page']} · {source['table_id'] or source['block_id']} · r{source['row']}/c{source['col']}"
            refs.append('<tr><td>' + escape(source['source_id']) + '</td><td><a href="' + escape(url, quote=True) + '">' + escape(locator) + '</a></td><td>' + escape(str(source['in_actual_input'])) + '</td><td>' + escape(str(source['actually_cited'])) + '</td><td><pre>' + escape(source['quote']) + '</pre></td></tr>')
        cited = ''.join('<details><summary>' + escape(source['source_id']) + ' · page ' + str(source['page']) + '</summary><p>' + escape(source['claim_text']) + '</p><pre>' + escape(source['quote']) + '</pre></details>' for source in row['actual_citation_evidence'])
        calculation = ('<details><summary>Decimal kiểm lại từ canonical source (evaluation-only)</summary><pre>' + escape(json.dumps(row['decimal_recomputation'], ensure_ascii=False, indent=2)) + '</pre></details>') if row['decimal_recomputation'] else ''
        cards.append('<article data-priority="' + str(row['priority']) + '"><header><b>' + escape(row['dataset'] + ' / ' + row['qa_id']) + '</b><span>' + escape(row['original_verdict'] + ' · ' + row['audit_case_type']) + '</span></header><h2>' + escape(row['question']) + '</h2><div class="answer">' + escape(row['answer_text'] or '(ABSTAIN — không có đáp án/citation)') + '</div><p><b>Điểm mất đầu tiên:</b> ' + escape(row['earliest_failure_stage']) + '</p><p><b>Lý do đã khóa:</b> ' + escape(row['original_rationale']) + '</p><p><b>Việc xử lý:</b> ' + escape(row['action']) + '</p><p class="small">Input: ' + escape(row['original_input_support']) + ' · Citation: ' + escape(row['original_citation_support']) + ' · Required source: ' + escape(row['original_required_source_satisfaction']) + '</p><table><thead><tr><th>Canonical source</th><th>PDF/locator</th><th>Trong input</th><th>Model đã cite ID</th><th>Quote chuẩn</th></tr></thead><tbody>' + ''.join(refs) + '</tbody></table><details><summary>Citation model thực sự chọn (không phải canonical Gold mặc định)</summary>' + (cited or '<p>Không có citation.</p>') + '</details>' + calculation + '<p class="notice">Human status: ' + escape(row['human_status']) + '. Không sửa verdict, Gold hoặc output đã khóa.</p></article>')
    return '''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; connect-src 'none'"><title>Candidate A · 24 ca cần xử lý</title><style>body{font:15px/1.6 system-ui,sans-serif;background:#f3f6fa;color:#17344e;margin:0}main{max-width:1200px;margin:auto;padding:24px}h1{font-size:27px}article{background:white;border:1px solid #cad6e0;border-radius:8px;padding:22px;margin:20px 0}header{display:flex;justify-content:space-between;gap:20px}header span,.small{font-size:12px;color:#526b80}h2{font-size:19px}.answer{white-space:pre-wrap;background:#eaf2fc;border-left:4px solid #286bad;padding:14px}table{width:100%;border-collapse:collapse;font-size:12px}td,th{border:1px solid #cbd6df;padding:7px;text-align:left;vertical-align:top}pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:0;max-height:350px;overflow:auto;font:12px/1.5 ui-monospace,monospace}details{margin:12px 0;padding:8px;border:1px solid #d8e2eb}summary{cursor:pointer;font-weight:600}.notice{background:#fff3d6;padding:10px;font-size:12px}a{color:#145fa0}.intro{background:#163b5a;color:white;padding:20px;border-radius:8px}.intro a{color:#d9eaff}@media(max-width:700px){main{padding:10px}article{padding:14px}header{display:block}table{display:block;overflow:auto}}</style><main><div class="intro"><h1>24 ca Candidate A chưa đạt đúng và đủ nguồn</h1><p>Chỉ audit outputs đã khóa; không gọi API/model hoặc tạo đáp án mới. Review gốc và phân loại nguyên nhân đều AI-assisted provisional, chưa human nghiệm thu.</p><p>5 INCORRECT · 4 PARTIAL · 6 CORRECT nhưng thiếu chứng minh · 9 ABSTAIN. Các source/PDF links là dữ liệu cho reviewer, không phải nguồn đã được model sử dụng nếu cột Trong input = false.</p></div>''' + ''.join(cards) + '</main></html>\n'


def main():
    assert not OUT.exists(), 'preserve any existing audit output'
    assert digest(SUITE / 'prediction_lock.json') == EXPECTED_PREDICTION_LOCK
    prediction = read(SUITE / 'prediction_lock.json')
    assert prediction['PREDICTIONS_LOCKED'] and prediction['qa_count'] == 150
    verify_lock(SUITE, prediction, selected=['terminal_outcomes.jsonl', 'preregistration.json'])
    assert digest(COMPILED / 'review_lock.json') == EXPECTED_REVIEW_LOCK
    lock = read(COMPILED / 'review_lock.json')
    verify_lock(COMPILED, lock)
    assert lock['generation_prediction_lock_sha256'] == EXPECTED_PREDICTION_LOCK
    assert digest(PACKETS / 'packet_lock.json') == lock['packet_lock_sha256']
    packet_lock = read(PACKETS / 'packet_lock.json')
    verify_lock(PACKETS, packet_lock, selected=['packets.jsonl', 'source_index.jsonl'])
    closeout_lock = read(COMPARISON.parent / 'closeout_lock.json')
    verify_lock(COMPARISON.parent, closeout_lock, selected=['comparison.json'])
    comparison = read(COMPARISON)
    failures = {(row['dataset'], row['qa_id']): row for row in comparison['changes'] if not row['A_joint']}
    assert len(failures) == 24
    annotations = read(COMPILED / 'annotations.jsonl', lines=True)
    annotation_index = {(row['dataset'], row['qa_id']): row for row in annotations}
    packets = {key: row for row in read(PACKETS / 'packets.jsonl', lines=True)
               if (key := (row['dataset'], row['qa_id'])) in failures}
    assert set(packets) == set(failures)
    manifest = read(ROOT / 'configs/pilot_source_manifest.json')
    registries, pdfs = {}, {}
    for dataset in ('sawaco_dev', 'acb_dev2', 'hpg_dev3'):
        entry = manifest['documents'][dataset]
        registry_path = resolve(entry['registry_path'])
        assert digest(registry_path) == entry['input_pins'][entry['registry_path']]
        rows = read(registry_path, lines=True)
        assert len(rows) == len({row['source_unit_id'] for row in rows})
        registries[dataset] = {row['source_unit_id']: row for row in rows}
        pdfs[dataset] = resolve(entry['pdf_path'])
        assert digest(pdfs[dataset]) == entry['pdf_sha256']
    source_index = {(row['dataset'], row['source_unit_id']): row for row in read(PACKETS / 'source_index.jsonl', lines=True)}
    rows, count_checks = [], Counter()
    for key, change in failures.items():
        annotation, packet = annotation_index[key], packets[key]
        dataset, qa_id = key
        registry, catalog = registries[dataset], packet['source_catalog']
        actual = annotation['actual_answer']
        assert annotation['verdict'] == change['A_verdict'] and annotation['authority'] == 'AI_ASSISTED_PROVISIONAL'
        assert annotation['human_verdict'] is None and packet['evaluation_only'] is True
        assert actual['question'] == packet['question'] and actual['qa_id'] == qa_id
        packet_answer = packet['answers']['source_id']
        for field in ('answer_text', 'status', 'claims', 'citations', 'raw_model_output', 'request_sha256'):
            assert actual[field] == packet_answer[field], (qa_id, field)
        actual_citations, cited_ids = [], set()
        for citation in actual['citations']:
            source_id, quote = citation['source_id'], citation['quote']
            source = catalog.get(source_id)
            # Invalid attempted IDs remain structural failures, not invented
            # canonical evidence. Valid citations can be inspected separately.
            if source is None:
                actual_citations.append({'source_id': source_id, 'quote': quote,
                    'claim_text': citation['claim_text'], 'page': None, 'validation': 'INVALID_SOURCE_ID_RETAINED'})
                continue
            assert quote == source['text']
            canonical_ids = source.get('canonical_source_unit_ids', [])
            if source_id in registry:
                canonical = registry[source_id]
                assert quote == canonical['text']
                assert source['source_document_id'] == canonical['source_document_id']
                assert source['pdf_page'] == canonical['page']
                table = canonical.get('table') or {}
                for name in ('row', 'col'):
                    assert source.get(name) == table.get(name)
                count_checks['canonical_citation_checks'] += 1
            else:
                assert source['locator_precision'] == 'CHUNK_PAGE' and canonical_ids
                assert all(identity in registry for identity in canonical_ids)
            cited_ids.add(source_id)
            actual_citations.append({'source_id': source_id, 'quote': quote,
                'claim_text': citation['claim_text'], 'page': source['pdf_page'],
                'table_id': source.get('table_id'), 'row': source.get('row'), 'col': source.get('col'),
                'source_document_id': source['source_document_id'], 'validation': 'EXACT_ACTUAL_INPUT_CITATION'})
            count_checks['actual_input_citation_checks'] += 1
        canonical_refs = []
        for source_id in packet['canonical_gold_source_ids']:
            source = registry[source_id]
            frozen_source = source_index[dataset, source_id]
            assert all(source.get(name) == frozen_source.get(name) for name in
                       ('source_document_id', 'page', 'text', 'block_id', 'cell_id', 'table'))
            canonical_refs.append(reference(source, source['text'], present=source_id in catalog,
                                             cited=source_id in cited_ids, role='CANONICAL_GOLD_EVALUATION_ONLY'))
            count_checks['canonical_gold_source_checks'] += 1
        refs = []
        for ref in annotation['source_refs']:
            source = registry[ref['source_unit_id']]
            refs.append(reference(source, ref['quote'], present=ref['source_unit_id'] in catalog,
                                  cited=ref['source_unit_id'] in cited_ids))
            count_checks['review_source_quote_checks'] += 1
        for ref in annotation['input_refs']:
            source = catalog[ref['source_id']]
            assert ref['quote'] in source['text'] and ref['source_unit_id'] in registry
            assert ref['quote'] in registry[ref['source_unit_id']]['text']
            count_checks['review_input_quote_checks'] += 1
        stage, case_type, action, scope = classify(annotation)
        decimal = decimal_review(packet, registry)
        if decimal:
            count_checks['decimal_recomputations'] += 1
        bucket = 'CORRECT_BUT_INSUFFICIENT_PROOF' if annotation['verdict'] == 'CORRECT' else annotation['verdict']
        priority = {'INCORRECT': 1, 'PARTIAL': 2, 'CORRECT_BUT_INSUFFICIENT_PROOF': 3, 'ABSTAIN': 4}[bucket]
        human_pending = qa_id in {'ACB_H1_021', 'HPG_H1_045'}
        rows.append({'dataset': dataset, 'qa_id': qa_id, 'question': actual['question'],
            'answer_text': actual['answer_text'], 'application_status': actual['status'],
            'request_sha256': actual['request_sha256'], 'original_verdict': annotation['verdict'],
            'bucket': bucket, 'priority': priority, 'original_input_support': annotation['input_support'],
            'original_citation_support': annotation['citation_support'],
            'original_required_source_satisfaction': annotation['required_source_satisfaction'],
            'original_error_types': annotation['error_types'], 'original_rationale': annotation['rationale'],
            'earliest_failure_stage': stage, 'audit_case_type': case_type, 'action': action,
            'revision_scope_note': scope, 'classification_authority': 'NEW_OFFLINE_AUDIT_INFERENCE_FROM_LOCKED_PROOFS',
            'verdict_authority': 'EXISTING_AI_ASSISTED_PROVISIONAL_UNCHANGED',
            'human_status': 'NEEDS_HUMAN_ADJUDICATION' if human_pending else 'PENDING_HUMAN_REVIEW',
            'canonical_evidence': canonical_refs, 'review_evidence': refs,
            'actual_citation_evidence': actual_citations,
            'actual_top5_ids': [hit.get('chunk_id') for hit in packet['hits']],
            'canonical_gold_ids_absent_from_input': [sid for sid in packet['canonical_gold_source_ids'] if sid not in catalog],
            'gold_requirement': {'answer': packet['gold_record']['gold_answer'],
                'unit': packet['gold_record'].get('unit'), 'period': packet['gold_record'].get('period'),
                'calculation': packet['gold_record'].get('calculation')},
            'decimal_recomputation': decimal,
            'evidence_membership_is_not_semantic_support': True,
            'new_answer_generated': False, 'old_outcome_changed': False, 'evaluation_only': True})
    rows.sort(key=lambda row: (row['priority'], row['dataset'], row['qa_id']))
    buckets = dict(Counter(row['bucket'] for row in rows))
    assert buckets == {'INCORRECT': 5, 'PARTIAL': 4, 'CORRECT_BUT_INSUFFICIENT_PROOF': 6, 'ABSTAIN': 9}
    assert len(rows) == len({(row['dataset'], row['qa_id']) for row in rows}) == 24
    assert count_checks['decimal_recomputations'] == 8
    summary = {'created_at': datetime.now(timezone.utc).isoformat(),
        'status': 'CANDIDATE_A_24_OFFLINE_AUDIT_COMPLETE_HUMAN_PENDING',
        'source_prediction_lock_sha256': EXPECTED_PREDICTION_LOCK,
        'source_review_lock_sha256': EXPECTED_REVIEW_LOCK, 'qa_count': 24, 'bucket_counts': buckets,
        'per_document': dict(Counter(row['dataset'] for row in rows)),
        'earliest_failure_counts': dict(Counter(row['earliest_failure_stage'] for row in rows)),
        'proof_checks': dict(count_checks), 'human_adjudication_ids': [row['qa_id'] for row in rows if row['human_status'] == 'NEEDS_HUMAN_ADJUDICATION'],
        'appropriate_abstentions_with_missing_input': sum(row['audit_case_type'] == 'SAFE_ABSTENTION_WITH_INPUT_GAP' for row in rows),
        'API_calls': 0, 'model_calls': 0, 'retrieval_runs': 0, 'predictions_regenerated': 0,
        'Gold_or_predictions_changed': False, 'FPT_opened': False, 'human_accepted': False,
        'rubric_changed': False, 'third_candidate_created': False,
        'paper_search_needed_for_current_proofs': False,
        'first_action': 'Review the five incorrect and four partial actual answers; retain missing-input abstentions. Do not tune a new candidate from this audit alone.'}
    # All protected reads are rehashed after evaluation before writing outputs.
    input_pins = {row['path']: row['sha256'] for row in READS}
    for name, expected in input_pins.items():
        assert digest(name) == expected, 'protected input changed during audit'
    OUT.mkdir(parents=True)
    write(OUT / 'failure_ledger.jsonl', rows, lines=True)
    write(OUT / 'summary.json', summary)
    write(OUT / 'index.html', html_report(rows, summary, pdfs))
    write(OUT / 'access_log.json', {'scope': 'POST_LOCK_OFFLINE_DEV_EVALUATION_ONLY', 'reads': READS,
          'contains_Gold_annotations': True, 'not_for_inference': True, 'FPT_opened': False,
          'API_calls': 0, 'model_calls': 0})
    write(OUT / 'audit_manifest.json', {'created_at': summary['created_at'], 'qa_count': 24,
          'status': summary['status'], 'input_pins': input_pins,
          'generator_sha256': digest(__file__), 'output_pins': {name: digest(OUT / name) for name in
              ('failure_ledger.jsonl', 'summary.json', 'index.html', 'access_log.json')},
          'human_accepted': False, 'no_self_referential_hash': True})
    print(json.dumps({'status': summary['status'], 'qa_count': 24, 'bucket_counts': buckets,
        'earliest_failure_counts': summary['earliest_failure_counts'], 'proof_checks': dict(count_checks)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
