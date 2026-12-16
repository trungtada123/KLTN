"""Package verified research closeout; no deployment, inference or Gold edits."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
from html import escape
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / 'runs'
CLOSE = RUNS / 'm1_m2_closeout_20261101_a'
OUT = RUNS / 'm1_m2_handoff_20261101_a'

def require(ok, reason):
    if not ok:
        raise ValueError('M1_M2_HANDOFF: ' + reason)

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))

def pins(folder, lock_name):
    lock = read(folder / lock_name)
    require(bool(lock['artifact_pins']), 'empty lock')
    for name, digest in lock['artifact_pins'].items():
        target = (folder / name).resolve()
        require(target.is_relative_to(folder) and sha(target) == digest, 'artifact hash drift')
    return lock

def joint(row):
    return (row['verdict'] == 'CORRECT' and row['input_support'] == 'COMPLETE'
        and row['required_source_satisfaction'] in ('COMPLETE', 'NOT_APPLICABLE')
        and row['citation_support'] == 'COMPLETE' and not row['compiler_structural_errors']
        and (row['actual_answer'].get('citation_validation') or {}).get('valid') is True)

def main():
    require(not OUT.exists(), 'preserve existing handoff')
    close_lock = pins(CLOSE, 'closeout_lock.json')
    require(close_lock['M1_M2_TECHNICAL_CLOSEOUT_LOCKED'] is True, 'strict technical closeout required')
    comparison = read(CLOSE / 'comparison.json')
    require(comparison['selected_reference_candidate'] == 'A' and comparison['technical_quality_conclusion'] == 'NO_GO_M2_QUALITY', 'unexpected decision; inspect before packaging')
    require(comparison['human_review_accepted'] is False and comparison['production_promoted'] is False,
            'never manufacture acceptance')
    suites = {'A': RUNS / 'm2_source_id_20261031_a', 'B': RUNS / 'm2_source_decimal_20261101_a'}
    reviews = {'A': RUNS / 'm2_source_id_review_compiled_20261101_a',
               'B': RUNS / 'm2_source_decimal_review_compiled_20261101_a'}
    annotations = {}
    for arm in ('A', 'B'):
        lock = pins(reviews[arm], 'review_lock.json')
        require(lock['generation_prediction_lock_sha256'] == sha(suites[arm] / 'prediction_lock.json'), 'generation/review linkage')
        annotations[arm] = [json.loads(s) for s in (reviews[arm] / 'annotations.jsonl').open(encoding='utf8')]
        require(len(annotations[arm]) == 150 and sum(joint(r) for r in annotations[arm]) == 126, 'full matrix metrics differ')
    m1_path = RUNS / 'retrieval_source_features_closeout_20261031_a/retrieval_candidate_config.json'
    m1 = read(m1_path)
    for relative, expected in m1['implementation_sha256'].items():
        require(sha(ROOT / relative) == expected, 'M1 implementation drift')
    a_pr = read(suites['A'] / 'preregistration.json')
    input_lock = RUNS / 'm2_inputs_20261031_a/prepared_lock.json'
    require(sha(input_lock) == a_pr['source_prepared_lock_sha256'], 'selected input lock drift')
    rows = []
    for a, b in zip(annotations['A'], annotations['B']):
        require((a['dataset'], a['qa_id']) == (b['dataset'], b['qa_id']), 'same question/order required')
        rows.append({'dataset': a['dataset'], 'qa_id': a['qa_id'], 'question': a['actual_answer']['question'],
            'selected_candidate': 'A', 'A': {'answer_text': a['actual_answer']['answer_text'], 'verdict': a['verdict'],
                'joint_correct': joint(a), 'input_support': a['input_support'], 'citation_support': a['citation_support'],
                'required_source_satisfaction': a['required_source_satisfaction'], 'rationale': a['rationale'],
                'error_types': a['error_types'], 'source_refs': a['source_refs'], 'actual_citations': a['actual_answer'].get('citations', [])},
            'B': {'answer_text': b['actual_answer']['answer_text'], 'verdict': b['verdict'], 'joint_correct': joint(b),
                'input_support': b['input_support'], 'citation_support': b['citation_support'],
                'required_source_satisfaction': b['required_source_satisfaction'], 'rationale': b['rationale'],
                'error_types': b['error_types'], 'source_refs': b['source_refs'], 'actual_citations': b['actual_answer'].get('citations', [])}})
    selected = {'candidate_id': 'finagent_v11_m1_v4_m2_A_source_id_20261101',
        'classification': 'MEASURED_RESEARCH_REFERENCE_NOT_PRODUCTION_APPROVAL',
        'selection': 'A', 'technical_quality_conclusion': comparison['technical_quality_conclusion'],
        'same_configuration_all_documents': True, 'per_question_candidate_mixing': False,
        'retrieval': {'config_path': str(m1_path), 'config_sha256': sha(m1_path), 'candidate_id': m1['candidate_id'],
                      'canonical_Complete_at_5': {'sawaco_dev': 49, 'acb_dev2': 38, 'hpg_dev3': 47, 'total': 134, 'denominator': 150}},
        'answer': {'contract': 'source_id_contract_v1', 'model': a_pr['policy']['transport']['model'],
                   'temperature': 0, 'maxOutputTokens': 2048, 'prepared_input_lock': str(input_lock),
                   'prepared_input_lock_sha256': sha(input_lock), 'prediction_lock': str(suites['A'] / 'prediction_lock.json'),
                   'prediction_lock_sha256': sha(suites['A'] / 'prediction_lock.json'),
                   'request_reconstruction_rule': 'Use exact prepared source_id request bodies; no query rewriting, Gold annotations, scalar repair or per-QA model/contract changes',
                   'source_code_pins': a_pr['code_pins'], 'frozen_package_pins': a_pr['frozen_package_pins']},
        'measured_quality': comparison['A'], 'measured_per_document': {ds: values['A'] for ds, values in comparison['per_document'].items()},
        'status': 'NO_GO_M2_QUALITY', 'quality_thresholds_human_approved': False,
        'human_review_accepted': False, 'HPG_Gold_human_review_pending': True,
        'automatic_release_authorized': False, 'production_promoted': False,
        'M3_M4_M5_executed': False, 'FPT_opened': False,
        'limitations': ['DEV_ALREADY_EXPOSED_NOT_UNSEEN_GENERALIZATION', 'AI_ASSISTED_REVIEW_NOT_HUMAN_ACCEPTANCE',
                        'A_42_RECORDS_MISSING_FINALLY_ACCESS_LOG', 'CITATION_STRUCTURE_NOT_ENTAILMENT',
                        'NOT_ALL_CALCULATIONS_SOURCE_CORRECT', 'M1_CANONICAL_COVERAGE_NOT_ANSWER_ACCURACY']}
    OUT.mkdir()
    def write(name, value):
        (OUT / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf8')
    write('selected_candidate_config.json', selected)
    write('quality_summary.json', {k: v for k, v in comparison.items() if k != 'changes'})
    write('question_answer_comparison150.json', rows)
    write('selected_A_failure_ledger24.json', [r for r in rows if not r['A']['joint_correct']])
    require(len([r for r in rows if not r['A']['joint_correct']]) == 24, 'selected failure ledger count')
    html = ['<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
        '<title>M1/M2 — kết quả và bàn giao</title><style>body{font:16px/1.6 system-ui,sans-serif;max-width:1120px;margin:36px auto;padding:0 22px;color:#19344a}table{border-collapse:collapse;width:100%}td,th{border:1px solid #c4d3df;padding:10px;vertical-align:top}th{background:#eaf2f7}pre{white-space:pre-wrap;overflow-wrap:anywhere}summary{cursor:pointer;font-weight:600}details{border:1px solid #d7e1e9;padding:12px;margin:12px 0}.warn{background:#fff0d7;padding:16px;border-left:4px solid #a56400}a{color:#145e92}</style>',
        '<h1>M1/M2 đã đóng chu kỳ kỹ thuật</h1><p class="warn"><b>Giữ A làm candidate tham chiếu · NO_GO_M2_QUALITY</b><br>Không phải nghiệm thu production. Review do AI hỗ trợ; human và HPG Gold còn pending.</p>',
        '<p>M1: Top5 đủ evidence Gold ở134/150 câu (SAWACO49, ACB38, HPG47). Đây là coverage nguồn, không phải accuracy đáp án.</p>',
        '<table><tr><th>Độ đo</th><th>A — source ID</th><th>B — thêm Decimal</th></tr>']
    for title, key in [('Đúng nội dung /150', 'content_correct'), ('Đúng + đủ nguồn/citation/contract /150', 'joint_correct'),
                       ('Câu có đáp án /150', 'answered'), ('Calculation đúng nội dung /26', 'calculation_content_correct'),
                       ('Calculation đúng + đủ chứng minh /26', 'calculation_joint_correct')]:
        html.append('<tr><td>' + title + '</td><td>' + str(comparison['A'][key]) + '</td><td>' + str(comparison['B'][key]) + '</td></tr>')
    html.extend(['</table><p>B sửa lỗi làm tròn nhưng không tăng joint126, giảm content132→130 và coverage141→140. Không ghép nhánh thắng theo từng câu; không mở candidateC.</p>',
        '<p><a href="../m2_compact_review_a_20261101_b/index.html">Mở review candidate A đã chọn:150 câu, citation và locator</a><br>',
        '<a href="../m2_compact_review_b_20261101_a/index.html">Mở review B:150 câu và trace Decimal</a><br>',
        '<a href="../../docs/m1_m2_closeout_results_20261101.md">Báo cáo đầy đủ và giới hạn</a></p>',
        '<h2>Đối chiếu150 câu</h2><p>Mỗi hàng giữ nguyên cả hai actual answers và verdict. Nội dung source trong chi tiết chỉ để review, không dùng làm inference input.</p>'])
    for row in rows:
        html.append('<details><summary>' + escape(row['dataset'] + ' / ' + row['qa_id'] + ' · A=' + row['A']['verdict'] + ' · B=' + row['B']['verdict']) + '</summary><h3>' + escape(row['question']) + '</h3><table><tr><th>A (đã chọn làm reference)</th><th>B</th></tr><tr>')
        for arm in ('A', 'B'):
            r = row[arm]
            html.append('<td><pre>' + escape(r['answer_text'] or '(Không có đáp án)') + '</pre><b>' + escape(r['verdict']) + ' · joint=' + str(r['joint_correct']) + '</b><p>' + escape(r['rationale']) + '</p><details><summary>Actual citations và nguồn đối chiếu</summary><pre>' + escape(json.dumps({k: r[k] for k in ('actual_citations', 'source_refs')}, ensure_ascii=False, indent=2)) + '</pre></details></td>')
        html.append('</tr></table></details>')
    (OUT / 'index.html').write_text(''.join(html), encoding='utf8')
    artifacts = {p.name: sha(p) for p in OUT.iterdir() if p.is_file()}
    external = [CLOSE / 'closeout_lock.json', m1_path, suites['A'] / 'prediction_lock.json', suites['B'] / 'prediction_lock.json',
        reviews['A'] / 'review_lock.json', reviews['B'] / 'review_lock.json',
        ROOT / 'docs/m1_m2_closeout_results_20261101.md',
        ROOT / 'docs/m1_m2_scope_agreement_20261031.md', ROOT / 'docs/m2_source_decimal_generation_protocol_20261101.md',
        RUNS / 'm2_compact_review_a_20261101_b/manifest.json', RUNS / 'm2_compact_review_b_20261101_a/manifest.json']
    for path in external:
        require(path.is_file(), 'required delivery missing: ' + str(path))
    write('handoff_manifest.json', {'created_at': datetime.now(timezone.utc).isoformat(),
        'status': 'M1_M2_TECHNICAL_HANDOFF_NO_GO_QUALITY', 'M1': 'M1_RETRIEVAL_CLOSED',
        'M2': 'TWO_CANDIDATES_MEASURED_CYCLE_CLOSED', 'selected_reference': 'A',
        'qa_count_per_candidate': 150, 'API_generation_complete': True, 'new_key_required': False,
        'quality_conclusion': 'NO_GO_M2_QUALITY', 'human_review_accepted': False,
        'HPG_Gold_human_review_pending': True, 'M3_M4_M5_executed': False, 'FPT_opened': False,
        'production_promoted': False, 'generator_sha256': sha(__file__),
        'artifact_pins': artifacts, 'external_pins': {str(p): sha(p) for p in external},
        'hash_design': 'Manifest stores hashes of separate outputs; never hashes itself.'})
    print(json.dumps({'status': 'M1_M2_TECHNICAL_HANDOFF_NO_GO_QUALITY', 'selected_reference': 'A',
        'qa_count_per_candidate': 150, 'handoff_manifest_sha256': sha(OUT / 'handoff_manifest.json')}))

if __name__ == '__main__':
    main()
