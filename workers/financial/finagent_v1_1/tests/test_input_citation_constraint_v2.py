"""Generation membership, request preservation, and unchanged exact backend checks."""

from copy import deepcopy
import hashlib
import json

import jsonschema
import pytest

from finagent_input_citation_v2 import constrain_request, constraint_record
from scripts.citation_contract_v1 import prepare_citation_input
from scripts.source_id_contract_v1 import RESPONSE_SCHEMA, build_id_request, parse_id_answer
from scripts.source_provider_schema_v1 import provider_schema


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf8')).hexdigest()


def _refresh(prepared):
    payload = prepared['evidence_payload']
    prepared['source_catalog_sha256'] = _hash(prepared['source_catalog'])
    prepared['context_sha256'] = _hash(payload)
    prepared['user_prompt'] = ('CÂU HỎI:\n' + payload['question']
        + '\n\nRAG EVIDENCE TOP-5 VÀ CITATION INDEX:\n'
        + json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))


def _inputs(question='Các chỉ tiêu trong tài liệu là bao nhiêu?'):
    hits, proofs, registry = [], [], []
    for page in range(1, 7):
        tid, cid = f'table-{page}', f'chunk-{page}'
        raw = f'<table><tr><td>Chỉ tiêu {page}</td><td>{page}.250</td></tr></table>'
        registry.append({'source_unit_id': f'cell-{page}', 'source_document_id': 'doc',
            'source_type': 'table_cell', 'block_id': tid, 'page': page, 'text': f'{page}.250',
            'table': {'table_id': tid, 'row': 1, 'col': 1}, 'grounding': {'page': page}})
        registry.append({'source_unit_id': f'block-{page}', 'source_document_id': 'doc',
            'source_type': 'text', 'block_id': f'block-{page}', 'page': page,
            'text': f'Nguyên văn {page}: Á != Á\r\nUPPER lower\t  ', 'table': None,
            'grounding': {'page': page}})
        if page == 1:
            registry.append({'source_unit_id': tid, 'source_document_id': 'doc',
                'source_type': 'table', 'block_id': tid, 'page': page, 'text': raw,
                'table': {'table_id': tid, 'row': None, 'col': None}, 'grounding': {'page': page}})
        if page <= 5:
            narrative = next(row for row in registry if row['source_unit_id'] == f'block-{page}')
            hits.append({'rank': page, 'chunk_id': cid, 'source_type': 'table',
                'table_id': tid, 'page': page, 'content': raw})
            proofs.append({'chunk_id': cid, 'source_document_id': 'doc', 'page': page,
                'canonical_block_ids': [tid],
                'original_content_sha256': hashlib.sha256(raw.encode('utf8')).hexdigest(),
                'items': [{'source_unit_id': narrative['source_unit_id'], 'source_document_id': 'doc',
                    'page': page, 'block_id': narrative['block_id'], 'quote': narrative['text']}]})
    for sid, text, block, table in [
        ('empty-cell', '  ', 'table-1', {'table_id': 'table-1', 'row': 2, 'col': 1}),
        ('unseen-cell', '9.999 ABSENT', 'table-1', {'table_id': 'table-1', 'row': 3, 'col': 1}),
        ('same-page-unseen-block', 'Outside the witnessed input', 'unseen-block', None),
    ]:
        registry.append({'source_unit_id': sid, 'source_document_id': 'doc',
            'source_type': 'table_cell' if table else 'text', 'block_id': block, 'page': 1,
            'text': text, 'table': table, 'grounding': {'page': 1}})
    return ({'qa_id': 'synthetic', 'question': question}, hits, proofs, registry,
            {'source_document_id': 'doc', 'pdf': {'path': 'synthetic.pdf', 'sha256': 'a' * 64}})


def _prepared(question='Các chỉ tiêu trong tài liệu là bao nhiêu?'):
    return prepare_citation_input(*_inputs(question))


def _body(prepared, *, projected=True):
    body = build_id_request(prepared)
    if projected:
        text_format = body['generationConfig']['responseFormat']['text']
        text_format['schema'] = provider_schema(text_format['schema'])
    return body


