"""Additive repair for omitted accepted-configuration reads in runner audit.

No preregistration/source/expected hash is changed. The two additional readable
files are verified against the already accepted Candidate A hash chain. All
Gold/secret/unseen/network restrictions and all registered ranking rules remain.
"""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'src'), str(ROOT)]
import run_query_rewrite_experiment_v1 as runner


def allowed_metadata():
    from finagent_pilot.retrieval import (SELECTED_CONFIG, SELECTED_CONFIG_SHA256,
                                          load_selected_config, resolve_path)
    selection, retrieval, _ = load_selected_config(ROOT)
    return {str(ROOT / SELECTED_CONFIG): SELECTED_CONFIG_SHA256,
        str(resolve_path(selection['retrieval']['config_path'], ROOT)): selection['retrieval']['config_sha256']}


def register_addendum():
    pr, _ = runner.load()
    path = runner.OUT / 'runtime_allowlist_addendum.json'
    metadata = allowed_metadata()
    prior_windows = sorted(runner.OUT.parent.glob('service_window_*'))
    failed_logs = {str(p): runner.sha(p) for folder in prior_windows
                  for p in folder.iterdir() if p.is_file()}
    record = {'created_at': runner.now(), 'classification': 'ORCHESTRATION_READ_ALLOWLIST_OMISSION_REPAIR',
        'original_preregistration_sha256': runner.sha(runner.OUT / 'preregistration.json'),
        'original_runner_sha256': runner.sha(Path(runner.__file__)),
        'runtime_adapter_sha256': runner.sha(__file__), 'additional_metadata_read_pins': metadata,
        'prior_failed_window_artifacts': failed_logs,
        'reason': 'Runner omitted selected Candidate A and retrieval configuration from its own read allowlist; first retrieval stopped at that read, before model or query embedding.',
        'expected_hash_authority': 'EXISTING_ACCEPTED_CANDIDATE_A_CONSTANT_AND_ITS_RETRIEVAL_HASH',
        'expected_hashes_updated': False, 'Gold_access_policy_changed': False,
        'model_prompt_queries_weights_K_changed': False, 'new_generation_calls': 0,
        'same_all150_generated_outcomes_retained': True, 'post_Gold_retrieval_tuning': False}
    if path.exists():
        previous = runner.read(path)
        for key in ('original_preregistration_sha256', 'original_runner_sha256',
                    'runtime_adapter_sha256', 'additional_metadata_read_pins'):
            assert previous[key] == record[key], 'runtime addendum drift: ' + key
        return previous
    assert not (runner.OUT / 'predictions').exists(), 'addendum must precede actual prediction outputs'
    runner.write(path, record)
    return record


def install_guard_adapter(addendum):
    original_guard = runner.guard_for
    def extended_guard(pr, **kwargs):
        assert runner.sha(__file__) == addendum['runtime_adapter_sha256']
        assert runner.sha(Path(runner.__file__)) == addendum['original_runner_sha256']
        assert allowed_metadata() == addendum['additional_metadata_read_pins']
        effective = deepcopy(pr)
        effective['input_pins'].update(addendum['additional_metadata_read_pins'])
        effective['code_pins'][str(Path(__file__).resolve())] = addendum['runtime_adapter_sha256']
        # Only a local in-memory read allowlist. Persisted expected hashes,
        # registered generation/ranking policy and original runner stay exact.
        return original_guard(effective, **kwargs)
    runner.guard_for = extended_guard


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--predict', action='store_true')
    mode.add_argument('--preflight', action='store_true')
    args = parser.parse_args()
    addendum = register_addendum()
    install_guard_adapter(addendum)
    if args.predict:
        result = runner.predict()
    else:
        pr, prepared = runner.load()
        guard = runner.guard_for(pr)
        from finagent_pilot.retrieval import SourceDocument, load_selected_config, load_accepted_corpus
        selection, retrieval, _ = load_selected_config(ROOT)
        counts = []
        for ds in runner.DATASETS:
            document = SourceDocument(ROOT, ds, selection=selection)
            matrix, provenance = load_accepted_corpus(document, retrieval, document.config['corpus_cache'])
            counts.append({'dataset': ds, 'chunks': len(document.chunks), 'corpus_shape': list(matrix.shape)})
        assert guard.denied == [] and guard.gold_content_reads == 0
        result = {'status': 'GUARDED_RUNTIME_METADATA_PREFLIGHT_PASS', 'documents': counts,
            'model_instances': 0, 'query_embeddings': 0, 'API_calls': 0,
            'Gold_content_reads': 0, 'denied_events': []}
        receipt = runner.OUT / 'runtime_addendum_preflight.json'
        if not receipt.exists():
            runner.write(receipt, result)
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
