"""Pure request constraint over the exact canonical source IDs shown to the model.

Apply after the existing provider_schema projection and before request hashing or
token estimation. There is no response processing, source selection, answer
construction, retry, ID alias, or change to the financial policy here.
"""

from copy import deepcopy
import hashlib
import json


VERSION = 'finite_input_citation_ids_v2'
_PROMPT_MARKER = '\n\nRAG EVIDENCE TOP-5 VÀ CITATION INDEX:\n'
_INDEX_FIELDS = ('source_type', 'page', 'table_id', 'row', 'col')


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _contracts():
    # The live engine loads its pinned scripts as top-level modules. Repository
    # tests import the same unmodified files through the scripts namespace.
    try:
        import source_id_contract_v1 as contract
        from source_provider_schema_v1 import provider_schema
    except ModuleNotFoundError:
        from scripts import source_id_contract_v1 as contract
        from scripts.source_provider_schema_v1 import provider_schema
    return contract, provider_schema


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_json(value).encode('utf8')).hexdigest()


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, 'FINITE_IDS_PROMPT_DUPLICATE_JSON_KEY')
        result[key] = value
    return result


def _allowed_ids(prepared):
    contract, _ = _contracts()
    contract.validate_prepared_input(prepared)
    payload = prepared.get('evidence_payload')
    _require(type(payload) is dict, 'FINITE_IDS_MISSING_EVIDENCE_PAYLOAD')
    index = payload.get('citation_index')
    _require(type(index) is list, 'FINITE_IDS_INVALID_CITATION_INDEX')
    catalog = prepared['source_catalog']
    _require(len(index) == len(catalog), 'FINITE_IDS_INDEX_CATALOG_MISMATCH')
    ids, seen = [], set()
    for entry in index:
        _require(type(entry) is dict, 'FINITE_IDS_INVALID_INDEX_ENTRY')
        sid = entry.get('source_id')
        _require(type(sid) is str and sid in catalog, 'FINITE_IDS_INDEX_CATALOG_MISMATCH')
        _require(sid not in seen, 'FINITE_IDS_DUPLICATE_INDEX_ID')
        ids.append(sid)
        seen.add(sid)
        source = catalog[sid]
        _require(all(key in entry and type(entry[key]) is type(source.get(key))
                     and entry[key] == source.get(key) for key in _INDEX_FIELDS),
                 'FINITE_IDS_INDEX_LOCATOR_DRIFT')
        _require(('text' in entry) != ('text_location' in entry),
                 'FINITE_IDS_INDEX_TEXT_REPRESENTATION')
        if 'text' in entry:
            _require(entry['text'] == source['text'], 'FINITE_IDS_INDEX_TEXT_DRIFT')
        else:
            # Actual preparer references raw Top5 text for CHUNK_PAGE and TABLE.
            # Do not follow arbitrary locators or infer a replacement source.
            evidence = payload.get('evidence_top5')
            _require(type(evidence) is list and all(type(hit) is dict for hit in evidence),
                     'FINITE_IDS_INVALID_EVIDENCE')
            matches = [hit for hit in evidence
                       if entry['text_location'] == 'evidence_id=' + str(hit.get('evidence_id')) + '.text']
            _require(len(matches) == 1, 'FINITE_IDS_INDEX_TEXT_LOCATION_DRIFT')
            hit = matches[0]
            origin = hit.get('evidence_id')
            raw = hit.get('text')
            raw_source = catalog.get(origin, {})
            _require(type(raw) is str and raw_source.get('text') == raw
                     and raw_source.get('locator_precision') == 'CHUNK_PAGE'
                     and hit.get('page') == source['page'] == raw_source.get('page')
                     and origin in source.get('origin_chunk_ids', []),
                     'FINITE_IDS_INDEX_TEXT_LOCATION_DRIFT')
            precision = source['locator_precision']
            _require((precision == 'CHUNK_PAGE' and origin == sid and raw == source['text'])
                     or (precision == 'TABLE' and source['text'] in raw),
                     'FINITE_IDS_INDEX_TEXT_LOCATION_DRIFT')
    _require(seen == set(catalog), 'FINITE_IDS_INDEX_CATALOG_MISMATCH')
    question = payload.get('question')
    _require(type(question) is str and bool(question.strip()), 'FINITE_IDS_INVALID_QUESTION')
    prefix = 'CÂU HỎI:\n' + question + _PROMPT_MARKER
    prompt = prepared.get('user_prompt')
    _require(type(prompt) is str and len(prompt) <= contract.MAX_PREPARED_CHARS
             and prompt.startswith(prefix), 'FINITE_IDS_PROMPT_PAYLOAD_DRIFT')
    try:
        shown_payload = json.loads(prompt[len(prefix):], object_pairs_hook=_unique_pairs)
        # Saved prepared_request JSON sorts object keys. Compare exact JSON
        # values, including scalar types, rather than reserializing insertion
        # order. The original prompt bytes are carried forward unchanged.
        equal_payload = _json(shown_payload) == _json(payload)
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError('FINITE_IDS_PROMPT_PAYLOAD_DRIFT') from None
    _require(equal_payload, 'FINITE_IDS_PROMPT_PAYLOAD_DRIFT')
    return ids


