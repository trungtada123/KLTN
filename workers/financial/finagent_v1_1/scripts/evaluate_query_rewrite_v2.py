"""Evaluate joint-locked query-rewrite retrieval only, with a source workbench.

Gold is not opened (or even hashed) until all six prediction files, traces,
rewrites and preparation/prediction hash chains have passed verification.
No retrieval, model/provider call, financial answer or old artifact is changed.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
from html import escape
import hashlib
import importlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT.parent
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]
DATASETS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
ARMS = ('control', 'original_plus_aux')


def require(condition, message):
    if not condition:
        raise ValueError('QUERY_REWRITE_EVALUATION: ' + message)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path, *, lines=False):
    text = Path(path).read_text(encoding='utf-8-sig')
    return [json.loads(line) for line in text.splitlines() if line.strip()] if lines else json.loads(text)


def _finite(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_finite(item) for item in value]
    return value


def write(path, value, *, lines=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8', newline='\n') as stream:
        if isinstance(value, str):
            stream.write(value + '\n')
        elif lines:
            for item in value:
                stream.write(json.dumps(_finite(item), ensure_ascii=False, allow_nan=False) + '\n')
        else:
            json.dump(_finite(value), stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')


def _inside(output, relative):
    target = Path(output) / relative
    require(not target.is_symlink() and not any(p.is_symlink() for p in target.parents), 'symlink refused')
    target = target.resolve()
    require(target.is_relative_to(output) and target != output, 'artifact path escapes execution')
    return target


def verify_artifacts(output, pins):
    require(isinstance(pins, dict) and bool(pins), 'artifact pins missing')
    for relative, expected in pins.items():
        path = _inside(output, relative)
        require(path.is_file() and sha(path) == expected, 'artifact hash drift: ' + relative)


def verify_joint_lock(output):
    """Return non-Gold data only after complete joint integrity verification."""
    from finagent_pilot.retrieval import resolve_path
    output = resolve_path(output, ROOT)
    require(not output.is_symlink(), 'symlink execution refused')
    require(not (output / 'evaluation').exists(), 'evaluation already exists')
    lock_path = output / 'prediction_lock.json'
    require(lock_path.is_file(), 'joint prediction lock missing; Gold remains closed')
    lock = read(lock_path)
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('Gold_reads_before_lock') == 0
            and lock.get('all150_before_Gold_evaluation') is True,
            'complete isolated joint lock required; Gold remains closed')
    require(lock.get('qa_count') == 150 and lock.get('arm_records') == 300,
            'joint lock must contain 150 questions and 300 arm records')
    require(lock.get('preregistration_sha256') == sha(output / 'preregistration.json')
            and lock.get('prepared_lock_sha256') == sha(output / 'prepared_lock.json'),
            'preparation/prediction hash chain drift')
    verify_artifacts(output, lock.get('artifact_pins'))
    pr = read(output / 'preregistration.json')
    prep_lock = read(output / 'prepared_lock.json')
    require(prep_lock.get('PREPARED_INPUTS_LOCKED') is True and prep_lock.get('qa_count') == 150,
            'prepared input lock invalid')
    verify_artifacts(output, prep_lock.get('artifact_pins'))
    prepared = read(output / 'prepared_questions.json')
    require(pr.get('dataset_order') == list(DATASETS) and set(prepared.get('datasets', {})) == set(DATASETS),
            'dataset identity/order drift')
    matrix = lock.get('predictions')
    require(isinstance(matrix, list) and len(matrix) == 6, 'six-arm prediction matrix required')
    keys = [(row.get('dataset'), row.get('arm')) for row in matrix]
    require(len(set(keys)) == 6 and set(keys) == {(d, a) for d in DATASETS for a in ARMS},
            'joint matrix duplicate or missing dataset/arm')
    predictions, traces, rewrites = {}, {}, {}
    for ds in DATASETS:
        questions = prepared['datasets'][ds]['questions']
        require(len(questions) == 50 and len({row['qa_id'] for row in questions}) == 50,
                '50 unique inference questions required')
        require(all(set(row) == {'qa_id', 'question'} and isinstance(row['question'], str) for row in questions),
                'question-only input schema drift')
        for q in questions:
            relative = f"rewrites/{ds}/{q['qa_id']}.json"
            require(relative in lock['artifact_pins'], 'rewrite missing from joint pins')
            record = read(_inside(output, relative))
            require(record.get('qa_id') == q['qa_id'] and record.get('question') == q['question'],
                    'rewrite question/order identity drift')
            rewrites[ds, q['qa_id']] = record
        for arm in ARMS:
            item = next(row for row in matrix if row['dataset'] == ds and row['arm'] == arm)
            relative = f'predictions/{ds}/{arm}/raw_top5.jsonl'
            require(item.get('path') == relative and item.get('sha256') == sha(_inside(output, relative)),
                    'matrix prediction path/hash drift')
            require(item.get('qa_count') == 50 and item.get('qa_ids') == [row['qa_id'] for row in questions],
                    'matrix QA/order drift')
            predicted = read(_inside(output, relative), lines=True)
            require([(row.get('qa_id'), row.get('question')) for row in predicted]
                    == [(row['qa_id'], row['question']) for row in questions], 'prediction questions/order drift')
            for row in predicted:
                results = row.get('results')
                require(isinstance(results, list) and len(results) == 5
                        and [r.get('rank') for r in results] == list(range(1, 6))
                        and len({r.get('chunk_id') for r in results}) == 5,
                        'five unique ordered chunks required')
            trace_relative = f'predictions/{ds}/{arm}/trace.jsonl'
            require(trace_relative in lock['artifact_pins'], 'trace missing from joint pins')
            trace_rows = read(_inside(output, trace_relative), lines=True)
            require([row.get('qa_id') for row in trace_rows] == [row['qa_id'] for row in questions],
                    'trace questions/order drift')
            predictions[ds, arm], traces[ds, arm] = predicted, trace_rows
    return output, pr, prepared, lock, predictions, traces, rewrites


def quality_gate(reports):
    by_key = {(row['dataset'], row['arm']): row for row in reports}
    delta = {ds: {metric: by_key[ds, 'original_plus_aux']['overall'][metric]
                          - by_key[ds, 'control']['overall'][metric]
                  for metric in ('CompleteCoverage@5', 'EvidenceRecall@5')} for ds in DATASETS}
    passed = delta['acb_dev2']['CompleteCoverage@5'] > 1e-12 and all(
        value >= -1e-12 for row in delta.values() for value in row.values())
    return {'status': 'PASS_CANONICAL_QUERY_REWRITE_RESEARCH_GATE_REVIEW_PENDING' if passed
            else 'FAIL_CANONICAL_QUERY_REWRITE_RESEARCH_GATE', 'canonical_gate_pass': passed,
            'deltas': delta, 'semantic_source_support_accepted': False,
            'rewrite_semantic_constraints_accepted': False, 'answer_accuracy_measured': False,
            'production_promoted': False}


def _workbench(paired, predictions, rewrites, out):
    lookup = {(ds, arm): {row['qa_id']: row for row in rows} for (ds, arm), rows in predictions.items()}
    cards = []
    for row in paired:
        ds, identity = row['dataset'], row['qa_id']
        rewrite = rewrites[ds, identity]
        validation = rewrite.get('validation', {})
        panels = []
        for arm in ARMS:
            results = lookup[ds, arm][identity]['results']
            chunks = ''.join('<details><summary>#' + str(item['rank']) + ' · '
                + escape(str(item['chunk_id'])) + ' · trang ' + escape(str(item.get('page')))
                + ' · ' + escape(str(item.get('table_id') or 'text')) + '</summary><pre>'
                + escape(str(item.get('content', ''))) + '</pre></details>' for item in results)
            panels.append('<div><h3>' + escape(arm) + '</h3><p>Complete@5: '
                + str(row[arm + '_complete5']) + ' · Evidence Recall@5: '
                + str(round(row[arm + '_recall5'], 4)) + '</p>' + chunks + '</div>')
        cards.append('<article data-dataset="' + escape(ds) + '" data-change="' + row['change']
            + '"><h2>' + escape(ds + ' / ' + identity) + ' <span>' + row['change'] + '</span></h2><p>'
            + escape(row['question']) + '</p><p><b>Query phụ:</b> '
            + escape(validation.get('auxiliary_query') or '(Không dùng query phụ)')
            + '</p><p><b>Validator:</b> ' + escape(str(validation.get('status')))
            + ' · ' + escape(', '.join(validation.get('reason_codes', [])))
            + '</p><div class="pair">' + ''.join(panels) + '</div></article>')
    html = '''<!doctype html><html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Query rewrite: 150 câu paired Top5</title>
<style>body{font:15px/1.6 system-ui,sans-serif;color:#1b334d;background:#f2f6fb;margin:0}main{max-width:1450px;margin:auto;padding:26px}h1{font-size:28px}h2{font-size:20px}.notice{background:#e7effc;border-left:4px solid #245da5;padding:15px}article{background:white;border:1px solid #d6e0ed;border-radius:10px;padding:20px;margin:18px 0}article[data-change=GAIN]{border-left:5px solid #24795e}article[data-change=LOSS]{border-left:5px solid #b7463c}h2 span{font-size:13px;color:#63788e}a{color:#195c9f}.pair{display:grid;grid-template-columns:1fr 1fr;gap:20px;min-width:0}.pair>div{min-width:0}details{border-top:1px solid #dee6ef;padding:10px 0}summary{cursor:pointer;overflow-wrap:anywhere}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px;background:#f6f8fb;padding:12px}select,input{font:inherit;padding:10px;border:1px solid #a2b4c7;border-radius:5px;max-width:100%}.filters{display:flex;gap:12px;flex-wrap:wrap}p{overflow-wrap:anywhere}@media(max-width:850px){.pair{grid-template-columns:1fr}main{padding:12px}}</style><main>
<h1>Original vs original + query phụ — đủ 150 DEV</h1><p class="notice">Đánh giá retrieval sau joint prediction lock. Đây là độ phủ bằng chứng canonical, không phải accuracy đáp án hoặc chứng nhận nguồn thay thế. Gain/loss cần kiểm nguồn và query; không tự promote pilot. HPG Gold human review pending; FPT chưa mở.</p>
<p><a href="summary.json">Summary</a> · <a href="paired_changes.jsonl">Paired changes</a> · <a href="loss_review_template.json">Các loss cần review</a></p>
<div class="filters"><select id="dataset"><option value="all">Cả ba tài liệu</option><option>sawaco_dev</option><option>acb_dev2</option><option>hpg_dev3</option></select><select id="change"><option value="all">Mọi thay đổi</option><option>GAIN</option><option>LOSS</option><option>UNCHANGED</option></select><input id="search" placeholder="ID hoặc câu hỏi"></div><p id="count"></p>
CARDS
</main><script>const cards=[...document.querySelectorAll('article')];function filter(){let n=0;const ds=document.getElementById('dataset').value,change=document.getElementById('change').value,text=document.getElementById('search').value.toLocaleLowerCase('vi');for(const c of cards){const show=(ds==='all'||ds===c.dataset.dataset)&&(change==='all'||change===c.dataset.change)&&c.textContent.toLocaleLowerCase('vi').includes(text);c.hidden=!show;if(show)n++}document.getElementById('count').textContent=n+' / 150 câu'}for(const id of ['dataset','change','search'])document.getElementById(id).addEventListener('input',filter);filter()</script></html>'''
    write(out / 'index.html', html.replace('CARDS', '\n'.join(cards)))


def dataset_path(value):
    """Dataset registration paths are relative to PROJECT, as originally frozen."""
    from finagent_pilot.retrieval import resolve_path
    return resolve_path(value, PROJECT)


def evaluate(output):
    from finagent_v11.frozen_reference_r5 import verify_frozen_package, _frozen_imports
    from finagent_pilot.retrieval import resolve_path
    from run_context_retrieval_experiment_v1 import adapt_gold_schema, metric_summary
    output, pr, prepared, lock, predictions, traces, rewrites = verify_joint_lock(output)
    evaluator_sha256 = sha(Path(__file__))
    for group in ('code_pins', 'input_pins'):
        require(isinstance(pr.get(group), dict) and bool(pr[group]), 'registered ' + group + ' missing')
        for name, expected in pr[group].items():
            require(sha(resolve_path(name, ROOT)) == expected, 'registered source/code drift: ' + name)
    frozen, pins = verify_frozen_package(PROJECT)
    require(pins == pr['frozen_package_pins'], 'frozen evaluator drift')
    dest = output / 'evaluation'
    dest.mkdir(exist_ok=False)
    write(dest / 'evaluation_started.json', {
        'created_at': datetime.now(timezone.utc).isoformat(),
        'source_prediction_lock_sha256': sha(output / 'prediction_lock.json'),
        'evaluator_sha256_before_Gold': evaluator_sha256,
        'joint_matrix_verified_before_Gold': True, 'Gold_content_reads_at_start': 0,
        'new_API_calls': 0, 'FPT_opened': False})
    reports, details, paired, gold_reads = [], [], [], []
    with _frozen_imports(frozen, pins):
        targets_fn = importlib.import_module('finagent.evaluation.gold_targets').make_gold_targets
        evaluator = importlib.import_module('finagent.evaluation.raw').evaluate_question
        canonical = importlib.import_module('finagent.evaluation.benchmark').canonical_gold_ids
        for ds in DATASETS:
            cfg = pr['dataset_configs'][ds]
            path = dataset_path(cfg['gold_path'])
            # First Gold access occurs only here, after verify_joint_lock.
            require(sha(path) == cfg['gold_sha256'], 'Gold target drift')
            gold = adapt_gold_schema(read(path, lines=True))
            gold_reads.append({'path': str(path), 'sha256': sha(path), 'after_full_joint_lock_verification': True})
            questions = prepared['datasets'][ds]['questions']
            require([(q['id'], q['question']) for q in gold]
                    == [(q['qa_id'], q['question']) for q in questions], 'Gold/inference question identity drift')
            tables = read(dataset_path(cfg['tables_path']))
            canonical(gold, read(dataset_path(cfg['registry_path']), lines=True))
            targets = {row['qa_id']: row for row in targets_fn(gold, tables['tables'] if isinstance(tables, dict) else tables)}
            index = {}
            for arm in ARMS:
                scored = [evaluator(arm, targets[row['qa_id']], row) for row in predictions[ds, arm]]
                index[arm] = {row['qa_id']: row for row in scored}
                details.extend({'dataset': ds, 'arm': arm, **row} for row in scored)
                reports.append({'dataset': ds, 'arm': arm, 'qa_count': 50,
                    'canonical_complete5_count': sum(row['CompleteCoverage@5'] == 1 for row in scored),
                    'overall': metric_summary(scored), 'by_category': [
                        {'category': category, 'qa_count': len(group), 'overall': metric_summary(group)}
                        for category in sorted({row['category'] for row in scored})
                        for group in [[row for row in scored if row['category'] == category]]]})
            for q in questions:
                a, b = index['control'][q['qa_id']], index['original_plus_aux'][q['qa_id']]
                paired.append({'dataset': ds, **q, 'category': a['category'],
                    'control_complete5': bool(a['CompleteCoverage@5']),
                    'original_plus_aux_complete5': bool(b['CompleteCoverage@5']),
                    'control_recall5': a['EvidenceRecall@5'], 'original_plus_aux_recall5': b['EvidenceRecall@5'],
                    'control_P1': a['P@1'], 'original_plus_aux_P1': b['P@1'],
                    'change': 'GAIN' if b['CompleteCoverage@5'] > a['CompleteCoverage@5']
                    else 'LOSS' if b['CompleteCoverage@5'] < a['CompleteCoverage@5'] else 'UNCHANGED'})
    statuses = Counter(row.get('validation', {}).get('status', 'MISSING') for row in rewrites.values())
    reason_counts = Counter(code for row in rewrites.values() for code in row.get('validation', {}).get('reason_codes', []))
    loss_rows = [row for row in paired if row['change'] == 'LOSS']
    write(dest / 'per_question.jsonl', details, lines=True)
    write(dest / 'paired_changes.jsonl', paired, lines=True)
    write(dest / 'loss_review_template.json', {'status': 'PENDING_SOURCE_AND_QUERY_REVIEW',
        'automatic_semantic_acceptance': False, 'losses': [{**row, 'review_status': 'UNREVIEWED',
        'alternative_source_sufficient': None, 'rewrite_semantic_preservation': None, 'notes': ''} for row in loss_rows]})
    gate = quality_gate(reports)
    summary = {'status': 'QUERY_REWRITE_RETRIEVAL_EVALUATED_NOT_ANSWER_ACCURACY',
        'reports': reports, 'gate': gate, 'paired_counts': dict(Counter(row['change'] for row in paired)),
        'paired_counts_by_document': {ds: dict(Counter(row['change'] for row in paired if row['dataset'] == ds)) for ds in DATASETS},
        'rewrite_validator_statuses': dict(statuses), 'rewrite_rejection_reasons': dict(reason_counts),
        'rewrite_semantic_review_pending_count': statuses.get('AUX_ACCEPTED', 0),
        'used_semantic_constraint_corruption_count': None,
        'source_review_pending_losses': len(loss_rows), 'Gold_reads_after_joint_lock': gold_reads,
        'source_prediction_lock_sha256': sha(output / 'prediction_lock.json'),
        'API_calls_during_evaluation': 0, 'new_answer_generation': False,
        'answer_accuracy_measured': False, 'HPG_human_Gold_pending': True,
        'semantic_input_sufficiency_all150': None, 'FPT_opened': False, 'active_pilot_modified': False}
    write(dest / 'summary.json', summary)
    _workbench(paired, predictions, rewrites, dest)
    # Predictions, including traces/rewrites, must still match after evaluation.
    verify_artifacts(output, lock['artifact_pins'])
    require(sha(Path(__file__)) == evaluator_sha256, 'evaluator changed while evaluating')
    artifacts = {p.relative_to(dest).as_posix(): sha(p) for p in sorted(dest.rglob('*')) if p.is_file()}
    write(dest / 'evaluation_lock.json', {'source_prediction_lock_sha256': sha(output / 'prediction_lock.json'),
        'evaluator_sha256': evaluator_sha256, 'evaluator_pin_captured_before_Gold': True,
        'artifact_pins': artifacts, 'no_self_reference': True})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = evaluate(args.output)
    print(json.dumps(_finite(result), ensure_ascii=False, allow_nan=False))


if __name__ == '__main__':
    main()
