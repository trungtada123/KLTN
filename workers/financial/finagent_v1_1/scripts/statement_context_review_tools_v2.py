"""Reuse review tools on an explicitly registered full operational restart."""
import argparse
import importlib
from pathlib import Path
from types import FunctionType

from run_statement_context_eval_v2 import RUN_ROOT, check, file_hash, read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('build', 'verify', 'close'))
    args = parser.parse_args()
    output = RUN_ROOT / 'operational_restart_002'
    check(read(output / 'operational_addendum.json')['preregistration_sha256'] == file_hash(RUN_ROOT / 'preregistration.json'),
          'restart registration differs')
    name = {'build': 'build_statement_context_review_v2', 'verify': 'verify_statement_context_evidence_v2',
            'close': 'close_statement_context_v2'}[args.operation]
    module = importlib.import_module(name)
    main_fn = module.main
    clone = FunctionType(main_fn.__code__, {**main_fn.__globals__, 'RUN_ROOT': output}, main_fn.__name__,
                         main_fn.__defaults__, main_fn.__closure__)
    clone()


if __name__ == '__main__':
    main()
