"""Append-only human review of the sealed historical citation-only 150 answers.

No model calls, Gold writes, inferred human judgments, or automatic service release.
The CLI pins the production anchors; Python hash overrides support synthetic tests.
"""
import argparse
from collections import Counter
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
RUN_LOCK_SHA256 = 'a567be5e121920fc883c83c4cc682c986afd8c497a0f9b12246b860896e8427c'
POSTLOCK_PACKET_SHA256 = '5a571d06074e40ca382d6455156e23bd4a92ca5157c51dc881ae7eeeff7b74b4'
RETRIEVAL_LOCK_SHA256 = '13f89b2a4b5e544ac398a2496da6e438b7a03c7708c89650b7aa396cb5329ee2'
DATASETS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
SCHEMA = 'source_id_human_review_v1'
TAXONOMIES = {
    'verdict': ['CORRECT', 'PARTIAL', 'INCORRECT', 'ABSTAIN_APPROPRIATE', 'ABSTAIN_INAPPROPRIATE',
                'OPERATIONAL_ERROR', 'UNRESOLVED'],
    'source_support': ['SUPPORTED', 'PARTIAL', 'UNSUPPORTED', 'UNRESOLVED', 'DISPUTED_SOURCE_CONTRACT'],
    'citation_support': ['SUPPORTED', 'PARTIAL', 'UNSUPPORTED', 'NOT_APPLICABLE', 'UNRESOLVED'],
}
POLICIES = ('STRICT_LITERAL_NOTE_SOURCE', 'ALLOW_PROVEN_EQUIVALENT_ACCOUNTING_SOURCE')
FIELDS = ('verdict', 'source_support', 'citation_support', 'reason', 'source_ids')
IDENTITY = ('dataset', 'qa_id', 'arm', 'candidate_sha256')
INTEGRITY = ('no_gold_leakage', 'no_hash_drift', 'no_model_confound', 'forged_citations_rejected')


def require(condition, message):
    if not condition:
        raise ValueError('HUMAN_REVIEW: ' + message)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def object_sha(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'duplicate JSON field: ' + key)
        result[key] = value
    return result


def strict_json(text):
    return json.loads(text, object_pairs_hook=unique_object,
                      parse_constant=lambda value: require(False, 'nonfinite JSON value'))


def read(path, lines=False):
    with Path(path).open(encoding='utf-8') as stream:
        return [strict_json(row) for row in stream if row.strip()] if lines else strict_json(stream.read())


def write_new(path, value, lines=False):
    # Even after exclusive mkdir, each artifact is exclusive-create.
    with Path(path).open('x', encoding='utf-8', newline='\n') as stream:
        if lines:
            stream.writelines(canonical(row) + '\n' for row in value)
        else:
            stream.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n')


def pins(folder):
    return {p.relative_to(folder).as_posix(): sha(p) for p in sorted(folder.rglob('*')) if p.is_file()}


def verify_pins(folder, artifact_pins):
    folder = Path(folder).resolve()
    require(isinstance(artifact_pins, dict) and artifact_pins, 'missing artifact pins')
    for relative, expected in artifact_pins.items():
        target = (folder / relative).resolve()
        require(target.is_relative_to(folder) and target != folder, 'artifact path outside lock directory')
        require(target.is_file() and sha(target) == expected, 'artifact hash drift: ' + relative)


def new_output(output, *protected):
    output = Path(output).resolve()
    require(not output.exists(), 'output exists')
    for path in protected:
        path = Path(path).resolve()
        require(not output.is_relative_to(path) and not path.is_relative_to(output),
                'output must be outside and separate from protected source directories')
    return output


def load_policy(path=None, expected=None):
    require((path is None) == (expected is None), 'policy receipt and expected policy hash are both required')
    if path is None:
        return None
    path = Path(path).resolve()
    require(path.is_file() and sha(path) == expected, 'policy receipt hash drift')
    decision = read(path)
    require(decision.get('status') == 'EXPLICIT_HUMAN_SOURCE_CONTRACT_DECISION' and
            decision.get('authority') == 'HUMAN_USER_EXPLICIT_REPLY' and
            decision.get('policy') in POLICIES and decision.get('applies_to') == ['ACB_H1_028'] and
            isinstance(decision.get('user_choice_exact'), str) and decision['user_choice_exact'].strip() and
            isinstance(decision.get('required_source_satisfaction'), str) and
            decision['required_source_satisfaction'].strip(), 'policy receipt is not an explicit human decision')
    return {'path': str(path), 'sha256': expected, 'decision': decision}


