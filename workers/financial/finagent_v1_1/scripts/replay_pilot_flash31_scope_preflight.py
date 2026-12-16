"""Reprocess three sealed real 3.1 replies through the new backend, without API."""
from copy import deepcopy
import json
from pathlib import Path

import probe_pilot_real_payloads_20261105 as archived
from finagent_pilot_flash31_runtime.engine import parse_source_answer
from finagent_pilot_sourceaware.request_scope import ANSWER_SCOPE

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / 'runs/pilot_flash31_scope_preflight_20261105_a'
RAW = ROOT / 'runs/pilot_flash31_real_preflight_20261105_a'
MODEL = 'gemini-3.1-flash-lite'


def main():
    archived.require(not RUN.exists(), 'Scope replay already exists')
    transport = archived.read(RAW / 'transport_receipt.json')
    archived.require(transport['model'] == MODEL and transport['http_statuses'] == [200, 200, 200],
                     'Archived real 3.1 requests not successful')
    expectations = {
        'SRC_E_SAW_03': ({'table_cell-934', 'table_cell-935'}, 'CORRECT_SUPPORTED'),
        'A02_FX_SUBTOTAL': ({'table_cell-3583'}, 'CORRECT_SUPPORTED'),
        'SRC_E_HPG_03': ({'text-155', 'c1_p026_text_004'}, 'LIMITATION_SUPPORTED'),
    }
    results = []
    artifacts = {}
    for meta, body, prepared in archived.prepare():
        case_id = meta['case_id']
        raw_path = RAW / (case_id + '_result.json')
        request_path = RAW / (case_id + '_request.json')
        raw = archived.read(raw_path)
        archived.require(raw['http_status'] == 200 and raw['actual_model_version'] == MODEL
            and raw['citation_contract_valid'] is True
            and archived.canonical_hash(archived.read(request_path)) == meta['request_body_sha256'],
            'Raw 3.1 request/reply drift: ' + case_id)
        archived.require(raw['answer_status'] == 'ANSWER_DRAFT', 'Unexpected archived answer status')
        # The probe retained validated claims, not the byte-for-byte wire JSON.
        # Reconstruct the equivalent ANSWER proposal without changing claims.
        proposal = {'status': 'ANSWER', 'claims': deepcopy(raw['claims'])}
        user = prepared['evidence_payload']['user_request']
        doc = {'SRC_E_SAW_03': 'sawaco_dev', 'A02_FX_SUBTOTAL': 'acb_dev2',
               'SRC_E_HPG_03': 'hpg_dev3'}[case_id]
        token = ANSWER_SCOPE.set({'document_id': doc, 'original_question': user['original_question'],
                                 'clarifications': list(user['confirmed_clarifications'])})
        try:
            result = parse_source_answer(proposal, prepared, doc)
        finally:
            ANSWER_SCOPE.reset(token)
        cited = {c['source_id'] for c in result['citation_validation']['resolved_citations']}
        required, verdict = expectations[case_id]
        archived.require(required <= cited and result['citation_validation']['valid'] is True,
                         'Backend replay missing source: ' + case_id)
        retained = result['raw_model_output']
        retained = json.loads(retained) if isinstance(retained, str) else retained
        archived.require(retained == proposal,
                         'Genuine raw model proposal lost: ' + case_id)
        if case_id == 'A02_FX_SUBTOTAL':
            archived.require('table_cell-3576' not in cited and 'table_cell-869' not in cited
                and '1.190.986' in result['answer_text']
                and prepared['source_catalog']['table_cell-3583']['table_id'] == 'table-99'
                and prepared['source_catalog']['table_cell-3583']['row'] == 4
                and prepared['source_catalog']['table_cell-3583']['col'] == 8,
                'FX total role/cell replay not exact')
        results.append({'case_id': case_id, 'http_status': raw['http_status'],
            'verdict': verdict, 'raw_model_verdict': 'INCORRECT_SOURCE' if case_id == 'A02_FX_SUBTOTAL' else verdict,
            'backend_status': result['status'], 'cited_source_ids': sorted(cited),
            'required_source_ids': sorted(required), 'actual_model_version': raw['actual_model_version'],
            'raw_result_sha256': archived.sha(raw_path), 'request_sha256': archived.sha(request_path),
            'scope_selection': result.get('statement_answer_selection'),
            'task_completion': result.get('task_completion')})
        artifacts[case_id + '_backend_replay.json'] = result
    pins = {p.relative_to(ROOT).as_posix(): archived.sha(p)
            for p in [RAW / 'transport_receipt.json', Path(__file__),
                      *sorted(RAW.glob('*_result.json')), *sorted(RAW.glob('*_request.json')),
                      *sorted((ROOT / 'tests').glob('test_pilot_flash31_*.py')),
                      *sorted((ROOT / 'src/finagent_pilot_flash31_scope').glob('*.py')),
                      *sorted((ROOT / 'src/finagent_pilot_flash31_runtime').glob('*.py'))]}
    RUN.mkdir(parents=True)
    for name, artifact in artifacts.items():
        archived.write(RUN / name, artifact)
    archived.write(RUN / 'preflight_semantic_receipt.json', {
        'at': archived.utc(), 'status': 'PASS_REAL_PAYLOADS_WITH_BACKEND_SCOPE_REPLAY',
        'model': MODEL, 'results': results, 'file_pins': pins,
        'actual_provider_calls': 0, 'archived_provider_calls': 3,
        'raw_model_passes': 2, 'backend_supported_replays': 3,
        'replay_is_new_generation': False, 'proposal_reconstructed_from_sealed_parsed_claims': True,
        'human_financial_acceptance': False,
        'does_not_prove_ten_case_acceptance': True, 'pilot_release_authorized': False})
    print(json.dumps({'status': 'PASS_REAL_PAYLOADS_WITH_BACKEND_SCOPE_REPLAY',
        'provider_calls': 0, 'raw_model_passes': 2, 'backend_supported_replays': 3}))


if __name__ == '__main__':
    main()
