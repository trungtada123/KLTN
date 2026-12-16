"""Check the Python feature offline, or explicitly issue one live question."""
import argparse
import json
from pathlib import Path
import sys

from .client import FinAgentClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle-root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--python', type=Path, default=Path(sys.executable))
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--document')
    parser.add_argument('--question')
    args = parser.parse_args()
    if args.live and not (args.document and args.question):
        parser.error('--live requires --document and --question')
    if not args.live and (args.document or args.question):
        parser.error('Use --live to submit a real question')
    with FinAgentClient(args.python, args.bundle_root, offline=not args.live) as client:
        if not args.live:
            out = {'status': client.status(), 'documents': client.documents(), 'offline': True}
        else:
            first = client.interpret(args.document, args.question)
            session = first.get('payload') or {}
            if first['http_status'] != 200 or session.get('action') != 'SEARCH':
                out = first
            else:
                response = client.answer(args.document, session['session_id'], session['revision'])
                body = response.get('payload') or {}
                result = body.get('result') or {}
                out = {'http_status': response['http_status'], 'interpretation': session,
                    'answer': {key: result.get(key) for key in ('status', 'answer_text',
                        'claims', 'citations', 'actual_model_version', 'requested_model',
                        'human_review_required')}, 'review': body.get('review')}
                if not result:
                    out['error_payload'] = body
        print(json.dumps(out, ensure_ascii=True, indent=2))


if __name__ == '__main__':
    main()
