"""Check a fixed BGE snapshot; network download requires --download.

This helper is not invoked at import time and never reads a Gemini secret.
Use the dedicated Python 3.11 worker environment described by the guide.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

MODEL_NAME = 'BAAI/bge-m3'
MODEL_REVISION = '5617a9f61b028005a4858fdac845db406aefb181'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache-dir', required=True,
        help='Hugging Face cache directory; also set SENTENCE_TRANSFORMERS_HOME or HF_HUB_CACHE to it.')
    parser.add_argument('--download', action='store_true',
        help='Allow network download of the pinned snapshot. Default is offline check only.')
    args = parser.parse_args(argv)
    cache = Path(args.cache_dir).expanduser().resolve()
    from huggingface_hub import snapshot_download
    try:
        snapshot = snapshot_download(repo_id=MODEL_NAME, revision=MODEL_REVISION,
            cache_dir=str(cache), local_files_only=not args.download)
    except Exception as error:
        # Provider/library error text can include machine-specific configuration;
        # print the type only and do not inspect tokens or environment secrets.
        print(json.dumps({'status': 'MODEL_SNAPSHOT_UNAVAILABLE',
            'model_name': MODEL_NAME, 'revision': MODEL_REVISION,
            'download_allowed': args.download, 'error_type': type(error).__name__}))
        return 1
    print(json.dumps({'status': 'PINNED_SNAPSHOT_AVAILABLE',
        'model_name': MODEL_NAME, 'revision': MODEL_REVISION,
        'snapshot_path': str(Path(snapshot).resolve()), 'cache_dir': str(cache),
        'download_allowed': args.download,
        'set_before_worker_start': {'HF_HUB_CACHE': str(cache)},
        'model_load_or_financial_quality_verified': False}, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
