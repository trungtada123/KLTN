"""After-lock table coverage scoring; no answer scoring and no provider."""

import json

from finagent_pilot.retrieval import file_hash, resolve_path
from run_statement_fresh_search_v1 import ROOT, RUN, OUT, write, require


EXPECTED_SHA = '62600abdaa97a1eb7b48ad9a459ff58423812e526520f4b32ba748116791b5b3'


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding='utf8').splitlines()]


def main():
    lock_path = OUT / 'predictions_lock.json'
    lock = json.loads(lock_path.read_text(encoding='utf8'))
    path = OUT / 'outcomes.jsonl'
    require(lock['outcomes_sha256'] == file_hash(path)
            and lock['preregistration_sha256'] == file_hash(OUT / 'preregistration.json'), 'search lock drift')
    review_path = RUN / 'source_expectations.jsonl'
    require(file_hash(review_path) == EXPECTED_SHA, 'source expectation drift')
    expectations = {e['case_id']: e for e in rows(review_path)}
    manifest = json.loads((ROOT / 'configs/pilot_source_manifest.json').read_text(encoding='utf8'))
    registries, summaries = {}, []
    for row in rows(path):
        expected = expectations[row['case_id']]
        result = {'case_id': row['case_id'], 'status': row['status'], 'kind': expected['kind']}
        if row['status'] != 'COMPLETE':
            result['http_status'] = row.get('http_status')
        else:
            ids = expected.get('required_numeric_citation_ids', [])
            doc = row['document_id']
            if doc not in registries:
                config = manifest['documents'][doc]
                pins = {resolve_path(k, ROOT): h for k, h in config['input_pins'].items()}
                source, chunks = (resolve_path(config[k], ROOT) for k in ('registry_path', 'chunks_path'))
                require(file_hash(source) == pins[source] and file_hash(chunks) == pins[chunks], 'registered C1/registry drift')
                by_id = {r['source_unit_id']: r for r in rows(source)}
                table_to_chunk = {(r.get('table_id') or r.get('block_id')): r['chunk_id'] for r in rows(chunks)
                                  if r['source_type'] == 'table'}
                registries[doc] = by_id, table_to_chunk
            by_id, table_to_chunk = registries[doc]
            target = sorted({table_to_chunk[by_id[sid]['table']['table_id']] for sid in ids})
            result.update(required_tables=target, required_numeric_source_ids=ids,
                          baseline_has_required_tables=set(target).issubset(row['baseline_top5']) if target else None,
                          candidate_has_required_tables=set(target).issubset(row['candidate_top5']) if target else None,
                          added=row['lane']['added_chunk_id'], lane_reason=row['lane']['reason'])
        summaries.append(result)
    paired = [r for r in summaries if r.get('required_tables')]
    receipt = {'status': 'POSTLOCK_REGISTERED_TABLE_COVERAGE_ONLY', 'outcomes_sha256': file_hash(path),
               'expectations_sha256': EXPECTED_SHA, 'numeric_eligible_completed': len(paired),
               'v10_top5_all_required_tables': sum(r['baseline_has_required_tables'] for r in paired),
               'candidate_top5_all_required_tables': sum(r['candidate_has_required_tables'] for r in paired),
               'records': summaries, 'answer_accuracy_measured': False}
    write(OUT / 'source_review.json', receipt)
    print(json.dumps({k: v for k, v in receipt.items() if k != 'records'}))


if __name__ == '__main__':
    main()