def verify_chain(run, postlock, expected_run_lock=RUN_LOCK_SHA256, expected_packet_lock=POSTLOCK_PACKET_SHA256):
    """Verify non-Gold lock chain before opening the Gold-bearing postlock JSONL."""
    run, postlock = Path(run).resolve(), Path(postlock).resolve()
    require(sha(run / 'prediction_lock.json') == expected_run_lock, 'sealed run lock hash drift')
    lock = read(run / 'prediction_lock.json')
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('all300_before_Gold') is True and
            lock.get('qa_count') == 150 and lock.get('arm_records') == 300 and
            lock.get('Gold_reads_before_lock') == 0, 'complete pre-Gold prediction lock required')
    verify_pins(run, lock['artifact_pins'])
    require(sha(run / 'prepared_lock.json') == lock['prepared_lock_sha256'] and
            sha(run / 'preregistration.json') == lock['preregistration_sha256'], 'prepared/preregistration hash drift')
    prepared_lock = read(run / 'prepared_lock.json')
    require(prepared_lock.get('PREPARED_INPUTS_LOCKED') is True and prepared_lock.get('qa_count') == 150,
            'prepared lock incomplete')
    verify_pins(run, prepared_lock['artifact_pins'])
    preregistration = read(run / 'preregistration.json')
    require(preregistration.get('source_prediction_lock_sha256') == RETRIEVAL_LOCK_SHA256, 'retrieval source lock drift')
    access = read(run / 'access_log.json')
    require(access.get('Gold_content_reads') == 0 and access.get('denied_events') == [], 'generation access isolation failed')
    receipt = read(run / 'postlock_integrity_verification_v1.json')
    require(receipt.get('prediction_lock_sha256') == expected_run_lock and receipt.get('status', '').startswith('PASS') and
            all(receipt.get('integrity', {}).get(k) is True for k in INTEGRITY), 'integrity receipt not verified')
    require(sha(postlock / 'packet_lock.json') == expected_packet_lock, 'postlock packet lock hash drift')
    packet_lock = read(postlock / 'packet_lock.json')
    require(packet_lock.get('PACKETS_LOCKED') is True and packet_lock.get('qa_count') == 150 and
            packet_lock.get('terminal_count') == 300 and packet_lock.get('generation_joint_lock_verified') is True and
            packet_lock.get('generation_prediction_lock_sha256') == expected_run_lock and
            packet_lock.get('integrity_receipt_sha256') == sha(run / 'postlock_integrity_verification_v1.json') and
            all(packet_lock.get('integrity', {}).get(k) is True for k in INTEGRITY), 'postlock chain mismatch')
    verify_pins(postlock, packet_lock['artifact_pins'])
    prepared = read(run / 'prepared.json')
    require(set(prepared['datasets']) == set(DATASETS), 'only registered SAWACO/ACB/HPG DEV datasets allowed')
    expected = [(ds, q) for ds in DATASETS for q in prepared['datasets'][ds]['questions']]
    require(len(expected) == 150 and all(len(prepared['datasets'][ds]['questions']) == 50 for ds in DATASETS),
            '150 registered questions required')
    require(len({(ds, q['qa_id']) for ds, q in expected}) == 150, 'duplicate registered QA identity')
    outcomes = read(run / 'terminal_outcomes.jsonl', True)
    matrix = [(ds, q, arm) for ds, q in expected for arm in ('plain', 'citation_only')]
    require(len(outcomes) == 300, '300 terminal outcomes required')
    for index, (outcome, (ds, question, arm)) in enumerate(zip(outcomes, matrix), 1):
        require(all(outcome.get(k) == v for k, v in {
            'record_id': f'{index:04}', 'dataset': ds, 'qa_id': question['qa_id'],
            'question': question['question'], 'arm': arm}.items()), 'terminal outcome identity/order drift')
    # These are the first Gold-bearing reads. They occur only after all above checks.
    packets = read(postlock / 'packets.jsonl', True)
    require(len(packets) == 150, 'postlock candidate count mismatch')
    for index, (packet, (ds, question)) in enumerate(zip(packets, expected)):
        require(packet.get('dataset') == ds and packet.get('qa_id') == question['qa_id'] and
                packet.get('question') == question['question'], 'postlock QA identity/order drift')
        case = prepared['datasets'][ds]['cases'][question['qa_id']]['prepared']
        require(packet['source_catalog'] == case['source_catalog'] and
                packet['evidence_payload'] == case['evidence_payload'], 'postlock input source catalog drift')
        require(set(packet['answers']) == {'plain', 'citation_only'} and
                packet['answers']['plain'] == outcomes[index * 2] and
                packet['answers']['citation_only'] == outcomes[index * 2 + 1], 'postlock answer/outcome drift')
    return prepared, packets


