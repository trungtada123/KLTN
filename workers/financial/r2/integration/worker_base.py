"""Persistent Python research worker. stdout is bounded JSONL protocol only."""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import re
import sys

PROTOCOL_VERSION = 1
MAX_FRAME_BYTES = 16 * 1024 * 1024
ALLOWED_METHODS = frozenset({
    'interpret_explicit', 'interpret', 'resolve', 'answer', 'search', 'highlight', 'review',
    'review_event', 'documents', 'status', 'pdf_info', 'page_image',
    'page_geometry', 'close',
})
_IDENTITY = re.compile(r'^[a-f0-9]{32}$')


def safe_error(error):
    name = type(error).__name__
    return name if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,100}', name) else 'WorkerError'


def emit(protocol, value):
    frame = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf8')
    if len(frame) > MAX_FRAME_BYTES:
        raise ValueError('FRAME_LIMIT')
    protocol.write(frame + b'\n')
    protocol.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle-root', type=Path, required=True)
    parser.add_argument('--runtime-dir', type=Path)
    parser.add_argument('--actor', choices=('analyst', 'reviewer'), default='analyst')
    parser.add_argument('--offline', action='store_true')
    args = parser.parse_args()
    protocol = sys.stdout.buffer
    # Also cover scientific background threads between calls, when no context
    # manager is active. Only emit() retains the original protocol stream.
    sys.stdout = sys.stderr
    feature = None
    try:
        # Keep the original stream privately for protocol frames. Scientific
        # imports, tokenizer/model progress and SDK output must never mix in it.
        with redirect_stdout(sys.stderr):
            root = args.bundle_root.resolve()
            sys.path.insert(0, str(root))
            from integration.finagent_feature import create_feature
            feature = create_feature(root, gemini_api_key=os.environ.get('GEMINI_API_KEY'),
                runtime_dir=args.runtime_dir, actor=args.actor,
                warmup=not args.offline, offline=args.offline)
            methods = set(feature.methods()) & ALLOWED_METHODS
            ready = {'methods': sorted(methods), 'offline': args.offline,
                     'http_server_started': False}
        emit(protocol, {'event': 'ready', 'protocol_version': PROTOCOL_VERSION, 'payload': ready})
        while True:
            line = sys.stdin.buffer.readline(MAX_FRAME_BYTES + 2)
            if not line:
                break
            request_id = None
            try:
                if len(line) > MAX_FRAME_BYTES + 1 or not line.endswith(b'\n'):
                    raise ValueError('REQUEST_FRAME_LIMIT')
                packet = json.loads(line)
                if (not isinstance(packet, dict) or set(packet) != {'id', 'method', 'params'}
                        or not isinstance(packet['id'], str) or not _IDENTITY.fullmatch(packet['id'])
                        or not isinstance(packet['method'], str)
                        or packet['method'] not in methods
                        or not isinstance(packet['params'], dict)):
                    raise ValueError('INVALID_REQUEST')
                request_id = packet['id']
                method = packet['method']
                with redirect_stdout(sys.stderr):
                    value = getattr(feature, method)(**packet['params'])
                emit(protocol, {'id': request_id, 'ok': True, 'result': value})
                if method == 'close':
                    feature = None
                    break
            except Exception as error:
                emit(protocol, {'id': request_id, 'ok': False, 'error_type': safe_error(error)})
    except Exception as error:
        try:
            emit(protocol, {'event': 'startup_error', 'protocol_version': PROTOCOL_VERSION,
                            'error_type': safe_error(error)})
        except Exception:
            pass
        return 2
    finally:
        if feature is not None:
            try:
                with redirect_stdout(sys.stderr):
                    feature.close()
            except Exception:
                pass
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
