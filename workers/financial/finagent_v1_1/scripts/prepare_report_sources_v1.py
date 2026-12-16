"""Prepare canonical sources using the exact existing parser/upstream adapters."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]


def main():
    from finagent_onboarding.prepare import prepare_sources
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pdf', type=Path, required=True)
    parser.add_argument('--report-structure', type=Path)
    parser.add_argument('--expected-pdf-sha256')
    parser.add_argument('--expected-structure-sha256')
    parser.add_argument('--output-root', type=Path, default=ROOT / 'data/report_preparation')
    parser.add_argument('--run-parser', action='store_true', help='one explicit LandingAI request; may incur provider cost')
    args = parser.parse_args()
    secret = None
    if args.run_parser:
        import os
        from dotenv import dotenv_values
        secret = os.environ.get('LANDINGAI_API_KEY') or dotenv_values(ROOT.parent / 'finagent_final/.env').get('LANDINGAI_API_KEY')
    receipt = prepare_sources(args.pdf, project_root=ROOT.parent, output_root=args.output_root,
        report_structure=args.report_structure, expected_pdf_sha256=args.expected_pdf_sha256,
        expected_structure_sha256=args.expected_structure_sha256, run_parser=args.run_parser, secret=secret)
    print(json.dumps({key: receipt.get(key) for key in ('status', 'document_id', 'attempt', 'parser_calls', 'Gemini_calls')}, ensure_ascii=False))
    return 1 if receipt['status'].startswith('BLOCKED') else 0


if __name__ == '__main__':
    raise SystemExit(main())