def collect_candidates(prepared, packets):
    """Keep actual model fields and reference sources; omit AI semantic verdicts."""
    candidates = []
    for packet in packets:
        ds = packet['dataset']
        data = prepared['datasets'][ds]
        pdf = copy.deepcopy(data['pdf'])
        require(pdf.get('authorized') is True and pdf.get('document_id') == data['source_document_id'],
                'unregistered PDF identity')
        # Hash only these three registered PDFs; no directory scans or FPT content access.
        pdf_path = Path(pdf['path']).resolve()
        require('fpt' not in str(pdf_path).lower() and pdf_path.suffix.lower() == '.pdf', 'PDF outside registered DEV scope')
        require(pdf_path.is_file() and sha(pdf_path) == pdf['sha256'], 'registered PDF hash drift')
        pdf['uri'] = pdf_path.as_uri()
        answer = packet['answers']['citation_only']
        validation = answer.get('citation_validation') or {}
        parsed = validation.get('parsed_response') or {}
        citations = answer.get('citations', parsed.get('citations', []))
        candidate = {
            'dataset': ds, 'qa_id': packet['qa_id'], 'question': packet['question'], 'arm': 'citation_only',
            'record_id': answer['record_id'], 'original_outcome_sha256': object_sha(answer),
            'actual_status': answer.get('status'), 'actual_answer_text': answer.get('answer_text', ''),
            'actual_citations': copy.deepcopy(citations),
            'actual_raw_response': (answer.get('transport_result') or {}).get('raw_text', validation.get('raw_response', '')),
            'resolved_citation_locators': copy.deepcopy(validation.get('resolved_citations', [])),
            'source_catalog': copy.deepcopy(packet['source_catalog']),
            'canonical_gold_source_ids': copy.deepcopy(packet['canonical_gold_source_ids']),
            'canonical_gold_sources': copy.deepcopy(packet['canonical_gold_sources']),
            'gold_table_source_context': copy.deepcopy(packet.get('gold_table_source_context', [])),
            'gold_reference': copy.deepcopy(packet['gold_record']), 'pdf': pdf,
            'plain_comparison': {'answer_text': packet['answers']['plain'].get('answer_text', ''),
                                 'status': packet['answers']['plain'].get('status'), 'read_only': True},
        }
        for source in list(candidate['source_catalog'].values()) + candidate['canonical_gold_sources'] + candidate['gold_table_source_context']:
            require(source.get('source_document_id') == pdf['document_id'], 'source outside registered document')
        provided = set(candidate['source_catalog'])
        for source in candidate['canonical_gold_sources'] + candidate['gold_table_source_context']:
            require(isinstance(source.get('source_unit_id'), str), 'reference source identity missing')
            provided.add(source['source_unit_id'])
        require(set(candidate['canonical_gold_source_ids']).issubset(provided), 'missing canonical reference sources')
        candidate['provided_source_ids'] = sorted(provided)
        candidate['candidate_sha256'] = object_sha(candidate)
        candidates.append(candidate)
    return candidates


def blank_template(candidates, candidate_lock, policy):
    return {'schema_version': SCHEMA, 'candidate_lock_sha256': candidate_lock, 'status': 'INCOMPLETE',
            'reviewer': {'name': '', 'attested': False},
            'acb028_source_policy': policy['decision']['policy'] if policy else '',
            'policy_reason': policy['decision']['required_source_satisfaction'] if policy else '',
            'records': [{**{k: c[k] for k in IDENTITY}, 'verdict': '', 'source_support': '',
                         'citation_support': '', 'reason': '', 'source_ids': []} for c in candidates]}


def prepare(run, postlock, output, *, expected_run_lock=RUN_LOCK_SHA256,
            expected_packet_lock=POSTLOCK_PACKET_SHA256, policy_decision=None, policy_sha256=None):
    run, postlock = Path(run).resolve(), Path(postlock).resolve()
    output = new_output(output, run, postlock)
    policy = load_policy(policy_decision, policy_sha256)
    prepared, packets = verify_chain(run, postlock, expected_run_lock, expected_packet_lock)
    candidates = collect_candidates(prepared, packets)
    manifest = {'schema_version': SCHEMA, 'status': 'PENDING_HUMAN_REVIEW', 'candidate_count': 150,
                'target_arm': 'citation_only', 'human_accepted': False, 'human_qa_verdicts_received': 0,
                'reviewer_name_generated': False, 'human_attestation_generated': False,
                'created_at': datetime.now(timezone.utc).isoformat(), 'model_API_calls': 0,
                'FPT_opened': False, 'service_promoted': False, 'Gold_mutated': False,
                'source_chain': {'run': str(run), 'postlock': str(postlock),
                                 'run_lock_sha256': expected_run_lock, 'postlock_packet_lock_sha256': expected_packet_lock,
                                 'retrieval_lock_sha256': RETRIEVAL_LOCK_SHA256},
                'policy_receipt': policy, 'taxonomies': TAXONOMIES,
                'source_policy_options': list(POLICIES),
                'authority_limit': 'Self-declared named human attestation; no identity authentication. Import verifies structure and evidence integrity, not truth of judgments.',
                'acceptance_scope': 'ACCEPTED150 means 150 complete imported human reviews, not correctness of all answers or service approval.'}
    output.mkdir(parents=True, exist_ok=False)
    write_new(output / 'candidates.jsonl', candidates, True)
    write_new(output / 'manifest.json', manifest)
    write_new(output / 'candidate_lock.json', {'CANDIDATES_LOCKED': True, 'candidate_count': 150,
              'source_run_lock_sha256': expected_run_lock, 'artifact_pins': pins(output)})
    candidate_lock = sha(output / 'candidate_lock.json')
    template = blank_template(candidates, candidate_lock, policy)
    write_new(output / 'review_template.json', template)
    with (output / 'review.html').open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(render_html(candidates, template, manifest))
    write_new(output / 'packet_lock.json', {'REVIEW_PACKET_LOCKED': True, 'candidate_count': 150,
              'status': 'PENDING_HUMAN_REVIEW', 'candidate_lock_sha256': candidate_lock, 'artifact_pins': pins(output)})
    return {'status': 'PENDING_HUMAN_REVIEW', 'candidate_count': 150, 'human_accepted': False,
            'packet_lock_sha256': sha(output / 'packet_lock.json'), 'review_html': str(output / 'review.html')}


