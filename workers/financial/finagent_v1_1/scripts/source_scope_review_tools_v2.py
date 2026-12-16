"""Post-lock reviews for a deterministic selector intervention, never new LLM QA."""
import argparse
from copy import deepcopy
import importlib

import replay_source_scope_postprocess_v2 as replay
import run_source_catalog_eval_v5 as c5


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('build', 'verify', 'close'))
    args = parser.parse_args()
    replay.verify_registration()
    cases = {row['case_id']: row for group in c5.load_cases().values() for row in group}
    target = replay.RUN_ROOT
    replacements = {'ROOT': c5.ROOT, 'RUN_ROOT': target, 'PREREG': replay.PREREG,
        'CASES': c5.CASES, 'EXPECTATIONS': c5.EXPECTATIONS, 'PREVIOUS': c5.PREVIOUS,
        'ARMS': c5.ARMS, 'load_cases': c5.load_cases,
        'verify_registration': lambda _: replay.verify_registration()}

    def review_lines(path):
        rows = c5.lines(path)
        if path == c5.PREVIOUS / 'source_expectations.jsonl':
            seen = {row['case_id'] for row in rows}
            for prior in (c5.c4.PREVIOUS / 'source_expectations.jsonl',
                          c5.ROOT / 'runs/statement_context_20261103_b/source_expectations.jsonl',
                          c5.ROOT / 'runs/statement_integrated_20261103_a/source_expectations.jsonl'):
                rows += [row for row in c5.lines(prior) if row['case_id'] not in seen]
                seen = {row['case_id'] for row in rows}
        if path == target / 'live_attempt_001/paired_outcomes.jsonl':
            rows = deepcopy(rows)
            for row in rows:
                for entry in row['arms'].values():
                    entry.setdefault('document_id', cases[row['case_id']]['document_id'])
                    entry.setdefault('question', cases[row['case_id']]['question'])
        return rows

    if args.operation == 'build':
        module = importlib.import_module('build_statement_context_review_v2')
        c5.clone(module.main, {**replacements, 'lines': review_lines})()
        page = target / 'review_workbench.html'
        text = page.read_text(encoding='utf8').replace('10 câu mới và 9 hồi quy', '9 câu mới và 25 ca hồi quy')
        text = text.replace('Đối chứng khôi phục ngữ cảnh kỳ và đơn vị',
                            'Cùng proposals C5: kiểm riêng sửa phạm vi nguồn ở bước trả lời')
        text = text.replace('<h1>', '<p><strong>OFFLINE DETERMINISTIC INTERVENTION: '
            'dùng nguyên proposals/input đã khóa của C5, không phải lần sinh LLM mới. '
            'Nguồn mở từ snapshot input C5 bất biến; gate C5 vẫn giữ nguyên.</strong></p><h1>', 1)
        page.write_text(text, encoding='utf8')
    elif args.operation == 'verify':
        module = importlib.import_module('verify_source_catalog_evidence_v5')
        c5.clone(module.main, replacements)()
    else:
        original_gate_path = c5.RUN_ROOT / 'gate_review.json'
        original_gate = c5.read(original_gate_path)
        c5.check(original_gate['outcomes_sha256'] == c5.file_hash(
            c5.RUN_ROOT / 'live_attempt_001/paired_outcomes.jsonl'), 'original C5 review gate is not closed')
        original_controls = {row['case_id']: row['arms']['v10_control']
                             for row in original_gate['records']}

        def write_decision(path, value):
            if path == target / 'gate_review.json':
                for row in value['records']:
                    c5.check(row['arms']['v10_control'] == original_controls[row['case_id']],
                             'identical control input/output must retain its locked C5 review')
                value = {**value, 'status': 'LOCKED_DETERMINISTIC_SOURCE_SCOPE_REVIEW_COMPLETE',
                    'experiment_mode': replay.MODE, 'new_generation_accuracy_claim': False,
                    'C5_original_gate_sha256': c5.file_hash(original_gate_path),
                    'C5_original_gate_unchanged': True, 'provider_generations': 0,
                    'actual_fresh_app_validation_still_required': value['gate'] == 'PASS',
                    'decision': ('ELIGIBLE_FOR_FRESH_APP_VALIDATION' if value['gate'] == 'PASS' else 'KEEP_V10')}
            c5.exclusive(path, value)

        module = importlib.import_module('close_source_catalog_v5')
        c5.clone(module.main, {**replacements, 'exclusive': write_decision})()


if __name__ == '__main__':
    main()