def _schema(body):
    return body['generationConfig']['responseFormat']['text']['schema']


def _ids_schema(body):
    return _schema(body)['properties']['claims']['items']['properties']['source_ids']['items']


@pytest.mark.parametrize('projected', [False, True])
def test_exact_enum_is_the_only_change_for_nonempty_catalog_and_inputs_are_independent(projected):
    prepared = _prepared()
    body = _body(prepared, projected=projected)
    original_prepared, original_body = deepcopy(prepared), deepcopy(body)
    output = constrain_request(prepared, body)
    ids = [entry['source_id'] for entry in prepared['evidence_payload']['citation_index']]
    assert _ids_schema(output)['enum'] == ids
    assert set(ids) == set(prepared['source_catalog'])
    without_enum = deepcopy(output)
    del _ids_schema(without_enum)['enum']
    assert without_enum == body
    assert output['contents'] == body['contents']
    assert output['systemInstruction'] == body['systemInstruction']
    assert constrain_request(prepared, output) == output
    _ids_schema(output)['enum'].append('fabricated')
    output['contents'][0]['parts'][0]['text'] = 'changed'
    assert prepared == original_prepared and body == original_body
    assert 'enum' not in RESPONSE_SCHEMA['properties']['claims']['items']['properties']['source_ids']['items']


def test_enum_excludes_empty_invisible_samepage_and_outside_top5_registry_sources():
    prepared = _prepared()
    ids = _ids_schema(constrain_request(prepared, _body(prepared)))['enum']
    assert {'cell-1', 'block-1', 'table-1', 'chunk-1'} <= set(ids)
    assert not set(ids) & {'empty-cell', 'unseen-cell', 'same-page-unseen-block', 'cell-6', 'block-6', 'table-6'}
    assert any(item['source_id'] == 'unseen-cell' for item in prepared['citation_index_omissions'])


def test_sorted_saved_request_keys_do_not_change_prompt_bytes_or_allowed_id_order():
    prepared = _prepared()
    body = _body(prepared)
    saved = json.loads(json.dumps({'prepared': prepared, 'request_body': body}, sort_keys=True))
    output = constrain_request(saved['prepared'], saved['request_body'])
    assert output['contents'] == body['contents']
    assert _ids_schema(output)['enum'] == [e['source_id'] for e in prepared['evidence_payload']['citation_index']]


@pytest.mark.parametrize('invented', ['table_cell-7', 'table_cell-5', 'cell-6', ' cell-1', 'CELL-1'])
def test_fabricated_ids_fail_decoder_schema_and_old_parser_keeps_entire_invalid_draft(invented):
    prepared = _prepared()
    output = constrain_request(prepared, _body(prepared))
    raw = {'status': 'ANSWER', 'claims': [
        {'text': 'Giữ tuyên bố thứ nhất.', 'source_ids': ['cell-1']},
        {'text': 'Giữ tuyên bố thứ hai.', 'source_ids': ['block-1', invented]}]}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(raw, _schema(output))
    parsed = parse_id_answer(raw, prepared)
    assert parsed['status'] == 'CITATION_INVALID_DRAFT'
    assert parsed['claims'] == raw['claims'] and parsed['raw_model_output'] == raw
    assert parsed['answer_text'] == '\n'.join(c['text'] for c in raw['claims'])
    assert any(error['code'] == 'SOURCE_ID_NOT_IN_INPUT'
               for error in parsed['citation_validation']['errors'])
    assert [c['source_id'] for c in parsed['citations']] == ['cell-1', 'block-1']
    assert not parsed['automatic_release_authorized']