def verified_packet(packet, *, production_anchors=False):
    packet = Path(packet).resolve()
    lock = read(packet / 'packet_lock.json')
    require(lock.get('REVIEW_PACKET_LOCKED') is True and lock.get('candidate_count') == 150, 'review packet lock missing')
    verify_pins(packet, lock['artifact_pins'])
    require(sha(packet / 'candidate_lock.json') == lock['candidate_lock_sha256'], 'candidate lock hash drift')
    candidate_lock = read(packet / 'candidate_lock.json')
    verify_pins(packet, candidate_lock['artifact_pins'])
    manifest = read(packet / 'manifest.json')
    chain = manifest['source_chain']
    if production_anchors:
        require(chain['run_lock_sha256'] == RUN_LOCK_SHA256 and chain['postlock_packet_lock_sha256'] == POSTLOCK_PACKET_SHA256,
                'production source anchors mismatch')
    prepared, packets = verify_chain(chain['run'], chain['postlock'], chain['run_lock_sha256'], chain['postlock_packet_lock_sha256'])
    candidates = read(packet / 'candidates.jsonl', True)
    require(candidates == collect_candidates(prepared, packets), 'candidate content drift from sealed answers and registered sources')
    policy = manifest['policy_receipt']
    if policy:
        require(load_policy(policy['path'], policy['sha256']) == policy, 'confirmed policy content drift')
    return candidates, manifest, lock


def validate_submission(packet, submission, *, production_anchors=False):
    candidates, manifest, lock = verified_packet(packet, production_anchors=production_anchors)
    require(isinstance(submission, dict) and set(submission) == {
        'schema_version', 'candidate_lock_sha256', 'status', 'reviewer', 'acb028_source_policy', 'policy_reason', 'records'},
        'submission schema/authority fields invalid')
    require(submission['schema_version'] == SCHEMA and submission['candidate_lock_sha256'] == lock['candidate_lock_sha256'],
            'submission candidate lock mismatch')
    reviewer = submission['reviewer']
    require(isinstance(reviewer, dict) and set(reviewer) == {'name', 'attested'} and
            isinstance(reviewer['name'], str) and 0 < len(reviewer['name'].strip()) <= 200 and
            reviewer['attested'] is True, 'reviewer name and actual boolean attestation required')
    policy, reason = submission['acb028_source_policy'], submission['policy_reason']
    require(isinstance(policy, str) and policy in ('',) + POLICIES and isinstance(reason, str) and len(reason) <= 10000,
            'invalid source policy or policy reason')
    require(not policy or reason.strip(), 'chosen source policy requires reason')
    if manifest['policy_receipt']:
        require(policy == manifest['policy_receipt']['decision']['policy'], 'confirmed human policy cannot be overridden')
    rows = submission['records']
    require(isinstance(rows, list) and len(rows) == 150, 'exact 150 records including blank partial entries required')
    reviewed, unresolved, correct = 0, 0, 0
    for row, candidate in zip(rows, candidates):
        require(isinstance(row, dict) and set(row) == set(IDENTITY + FIELDS), 'record schema/extra authority fields invalid')
        require(all(row[k] == candidate[k] for k in IDENTITY), 'record candidate identity/order/hash mismatch')
        for field, allowed in TAXONOMIES.items():
            require(isinstance(row[field], str) and row[field] in [''] + allowed, 'record taxonomy invalid: ' + field)
        require(isinstance(row['reason'], str) and len(row['reason']) <= 20000, 'record reason invalid')
        source_ids = row['source_ids']
        require(isinstance(source_ids, list) and all(isinstance(x, str) for x in source_ids) and
                len(source_ids) == len(set(source_ids)) and set(source_ids).issubset(candidate['provided_source_ids']),
                'record source ID outside provided references or duplicate ID')
        if row['source_support'] in ('SUPPORTED', 'PARTIAL'):
            require(source_ids, 'supported source classification requires checked source IDs')
        if candidate['qa_id'] == 'ACB_H1_028' and row['source_support'] in ('SUPPORTED', 'PARTIAL', 'UNSUPPORTED'):
            require(policy, 'ACB028 explicit source classification requires human policy choice')
        filled = all(row[k] for k in TAXONOMIES) and bool(row['reason'].strip())
        reviewed += int(filled)
        disputed = (row['verdict'] == 'UNRESOLVED' or row['source_support'] in ('UNRESOLVED', 'DISPUTED_SOURCE_CONTRACT') or
                    row['citation_support'] == 'UNRESOLVED')
        unresolved += int(filled and disputed)
        correct += int(filled and row['verdict'] in ('CORRECT', 'ABSTAIN_APPROPRIATE') and
                       row['source_support'] == 'SUPPORTED' and row['citation_support'] in ('SUPPORTED', 'NOT_APPLICABLE'))
    complete = reviewed == 150 and unresolved == 0 and bool(policy)
    require(submission['status'] == ('COMPLETE_PENDING_IMPORT' if complete else 'INCOMPLETE'), 'submission status disagrees with verified completeness')
    return {'status': 'ACCEPTED150' if complete else 'INCOMPLETE', 'reviewed_count': reviewed,
            'unresolved_count': unresolved, 'content_accepted_count': correct,
            'human_review_accepted': complete, 'candidate_promoted': False, 'service_promoted': False,
            'FPT_opened': False, 'Gold_mutated': False, 'old_AI_results_mutated': False,
            'acceptance_scope': manifest['acceptance_scope'], 'authority_limit': manifest['authority_limit'],
            'reviewer': copy.deepcopy(reviewer), 'acb028_source_policy': policy, 'policy_reason': reason,
            'candidate_lock_sha256': lock['candidate_lock_sha256']}


