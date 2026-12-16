"""Reuse source evidence tools after the new experiment is locked."""
import argparse
import importlib

import run_query_semantics_eval_v3 as run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('build', 'verify', 'close'))
    args = parser.parse_args()
    names = {'build': 'build_statement_context_review_v2', 'verify': 'verify_statement_context_evidence_v2',
             'close': 'close_query_semantics_v3'}
    module = importlib.import_module(names[args.operation])
    replacements = {name: getattr(run, name) for name in
                    ('CASES', 'EXPECTATIONS', 'PREREG', 'ROOT', 'RUN_ROOT', 'PREVIOUS', 'ARMS')}
    # Only post-lock review reads prior expectations; inference never opens
    # any file with this protected name. Keep the fresh author pack unchanged.
    def review_lines(path):
        rows = run.lines(path)
        if path == run.PREVIOUS / 'source_expectations.jsonl':
            rows += run.lines(run.c2.PREVIOUS / 'source_expectations.jsonl')
        return rows
    if args.operation == 'build':
        replacements['lines'] = review_lines
    fn = run.clone(module.main, replacements)
    fn()
    if args.operation == 'build':
        path = run.RUN_ROOT / 'review_workbench.html'
        text = path.read_text(encoding='utf8').replace('10 câu mới và 9 hồi quy', '8 câu mới và 11 ca hồi quy')
        text = text.replace('Đối chứng khôi phục ngữ cảnh kỳ và đơn vị', 'Đối chứng hiểu câu hỏi theo nguồn')
        path.write_text(text, encoding='utf8')


if __name__ == '__main__':
    main()