def _schema(body):
    _require(type(body) is dict, 'FINITE_IDS_INVALID_REQUEST')
    try:
        text_format = body['generationConfig']['responseFormat']['text']
        schema = text_format['schema']
    except (KeyError, TypeError):
        raise ValueError('FINITE_IDS_INVALID_RESPONSE_FORMAT') from None
    _require(type(text_format) is dict and text_format.get('mimeType') == 'APPLICATION_JSON'
             and type(schema) is dict, 'FINITE_IDS_INVALID_RESPONSE_FORMAT')
    return schema


def _constrained_schema(schema, ids):
    contract, project = _contracts()
    try:
        actual = _json(schema)
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError('FINITE_IDS_RESPONSE_SCHEMA_DRIFT') from None
    # Accept exactly the old application or transport schema, including an
    # already-correct constraint for idempotence. Do not overwrite stale enums.
    for baseline in (contract.RESPONSE_SCHEMA, project(contract.RESPONSE_SCHEMA)):
        constrained = deepcopy(baseline)
        if ids:
            constrained['properties']['claims']['items']['properties']['source_ids']['items']['enum'] = list(ids)
        else:
            # Empty enums are invalid/unsupported. No sentinel ID is fabricated.
            constrained['properties']['status']['enum'] = ['ABSTAIN']
            constrained['properties']['claims']['maxItems'] = 0
        if actual in (_json(baseline), _json(constrained)):
            return constrained
    raise ValueError('FINITE_IDS_RESPONSE_SCHEMA_DRIFT')


def constrain_request(prepared, body):
    """Copy a C4 request and restrict source_ids to the exact shown input IDs.

    Reject mismatches before provider access. An empty catalog only permits
    ABSTAIN with no claims. Both arguments remain untouched. Downstream callers
    must retain parse_id_answer and canonical-source validation unchanged.
    """
    ids = _allowed_ids(prepared)
    _require(type(body) is dict and body.get('contents') == [
        {'role': 'user', 'parts': [{'text': prepared['user_prompt']}]}],
        'FINITE_IDS_REQUEST_PROMPT_DRIFT')
    constrained = _constrained_schema(_schema(body), ids)
    output = deepcopy(body)
    output['generationConfig']['responseFormat']['text']['schema'] = constrained
    return output


def constraint_record(prepared, constrained_body):
    """Deterministic provenance for a final constrained request; no token claim."""
    checked = constrain_request(prepared, constrained_body)
    _require(checked == constrained_body, 'FINITE_IDS_REQUEST_NOT_CONSTRAINED')
    ids = [entry['source_id'] for entry in prepared['evidence_payload']['citation_index']]
    schema = _schema(constrained_body)
    return {
        'version': VERSION,
        'allowed_source_id_count': len(ids),
        'citation_index_count': len(prepared['evidence_payload']['citation_index']),
        'source_catalog_count': len(prepared['source_catalog']),
        'allowed_source_ids_sha256': _hash(ids),
        'response_schema_sha256': _hash(schema),
        'serialized_schema_bytes': len(_json(schema).encode('utf8')),
        'empty_catalog_abstain_only': not ids,
        'aliases_used': False,
        'source_text_changed': False,
        'response_repair_used': False,
    }