@pytest.mark.parametrize('question', [
    'Cho biết doanh thu và lợi nhuận sau thuế.',
    'So sánh chỉ tiêu tại ngày 31/12/2024 và 31/12/2025.',
    'Quy đổi số liệu từ Triệu VND sang USD theo tỷ giá được nêu.',
    'Tổng và chênh lệch của hai chỉ tiêu trong hai kỳ là bao nhiêu?',
])
def test_multiclaim_twometric_twoperiod_conversion_requests_are_preserved(question):
    prepared = _prepared(question)
    body = _body(prepared)
    output = constrain_request(prepared, body)
    assert output['contents'] == body['contents']
    assert prepared['evidence_payload']['question'] == question
    assert _schema(output)['properties']['status']['enum'] == ['ANSWER', 'ABSTAIN']
    raw = {'status': 'ANSWER', 'claims': [
        {'text': 'Tuyên bố thứ nhất.', 'source_ids': ['cell-1', 'cell-2', 'block-1']},
        {'text': 'Tuyên bố thứ hai.', 'source_ids': ['cell-3', 'cell-4', 'block-2']}]}
    jsonschema.validate(raw, _schema(output))
    parsed = parse_id_answer(raw, prepared)
    assert parsed['status'] == 'ANSWER_DRAFT' and parsed['claims'] == raw['claims']
    assert not parsed['semantic_answer_verified']


@pytest.mark.parametrize('sid,precision', [
    ('cell-1', 'CELL'), ('table-1', 'TABLE'), ('block-1', 'BLOCK'), ('chunk-1', 'CHUNK_PAGE')])
def test_constraint_preserves_exact_quote_origin_and_canonical_locator(sid, precision):
    prepared = _prepared()
    before = deepcopy(prepared)
    constrain_request(prepared, _body(prepared))
    raw = {'status': 'ANSWER', 'claims': [{'text': 'Một tuyên bố.', 'source_ids': [sid]}]}
    parsed = parse_id_answer(raw, prepared)
    resolved = parsed['citation_validation']['resolved_citations'][0]
    source = before['source_catalog'][sid]
    assert resolved['quote'].encode('utf8') == source['text'].encode('utf8')
    assert resolved['locator_precision'] == precision
    for key in ['source_document_id', 'page', 'pdf_page', 'table_id', 'cell_id', 'row', 'col',
                'block_id', 'grounding', 'manifest_pdf', 'origin_chunk_ids']:
        assert resolved[key] == source[key]
    assert prepared == before and parsed['raw_model_output'] == raw


def test_provider_projection_keeps_enum_and_backend_still_rejects_duplicate_ids():
    prepared = _prepared()
    output = constrain_request(prepared, _body(prepared, projected=False))
    projected = provider_schema(_schema(output))
    assert projected['properties']['claims']['items']['properties']['source_ids']['items']['enum'] == list(prepared['source_catalog'])
    raw = {'status': 'ANSWER', 'claims': [{'text': 'Một tuyên bố.', 'source_ids': ['cell-1', 'cell-1']}]}
    # Old transport deliberately lacks uniqueItems. The full parser still checks it.
    jsonschema.validate(raw, projected)
    parsed = parse_id_answer(raw, prepared)
    assert parsed['status'] == 'CITATION_INVALID_DRAFT'
    assert any(e['code'] == 'DUPLICATE_SOURCE_ID' for e in parsed['citation_validation']['errors'])


@pytest.mark.parametrize('mutation,code', [
    (lambda p: p['evidence_payload']['citation_index'].pop(), 'INDEX_CATALOG_MISMATCH'),
    (lambda p: p['evidence_payload']['citation_index'][0].update(source_id='fabricated'), 'INDEX_CATALOG_MISMATCH'),
    (lambda p: p['evidence_payload']['citation_index'].__setitem__(1, deepcopy(p['evidence_payload']['citation_index'][0])), 'DUPLICATE_INDEX_ID'),
    (lambda p: p['evidence_payload']['citation_index'][0].update(page=99), 'INDEX_LOCATOR_DRIFT'),
    (lambda p: p['evidence_payload']['citation_index'][0].update(text='changed'), 'INDEX_TEXT_DRIFT'),
    (lambda p: next(e for e in p['evidence_payload']['citation_index'] if e['source_id'] == 'table-1').update(text_location='evidence_id=chunk-2.text'), 'INDEX_TEXT_LOCATION_DRIFT'),
])
def test_index_catalog_and_quote_mismatches_reject_before_generation_even_with_fresh_hashes(mutation, code):
    prepared = _prepared()
    mutation(prepared)
    _refresh(prepared)
    with pytest.raises(ValueError, match=code):
        constrain_request(prepared, _body(prepared))


