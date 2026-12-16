"""Post-lock source and semantic review utilities for the sealed C4 pair."""
import argparse
import importlib

import run_source_catalog_eval_v4 as run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('build', 'verify', 'close'))
    args = parser.parse_args()
    names = {'build': 'build_statement_context_review_v2', 'verify': 'verify_statement_context_evidence_v2',
             'close': 'close_source_catalog_v4'}
    module = importlib.import_module(names[args.operation])
    replacements = {name: getattr(run, name) for name in
                    ('CASES', 'EXPECTATIONS', 'PREREG', 'ROOT', 'RUN_ROOT', 'PREVIOUS', 'ARMS')}

    def review_lines(path):
        rows = run.lines(path)
        if path == run.PREVIOUS / 'source_expectations.jsonl':
            seen = {x['case_id'] for x in rows}
            for earlier in (run.ROOT / 'runs/statement_context_20261103_b/source_expectations.jsonl',
                            run.ROOT / 'runs/statement_integrated_20261103_a/source_expectations.jsonl'):
                rows += [x for x in run.lines(earlier) if x['case_id'] not in seen]
                seen = {x['case_id'] for x in rows}
        return rows

    if args.operation == 'build':
        replacements['lines'] = review_lines
    run.clone(module.main, replacements)()
    if args.operation == 'build':
        path = run.RUN_ROOT / 'review_workbench.html'
        text = path.read_text(encoding='utf8').replace('10 câu mới và 9 hồi quy', '6 câu mới và 19 ca hồi quy')
        text = text.replace('Đối chứng khôi phục ngữ cảnh kỳ và đơn vị', 'Đối chứng catalog bảng và ngữ nghĩa số dư')
        path.write_text(text, encoding='utf8')


if __name__ == '__main__':
    main()
