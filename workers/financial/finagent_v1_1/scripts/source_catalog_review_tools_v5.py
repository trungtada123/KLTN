"""Source/semantic review adapters for C5, usable only after output lock."""
import argparse
import importlib
from copy import deepcopy
import run_source_catalog_eval_v5 as run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('build', 'verify', 'close'))
    args = parser.parse_args()
    modules = {'build': 'build_statement_context_review_v2',
               'verify': 'verify_source_catalog_evidence_v5', 'close': 'close_source_catalog_v5'}
    module = importlib.import_module(modules[args.operation])
    replacements = {name: getattr(run, name) for name in
                    ('CASES', 'EXPECTATIONS', 'PREREG', 'ROOT', 'RUN_ROOT', 'PREVIOUS', 'ARMS')}
    cases = {row['case_id']: row for group in run.load_cases().values() for row in group}

    def review_lines(path):
        rows = run.lines(path)
        if path == run.PREVIOUS / 'source_expectations.jsonl':
            seen = {row['case_id'] for row in rows}
            for prior in (run.c4.PREVIOUS / 'source_expectations.jsonl',
                          run.ROOT / 'runs/statement_context_20261103_b/source_expectations.jsonl',
                          run.ROOT / 'runs/statement_integrated_20261103_a/source_expectations.jsonl'):
                rows += [row for row in run.lines(prior) if row['case_id'] not in seen]
                seen = {row['case_id'] for row in rows}
        if path == run.RUN_ROOT / 'live_attempt_001/paired_outcomes.jsonl':
            # Unrun arms have no model metadata. Only add the sealed case's
            # identity for presentation; do not manufacture an answer/source.
            rows = deepcopy(rows)
            for row in rows:
                for entry in row['arms'].values():
                    entry.setdefault('document_id', cases[row['case_id']]['document_id'])
                    entry.setdefault('question', cases[row['case_id']]['question'])
        return rows

    if args.operation == 'build':
        replacements['lines'] = review_lines
    run.clone(module.main, replacements)()
    if args.operation == 'build':
        path = run.RUN_ROOT / 'review_workbench.html'
        text = path.read_text(encoding='utf8').replace('10 câu mới và 9 hồi quy', '9 câu mới và 25 ca hồi quy')
        text = text.replace('Đối chứng khôi phục ngữ cảnh kỳ và đơn vị',
                            'Đối chứng phạm vi bảng và citation từ nguồn đầu vào')
        path.write_text(text, encoding='utf8')


if __name__ == '__main__':
    main()