def test_prompt_schema_and_existing_enum_drift_are_rejected_instead_of_repaired():
    prepared = _prepared()
    body = _body(prepared)
    prepared['user_prompt'] += '\nUnpinned content'
    with pytest.raises(ValueError, match='PROMPT_PAYLOAD_DRIFT'):
        constrain_request(prepared, body)
    prepared = _prepared()
    body['contents'][0]['parts'][0]['text'] += '\nchanged'
    with pytest.raises(ValueError, match='REQUEST_PROMPT_DRIFT'):
        constrain_request(prepared, body)
    body = _body(prepared)
    _schema(body)['properties']['claims']['items']['properties']['text']['type'] = 'number'
    with pytest.raises(ValueError, match='RESPONSE_SCHEMA_DRIFT'):
        constrain_request(prepared, body)
    body = constrain_request(prepared, _body(prepared))
    _ids_schema(body)['enum'].append('fabricated')
    with pytest.raises(ValueError, match='RESPONSE_SCHEMA_DRIFT'):
        constrain_request(prepared, body)


def test_schema_scalar_type_drift_is_not_normalized_by_python_boolean_equality():
    prepared = _prepared()
    body = _body(prepared)
    _schema(body)['additionalProperties'] = 0
    with pytest.raises(ValueError, match='RESPONSE_SCHEMA_DRIFT'):
        constrain_request(prepared, body)


def test_empty_catalog_is_abstain_only_without_empty_enum_or_fake_sentinel():
    prepared = _prepared()
    prepared['source_catalog'] = {}
    prepared['evidence_payload']['citation_index'] = []
    _refresh(prepared)
    output = constrain_request(prepared, _body(prepared))
    schema = _schema(output)
    jsonschema.Draft202012Validator.check_schema(schema)
    assert schema['properties']['status']['enum'] == ['ABSTAIN']
    assert schema['properties']['claims']['maxItems'] == 0
    assert 'enum' not in _ids_schema(output)
    raw = {'status': 'ABSTAIN', 'claims': []}
    jsonschema.validate(raw, schema)
    assert parse_id_answer(raw, prepared)['status'] == 'ABSTAIN'
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({'status': 'ANSWER', 'claims': []}, schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({'status': 'ABSTAIN', 'claims': [
            {'text': 'invented', 'source_ids': ['sentinel']}]}, schema)
    # Projection must precede constraining: old projection strips maxItems=0,
    # but cannot make ANSWER possible, and the old parser rejects any claims.
    projected = provider_schema(schema)
    assert projected['properties']['status']['enum'] == ['ABSTAIN']
    invalid = {'status': 'ABSTAIN', 'claims': [{'text': 'invented', 'source_ids': ['sentinel']}]}
    assert parse_id_answer(invalid, prepared)['status'] == 'CITATION_INVALID_DRAFT'
    assert constraint_record(prepared, output)['allowed_source_id_count'] == 0


def test_deterministic_constraint_record_has_exact_counts_hash_and_utf8_schema_size():
    prepared = _prepared()
    body = constrain_request(prepared, _body(prepared))
    record = constraint_record(prepared, body)
    assert record['allowed_source_id_count'] == record['citation_index_count'] == record['source_catalog_count'] == 16
    assert record['allowed_source_ids_sha256'] == _hash(_ids_schema(body)['enum'])
    assert record['response_schema_sha256'] == _hash(_schema(body))
    assert record['serialized_schema_bytes'] > 0
    assert not record['aliases_used'] and not record['source_text_changed'] and not record['response_repair_used']
    assert record == constraint_record(prepared, deepcopy(body))
    with pytest.raises(ValueError, match='REQUEST_NOT_CONSTRAINED'):
        constraint_record(prepared, _body(prepared))