def import_review(packet, submission_path, output, *, production_anchors=False):
    packet = Path(packet).resolve()
    # Verify before any write; output may never live inside any protected evidence directory.
    manifest = read(packet / 'manifest.json')
    chain = manifest['source_chain']
    output = new_output(output, packet, chain['run'], chain['postlock'])
    submission_path = Path(submission_path).resolve()
    require(not submission_path.is_relative_to(output), 'submission must be separate from result output')
    raw_sha = sha(submission_path)
    submission = read(submission_path)
    result = validate_submission(packet, submission, production_anchors=production_anchors)
    require(sha(submission_path) == raw_sha, 'submission hash drift while validating')
    result.update({'submission_path': str(submission_path), 'submission_sha256': raw_sha,
                   'source_review_packet_lock_sha256': sha(packet / 'packet_lock.json'),
                   'imported_at': datetime.now(timezone.utc).isoformat()})
    output.mkdir(parents=True, exist_ok=False)
    write_new(output / 'result.json', result)
    write_new(output / 'submitted_review.json', submission)
    write_new(output / 'import_lock.json', {'IMPORT_LOCKED': True, 'status': result['status'],
              'human_review_accepted': result['human_review_accepted'], 'artifact_pins': pins(output)})
    return result


def render_html(candidates, template, manifest):
    payload = json.dumps({'candidates': candidates, 'template': template, 'manifest': manifest}, ensure_ascii=False,
                         separators=(',', ':'), allow_nan=False).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    return HTML.replace('__PACKET_JSON__', payload)


