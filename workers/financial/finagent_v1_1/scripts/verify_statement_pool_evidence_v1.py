"""Verify projected sources survive canonical citation preparation; no inference."""
from copy import deepcopy
import json
import sys

from probe_statement_pool_lane_v1 import boundary
from run_primary_scope_live_v1 import (OLD, ROOT, RUN, V10_SOURCE, check, exclusive,
                                       file_hash, loaded_input, read, records)
from finagent_pilot.retrieval import SourceDocument
from finagent_primary_scope import refine_answer
from citation_contract_v1 import prepare_citation_input
from run_source_id_decimal_v1 import source_contexts
from source_id_contract_v1 import parse_id_answer, validate_prepared_input


def main():
    sys.addaudithook(boundary)
    path = RUN / 'acb_statement_catalog_probe_r1.json'
    probe = read(path)
    check(probe['target_top5_after'] == 4 and probe['other_top5_changed'] == 0, 'projection is not eligible')
    archives = records(OLD)
    d = SourceDocument(ROOT, 'acb_dev2')
    check(d.catalog_identity == probe['catalogs']['acb_dev2'], 'catalog changed after probe')
    chunks = {chunk['chunk_id']: chunk for chunk in d.chunks}
    outcomes = []
    for row in probe['records']:
        if row['target_present_after'] is not True:
            continue
        case, turn = row['case_id'].split('_t')
        entry = archives[(case, int(turn))]
        _, req = loaded_input(entry, V10_SOURCE)
        check(row['baseline_top5'] == req['retrieval_trace']['top5_ids'], 'fixed Top5 drift')
        selection = row['supplemental_match']
        new_chunk = chunks[selection['chunk_id']]
        hits = [*deepcopy(req['top5'][:4]), {**new_chunk, 'rank': 5, 'score': None,
                'score_type': 'OFFLINE_CATALOG_WITNESS_NOT_RAW_RRF'}]
        check([h['chunk_id'] for h in hits] == row['projected_top5'], 'projection order drift')
        q = {'qa_id': row['case_id'], 'question': req['question']}
        prepared = prepare_citation_input(q, hits, d.context_proofs, d.registry, d.manifest)
        prepared['source_context_states'] = source_contexts(prepared, d.index)
        validate_prepared_input(prepared)
        for day, cell in selection['period_cells'].items():
            sid = cell['source_id']
            item = prepared['source_catalog'][sid]
            proof = prepared['source_context_states'][sid]['period']
            check(selection['chunk_id'] in item['origin_chunk_ids'] and proof['status'] == 'VERIFIED'
                  and proof['value']['period_end'] == day, 'projected citation lost exact cell or period')
        question = entry[1]['question']
        context = entry[1]['answer']['payload']['query_context']
        confirmations = tuple(r['value'] for r in context['clarifications'] if r['confirmed'] is True)
        baseline = parse_id_answer({'status': 'ABSTAIN', 'claims': []}, prepared)
        result, decision = refine_answer(prepared, baseline, question, confirmed=confirmations,
                                         resolved_question=req['question'], parse=parse_id_answer)
        outcomes.append({'case_id': row['case_id'], 'catalog_cells': {k: c['source_id']
                         for k, c in selection['period_cells'].items()}, 'context_sha256': prepared['context_sha256'],
                         'source_catalog_sha256': prepared['source_catalog_sha256'], 'synthetic_abstention_projection': {
                         'answer_text': result['answer_text'], 'answer_status': result['status'], 'decision': decision}})
    check(len(outcomes) == 4, 'wrong verification cohort')
    receipt = {'status': 'CITATION_INPUT_VERIFIED_OFFLINE', 'probe_sha256': file_hash(path), 'records': outcomes,
               'provider_calls': 0, 'Gold_reads': 0, 'FPT_reads': 0, 'live_answer_accuracy_measured': False}
    output = RUN / 'acb_statement_catalog_citation_receipt.json'
    exclusive(output, receipt)
    print(json.dumps({'status': receipt['status'], 'verified_inputs': len(outcomes),
                      'answer_projection_actions': {r['case_id']: r['synthetic_abstention_projection']['decision']['action']
                                                    for r in outcomes}}))


if __name__ == '__main__':
    main()
