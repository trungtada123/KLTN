"""Real three-document smoke with old-workspace reads forbidden; no ML or API."""
import argparse
import hashlib
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle-root', type=Path, required=True)
    parser.add_argument('--receipt', type=Path)
    parser.add_argument('--with-client', action='store_true')
    args = parser.parse_args()
    bundle = args.bundle_root.resolve()
    blocked, reads = [], []
    old = ('d:/experiments/finagent_v1_1/', 'd:/experiments/finagent_final/',
        'd:/experiments/heldout_acb_2025_h1/', 'd:/experiments/landingai_parser/',
        '/mnt/d/experiments/finagent_v1_1/', '/mnt/d/experiments/finagent_final/')

    def audit(event, values):
        if event != 'open' or not values or not isinstance(values[0], (str, bytes)):
            return
        value = values[0].decode() if isinstance(values[0], bytes) else values[0]
        path = Path(value).resolve()
        if path.is_relative_to(bundle):
            reads.append(str(path.relative_to(bundle)))
            return
        normalized = str(path).replace('\\', '/').casefold()
        if normalized.startswith(old):
            blocked.append(normalized)
            raise RuntimeError('ORIGINAL_WORKSPACE_READ_BLOCKED')

    sys.addaudithook(audit)
    sys.path.insert(0, str(bundle))
    from integration.finagent_feature import create_feature
    from integration.client import FinAgentClient
    with create_feature(bundle, offline=True, warmup=False) as feature:
        from finagent_pilot.retrieval import load_accepted_corpus
        from finagent_v11.hybrid import verify_frozen_exports
        _, frozen_pins = verify_frozen_exports(feature.root.parent)
        corpus_counts = {}
        listing = feature.documents()
        assert listing['http_status'] == 200, listing
        identities = {doc['document_id'] for doc in listing['payload']['documents']}
        assert identities == {'sawaco_dev', 'acb_dev2', 'hpg_dev3'}
        for doc in sorted(identities):
            pdf = feature.pdf_info(doc)
            assert pdf['http_status'] == 200
            path = Path(pdf['payload']['path']).resolve()
            assert path.is_relative_to(bundle)
            assert hashlib.sha256(path.read_bytes()).hexdigest() == pdf['payload']['sha256']
            engine = feature.engines[doc]
            matrix, proof = load_accepted_corpus(engine.document, engine.retrieval_config,
                engine.document.config['corpus_cache'])
            assert matrix.shape[1] == 1024 and proof['query_embeddings_reused'] is False
            corpus_counts[doc] = matrix.shape[0]
        geometry = feature.page_geometry('acb_dev2', 79)
        assert geometry['http_status'] == 200, geometry
        image = feature.page_image('acb_dev2', 79)
        assert image['http_status'] == 200, image
        import base64
        assert base64.b64decode(image['payload']['base64']).startswith(b'\x89PNG\r\n\x1a\n')
        assert feature.pdf_info('not_registered')['http_status'] == 404
        assert feature.provider.status()['calls_total'] == 0
        assert not blocked
        receipt = {'status': 'PASS_RELOCATED_SOURCE_AND_PYTHON_FEATURE',
            'python': sys.version.split()[0], 'offline_metadata_validation_only': True,
            'documents': sorted(identities), 'registered_pdfs_hash_verified': 3,
            'frozen_v1_export_pins_verified': len(frozen_pins),
            'verified_corpus_vector_counts': corpus_counts,
            'page_image_and_geometry_verified': {'document_id': 'acb_dev2', 'page': 79},
            'source_code_paths_opened_in_bundle': len(set(reads)),
            'original_workspace_read_attempts': blocked, 'provider_calls': 0,
            'BGE_loaded': False, 'financial_accuracy_remeasured': False}
    if args.with_client:
        with FinAgentClient(sys.executable, bundle, offline=True) as client:
            assert client.ready['http_server_started'] is False
            reply = client.documents()
            assert reply['http_status'] == 200
            assert {row['document_id'] for row in reply['payload']['documents']} == identities
            assert client.status()['payload']['provider']['calls_total'] == 0
        receipt['real_subprocess_client_verified_offline'] = True
    if args.receipt:
        args.receipt.write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf8')
    print(json.dumps(receipt))


if __name__ == '__main__':
    main()