HTML = r'''<!doctype html>
<html lang="vi"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Nghiệm thu 150 đáp án có trích dẫn</title>
<style>
:root{font:16px/1.5 system-ui,sans-serif;color:#203049;background:#f3f5f8}*{box-sizing:border-box}body{margin:0}
header{padding:20px 28px;background:#142c43;color:#fff}h1{font-size:25px;margin:0 0 6px}h2{font-size:21px;line-height:1.45;margin:12px 0}
.badge{display:inline-block;border:1px solid #7c9bad;border-radius:30px;padding:3px 12px;font-size:13px}
.shell{display:grid;grid-template-columns:270px minmax(0,1fr);gap:20px;max-width:1500px;margin:auto;padding:22px}
aside{position:sticky;top:16px;align-self:start}.card,details{background:white;border:1px solid #d8dfe8;border-radius:9px;padding:18px;margin-bottom:16px}
label{display:block;font-weight:600;margin:12px 0 5px}input,select,textarea,button{font:inherit;border:1px solid #a8b7c6;border-radius:5px;padding:8px;background:#fff;color:#203049}
input:not([type=checkbox]),select,textarea{width:100%}textarea{min-height:100px;resize:vertical}button{cursor:pointer}button:hover{background:#edf3fa}button.primary{background:#175b79;color:#fff}button:disabled{opacity:.45;cursor:default}
.nav{display:flex;gap:8px;margin-top:14px}.nav button{flex:1}.muted{font-size:14px;color:#566880}header .muted{color:#d6e3ed}
.notice{padding:12px;background:#fff6df;border-left:4px solid #c99023;margin:10px 0}.two{display:grid;grid-template-columns:1fr 1fr;gap:14px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f6f8;padding:12px;max-height:440px;overflow:auto;font:14px/1.55 ui-monospace,monospace}
summary{font-weight:600;cursor:pointer}a{color:#075c8c}.answer{font-size:18px;white-space:pre-wrap;overflow-wrap:anywhere;background:#edf6f9;padding:16px;border-radius:6px}
#message{min-height:22px;font-weight:600;font-size:14px}progress{width:100%;height:12px}.check{display:flex;align-items:start;gap:9px}.check input{margin-top:7px}
@media(max-width:850px){.shell{grid-template-columns:1fr;padding:12px}aside{position:static}.two{grid-template-columns:1fr}header{padding:18px}}
</style>
<header><h1>Nghiệm thu 150 đáp án có trích dẫn</h1><span class="badge">CHỜ NGƯỜI KIỂM DUYỆT</span>
<p class="muted">SAWACO · ACB · HPG | Đầu ra citation_only thực tế đã khóa. Nhận xét của người kiểm duyệt để trống.</p></header>
<div class="shell"><aside><div class="card"><strong id="progressText">Đã kiểm 0 / 150</strong><progress id="progress" max="150" value="0"></progress>
<label for="questionSelect">Câu hỏi</label><select id="questionSelect"></select><div class="nav"><button id="prev">← Câu trước</button><button id="next">Câu sau →</button></div>
<label for="reviewer">Tên người kiểm duyệt</label><input id="reviewer" autocomplete="name" placeholder="Họ tên người trực tiếp kiểm duyệt">
<label class="check"><input id="attested" type="checkbox"><span>Tôi trực tiếp nhập các nhận xét này sau khi kiểm tra câu hỏi, đáp án thực tế, trích dẫn và nguồn.</span></label>
<button id="save" style="width:100%;margin-top:14px">Lưu trên máy</button><button class="primary" id="export" style="width:100%;margin-top:10px">Xuất JSON kiểm duyệt</button>
<p id="message" role="status" aria-live="polite"></p><p class="muted">Tự động lưu riêng theo mã khóa ứng viên. Cần tên và xác nhận của người kiểm duyệt để xuất. Bản chưa đủ là INCOMPLETE; bản đủ vẫn chờ bộ nhập kiểm tra.</p>
<p class="muted"><a href="review_template.json" download>Mẫu kiểm duyệt trống</a> · <a href="manifest.json">Thông tin gói</a> · <a href="packet_lock.json">Khóa gói</a></p></div>
<div class="card"><strong>Phạm vi kiểm duyệt</strong><p class="muted">Danh mục đầu vào là nguồn mô hình đã nhận. Nguồn Gold chỉ để đối chiếu. Kiểm tra tài liệu, nguồn được hỏi, kỳ, phạm vi, đơn vị, dấu và phép tính. Trang không hiển thị nhận xét ngữ nghĩa của AI.</p>
<p class="muted">Nhập kiểm duyệt không đồng nghĩa mọi đáp án đúng hoặc cho phép phát hành dịch vụ. FPT vẫn đóng.</p></div></aside>
<main><section class="card" id="policyCard"><strong>ACB028 · quy tắc nguồn</strong>
<p class="muted">Câu hỏi chỉ rõ thuyết minh có bắt buộc đúng nguồn thuyết minh chi phí dương, hay chấp nhận nguồn chi phí có dấu trên báo cáo KQKD nếu chứng minh tương đương và có đối chiếu thuyết minh?</p>
<label for="policy">Lựa chọn quy tắc của người dùng</label><select id="policy"><option value="">Chờ người dùng chọn</option><option value="STRICT_LITERAL_NOTE_SOURCE">STRICT_LITERAL_NOTE_SOURCE — bắt buộc đúng nguồn thuyết minh được hỏi (đề xuất)</option><option value="ALLOW_PROVEN_EQUIVALENT_ACCOUNTING_SOURCE">ALLOW_PROVEN_EQUIVALENT_ACCOUNTING_SOURCE — chấp nhận tương đương kế toán đã chứng minh</option></select>
<label for="policyReason">Lý do chọn quy tắc</label><textarea id="policyReason"></textarea><p id="policyReceipt" class="muted"></p></section>
<section class="card"><p class="muted" id="identity"></p><h2 id="question"></h2><p id="status" class="muted"></p><h3>Đáp án thực tế của ứng viên</h3><div id="answer" class="answer"></div>
<h3>Trích dẫn thực tế của mô hình</h3><div id="citations"></div><details><summary>Phản hồi gốc của ứng viên</summary><pre id="raw"></pre></details>
<details><summary>Đáp án plain · chỉ đọc để so sánh khi cần</summary><pre id="plain"></pre></details><div id="pdfLink"></div></section>
<section class="card"><h3>Nhận xét của người kiểm duyệt</h3><div class="two"><div><label for="verdict">Kết luận về đáp án</label><select id="verdict"></select></div><div><label for="source_support">Mức hỗ trợ từ đầu vào / nguồn được hỏi</label><select id="source_support"></select></div></div>
<label for="citation_support">Trích dẫn thực tế hỗ trợ đáp án</label><select id="citation_support"></select>
<label for="reason">Lý do · bắt buộc cho mỗi câu đã kiểm</label><textarea id="reason" placeholder="Giải thích nhận xét về nguồn và đáp án; ghi rõ điểm chưa chắc chắn."></textarea>
<label for="source_ids">ID nguồn đã kiểm · mỗi dòng một ID hoặc ngăn bằng dấu phẩy</label><textarea id="source_ids" placeholder="Dùng ID hiển thị trong danh mục đầu vào hoặc nguồn tham chiếu."></textarea><p class="muted" id="rowState"></p></section>
<details id="inputSources"><summary>Danh mục nguồn đầu vào · mô hình đã nhận</summary><div id="catalog"></div></details>
<details id="goldSources"><summary>Nguồn Gold tham chiếu · chỉ để đối chiếu</summary><p class="notice">Nguồn tham chiếu và ngữ cảnh bảng dành cho người kiểm duyệt; không được thêm vào đầu vào lịch sử của mô hình.</p><div id="gold"></div><details><summary>Đáp án Gold tham chiếu</summary><pre id="goldAnswer"></pre></details></details>
</main></div><script id="packet" type="application/json">__PACKET_JSON__</script>
<script>
'use strict';
const packet=JSON.parse(document.getElementById('packet').textContent), candidates=packet.candidates;
const storageKey='source-id-human-review-v1:'+packet.template.candidate_lock_sha256;
const $=id=>document.getElementById(id), clone=x=>JSON.parse(JSON.stringify(x));
let review=clone(packet.template),current=0,storageAvailable=true;
function message(s){$('message').textContent=s}
function identityMatches(data){return data&&data.schema_version===review.schema_version&&data.candidate_lock_sha256===review.candidate_lock_sha256&&Array.isArray(data.records)&&data.records.length===150&&data.records.every((r,i)=>['dataset','qa_id','arm','candidate_sha256'].every(k=>r[k]===packet.template.records[i][k]));}
try{const saved=localStorage.getItem(storageKey);if(saved){const data=JSON.parse(saved);if(identityMatches(data)){review=data;message('Đã khôi phục bản lưu trên máy.');}else{message('Mã bản lưu không khớp; đã mở mẫu trống.');}}}catch(e){storageAvailable=false;message('Trình duyệt không lưu được trên máy. Giữ trang này mở và xuất bản kiểm duyệt.');}
if(packet.manifest.policy_receipt){review.acb028_source_policy=packet.template.acb028_source_policy;review.policy_reason=packet.template.policy_reason;}
function sourceIds(text){return text.split(/[\n,]+/).map(s=>s.trim()).filter(Boolean)}
function rowErrors(row,c){const errors=[];const labels={verdict:'kết luận',source_support:'mức hỗ trợ từ nguồn',citation_support:'mức hỗ trợ từ trích dẫn'};for(const [k,allowed] of Object.entries(packet.manifest.taxonomies)){if(!allowed.includes(row[k]))errors.push('cần chọn '+labels[k]);}if(!row.reason.trim())errors.push('cần nhập lý do');if(new Set(row.source_ids).size!==row.source_ids.length||row.source_ids.some(id=>!c.provided_source_ids.includes(id)))errors.push('ID nguồn phải có trong gói và không trùng');if(['SUPPORTED','PARTIAL'].includes(row.source_support)&&!row.source_ids.length)errors.push('cần ID nguồn đã kiểm');if(c.qa_id==='ACB_H1_028'&&['SUPPORTED','PARTIAL','UNSUPPORTED'].includes(row.source_support)&&!review.acb028_source_policy)errors.push('cần chọn quy tắc nguồn ACB028');return errors}
function disputed(r){return r.verdict==='UNRESOLVED'||['UNRESOLVED','DISPUTED_SOURCE_CONTRACT'].includes(r.source_support)||r.citation_support==='UNRESOLVED'}
function summary(){let done=0,unresolved=0;review.records.forEach((r,i)=>{if(!rowErrors(r,candidates[i]).length){done++;if(disputed(r))unresolved++;}});return {done,unresolved,complete:done===150&&unresolved===0&&!!review.acb028_source_policy&&!!review.policy_reason.trim()};}
function capture(){const row=review.records[current];for(const k of ['verdict','source_support','citation_support','reason'])row[k]=$(k).value;row.source_ids=sourceIds($('source_ids').value);review.reviewer={name:$('reviewer').value,attested:$('attested').checked};review.acb028_source_policy=$('policy').value;review.policy_reason=$('policyReason').value;}
function update(){const s=summary();$('progressText').textContent='Đã kiểm '+s.done+' / 150'+(s.unresolved?' · '+s.unresolved+' câu chưa chốt':'');$('progress').value=s.done;const errors=rowErrors(review.records[current],candidates[current]);$('rowState').textContent=errors.length?'Chưa đủ: '+errors.join('; '):'Đã điền đủ nhận xét'+(disputed(review.records[current])?' · chưa chốt, nghiệm thu vẫn chờ.':'.');$('export').disabled=!review.reviewer.name.trim()||review.reviewer.attested!==true;review.status=s.complete?'COMPLETE_PENDING_IMPORT':'INCOMPLETE';}
function save(){capture();update();if(storageAvailable){try{localStorage.setItem(storageKey,JSON.stringify(review));message('Đã lưu trên máy · '+review.status);}catch(e){storageAvailable=false;message('Không lưu được trên máy. Hãy xuất JSON để giữ bản sao.');}}}
function el(tag,text){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;return e}
function showSources(target,sources){const holder=$(target);holder.replaceChildren();for(const [id,source]of sources){const d=el('details'),s=el('summary',id+' · '+(source.locator_precision||source.source_type||'nguồn')+' · trang PDF '+(source.pdf_page||source.page||'?'));d.append(s);const link=el('a','Mở PDF đã đăng ký tại trang nguồn');link.href=candidates[current].pdf.uri+'#page='+(source.pdf_page||source.page||1);link.target='_blank';link.rel='noopener';d.append(link,el('pre',JSON.stringify(source,null,2)));holder.append(d)}}
function render(){const c=candidates[current],r=review.records[current];$('questionSelect').value=String(current);$('identity').textContent=(current+1)+' / 150 · '+c.dataset+' · '+c.qa_id+' · citation_only · bản ghi đã khóa '+c.record_id;$('question').textContent=c.question;$('status').textContent='Trạng thái đầu ra thực tế: '+c.actual_status;$('answer').textContent=c.actual_answer_text||'(Không có nội dung đáp án)';$('citations').replaceChildren();if(c.actual_citations.length){c.actual_citations.forEach(x=>$('citations').append(el('pre',JSON.stringify(x,null,2))))}else{$('citations').append(el('p','Mô hình không có trích dẫn.'))}$('raw').textContent=c.actual_raw_response;$('plain').textContent=c.plain_comparison.answer_text;$('goldAnswer').textContent=JSON.stringify(c.gold_reference,null,2);for(const k of ['verdict','source_support','citation_support','reason'])$(k).value=r[k];$('source_ids').value=r.source_ids.join('\n');const pdf=el('a','Mở PDF '+c.dataset+' đã đăng ký');pdf.href=c.pdf.uri;pdf.target='_blank';pdf.rel='noopener';$('pdfLink').replaceChildren(pdf,el('p','PDF SHA256: '+c.pdf.sha256));$('pdfLink').lastChild.className='muted';$('inputSources').open=false;$('goldSources').open=false;showSources('catalog',Object.entries(c.source_catalog));const refs=new Map();for(const source of [...c.canonical_gold_sources,...c.gold_table_source_context])refs.set(source.source_unit_id,source);showSources('gold',[...refs]);$('prev').disabled=current===0;$('next').disabled=current===149;update();}
for(const [key,values]of Object.entries(packet.manifest.taxonomies)){const blank=el('option','Chọn nhận xét của người kiểm duyệt');blank.value='';$(key).append(blank);for(const v of values){const o=el('option',v);o.value=v;$(key).append(o)}}
candidates.forEach((c,i)=>{const o=el('option',(i+1)+'. '+c.qa_id);o.value=String(i);$('questionSelect').append(o)});
$('reviewer').value=review.reviewer.name;$('attested').checked=review.reviewer.attested===true;$('policy').value=review.acb028_source_policy;$('policyReason').value=review.policy_reason;
if(packet.manifest.policy_receipt){const receipt=packet.manifest.policy_receipt;$('policy').disabled=true;$('policyReason').readOnly=true;const a=el('a','Bản ghi lựa chọn quy tắc đã được người dùng xác nhận');a.href=new URL('file:///'+receipt.path.replace(/\\/g,'/')).href;a.target='_blank';$('policyReceipt').append(a,el('span',' · SHA256 '+receipt.sha256+' · '+receipt.decision.user_choice_exact));}else{$('policyReceipt').textContent='Chưa có bản ghi lựa chọn quy tắc đã khóa. Giữ trạng thái chờ; có thể ghi DISPUTED_SOURCE_CONTRACT.';}
for(const id of ['verdict','source_support','citation_support','reason','source_ids','reviewer','attested','policy','policyReason']){$(id).addEventListener('input',save);$(id).addEventListener('change',save);}
$('save').onclick=()=>{save()};$('questionSelect').onchange=()=>{save();current=Number($('questionSelect').value);render()};$('prev').onclick=()=>{save();if(current>0)current--;render()};$('next').onclick=()=>{save();if(current<149)current++;render()};
$('export').onclick=()=>{save();if(!review.reviewer.name.trim()||review.reviewer.attested!==true){message('Cần nhập tên thật và tự xác nhận trước khi xuất.');return;}const s=summary();review.status=s.complete?'COMPLETE_PENDING_IMPORT':'INCOMPLETE';const blob=new Blob([JSON.stringify(review,null,2)+'\n'],{type:'application/json'});const a=el('a');a.href=URL.createObjectURL(blob);a.download='human-review-'+review.candidate_lock_sha256.slice(0,12)+'-'+review.status+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);message('Đã xuất '+review.status+'. Cần bộ nhập kiểm tra trước khi ghi nhận nghiệm thu.');};
render();
</script></html>'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', default=str(ROOT / 'runs/citation_answer_20261027_sealed'))
    parser.add_argument('--postlock-packet', default=str(ROOT / 'runs/citation_answer_review_packet_20261028_a'))
    parser.add_argument('--output', required=True)
    parser.add_argument('--policy-decision')
    parser.add_argument('--policy-sha256')
    parser.add_argument('--import-review', metavar='SUBMITTED_JSON')
    parser.add_argument('--packet', help='Human packet directory for import')
    args = parser.parse_args()
    # CLI writes only exclusive new runs, never a Gold/data/prompt directory.
    target = Path(args.output).resolve()
    require(target.parent == ROOT / 'runs' and target.name.startswith('human_acceptance_'), 'CLI append-only runs boundary')
    if args.import_review:
        require(args.packet, '--packet required for import')
        result = import_review(args.packet, args.import_review, target, production_anchors=True)
    else:
        result = prepare(args.run, args.postlock_packet, target, policy_decision=args.policy_decision, policy_sha256=args.policy_sha256)
    print(json.dumps(result, ensure_ascii=True, indent=2))


if __name__ == '__main__':
    main()
