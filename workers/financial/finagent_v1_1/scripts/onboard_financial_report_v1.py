"""Import source-only parser/chunking outputs without running inference."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]
sys.dont_write_bytecode = True


def main():
    from finagent_onboarding.bundle import inspect_pdf, onboard_bundle
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pdf', type=Path, required=True)
    parser.add_argument('--chunks', type=Path)
    parser.add_argument('--registry', type=Path)
    parser.add_argument('--tables', type=Path)
    parser.add_argument('--document-manifest', type=Path)
    parser.add_argument('--expected-hashes', type=Path)
    parser.add_argument('--display-name')
    parser.add_argument('--catalog-root', type=Path, default=ROOT / 'data/report_catalog')
    args = parser.parse_args()
    supplied = [args.chunks, args.registry, args.tables, args.document_manifest]
    if not any(supplied):
        report = {**inspect_pdf(args.pdf), 'status': 'PARSER_REQUIRED',
            'next_step': 'prepare_report_sources_v1.py --pdf <path> --report-structure <saved parser JSON>',
            'raw_pdf_parsed': False, 'Gemini_calls': 0, 'production_approved': False}
    else:
        if not all(supplied):
            parser.error('Supply all four canonical source artifacts together')
        pins = json.loads(args.expected_hashes.read_text(encoding='utf8')) if args.expected_hashes else None
        report = onboard_bundle(args.pdf, chunks_path=args.chunks, registry_path=args.registry,
            tables_path=args.tables, document_manifest_path=args.document_manifest,
            catalog_root=args.catalog_root, display_name=args.display_name, expected_hashes=pins)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
