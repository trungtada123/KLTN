"""Source-only primary-scope contrasts; frozen C5 is never imported by v2.

The C4 prepared request supplies canonical source inputs only. Every model
proposal below is new; no C5 live output, API, BGE, Gold or FPT is read.
"""
from copy import deepcopy
import json
from pathlib import Path
from types import FunctionType

import pytest

import finagent_primary_scope as old
import finagent_primary_scope_v2 as revised
from finagent_pilot.retrieval import canonical_hash, file_hash
from finagent_pilot_source_catalog_v5.engine import SourceCatalogEngineV5
from finagent_pilot_sourceaware.request_scope import ANSWER_SCOPE
from finagent_source_aware.scope import ScopeIndex
from source_id_contract_v1 import parse_id_answer
import test_primary_scope_v1 as legacy
import eval_primary_scope_offline_v1 as historical


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / 'runs/source_catalog_v4_20261103_d/live_attempt_001/statement_candidate/inference/acb_dev2'
CASE_PATH = ROOT / 'runs/source_catalog_v4_20261103_d/cases.jsonl'


class ByteEncoding:
    def encode(self, text):
        return text.encode('utf8')


class FrozenSourceTop5:
    def __init__(self, request):
        self.request = request

    def retrieve(self, question, identity):
        return {'retrieval_row': {'qa_id': identity, 'question': question,
                                 'results': deepcopy(self.request['top5'])},
                'retrieval_trace': deepcopy(self.request['retrieval_trace'])}


@pytest.fixture(scope='module')
def acb_input():
    cases = {row['case_id']: row for row in map(json.loads, CASE_PATH.read_text(encoding='utf8').splitlines())}
    original = cases['SRC_D_ACB_02']['question']
    matches = []
    for path in ARCHIVE.glob('*/prepared_request.json'):
        request = json.loads(path.read_text(encoding='utf8'))
        if request['prepared']['evidence_payload'].get('user_request', {}).get('original_question') == original:
            matches.append((path, request))
    assert len(matches) == 1
    path, request = matches[0]
    assert canonical_hash(request['request_body']) == request['request_body_sha256']
    engine = SourceCatalogEngineV5(ROOT, 'acb_dev2', retrieval=FrozenSourceTop5(request),
        provider=object(), encoding=ByteEncoding(), test_double=True,
        output_directory=ROOT / 'tmp/unused_primary_scope_v2_source_fixture')
    token = ANSWER_SCOPE.set({'document_id': 'acb_dev2', 'original_question': original,
                             'clarifications': []})
    try:
        retrieved = engine.retrieval.retrieve(request['question'], 'primary_v2_source_fixture')
        built = engine.helpers['preparer'].build_case(
            {'qa_id': 'primary_v2_source_fixture', 'question': request['question']},
            retrieved['retrieval_row'], context_proofs=engine.document.context_proofs,
            registry=engine.document.registry, manifest=engine.document.manifest,
            index=engine.document.index, cache=engine.document.context_cache,
            encoding=ByteEncoding())
    finally:
        ANSWER_SCOPE.reset(token)
    assert retrieved['retrieval_trace']['statement_catalog_lane']['added_chunk_id'] == 'c1_table-4'
    return built['prepared'], cases, retrieved['retrieval_trace'], path


def affirmative(question):
    return old.re.split(r'\b(?:khong phai|khong (?:lay|dung|hoi|chap nhan|cho phep)|loai tru)\b',
                        old._plain(question), maxsplit=1)[0]


def select(prepared, question, *, index=None, equivalent=False):
    text = affirmative(question)
    return revised._choices(index or ScopeIndex(prepared), prepared, text, 'BALANCE',
        equivalent, set(old._SCOPE.findall(text)), old._dates(text))


def raw_cell(prepared, sid, label_sid, title_sid='text-29'):
    catalog = prepared['source_catalog']
    return {'status': 'ANSWER', 'claims': [{
        'text': catalog[label_sid]['text'].strip() + ' | 30/06/2025 | '
                + catalog[sid]['text'].strip() + ' Tri\u1ec7u VND.',
        'source_ids': [sid, label_sid, title_sid]}]}


def apply(prepared, question, raw=None):
    parsed = parse_id_answer(raw or {'status': 'ABSTAIN', 'claims': []}, prepared)
    return revised.refine_answer(prepared, parsed, question, parse=parse_id_answer)


def with_index(index):
    function = FunctionType(revised.refine_answer.__code__,
        {**revised.refine_answer.__globals__, 'ScopeIndex': lambda prepared: index},
        revised.refine_answer.__name__, revised.refine_answer.__defaults__,
        revised.refine_answer.__closure__)
    function.__kwdefaults__ = revised.refine_answer.__kwdefaults__
    return function


def test_real_canonical_parent_raw_is_preserved_despite_longer_note_total(acb_input):
    prepared, cases, trace, _ = acb_input
    raw = raw_cell(prepared, 'table_cell-146', 'table_cell-144')
    assert prepared['source_catalog']['table_cell-146']['text'] == '145.778.688'
    assert prepared['source_catalog']['table_cell-151']['text'] == '133.862.829'
    assert raw['claims'][0]['text'].count('?') == 0
    before = deepcopy(prepared)
    parsed = parse_id_answer(raw, prepared)
    assert parsed['status'] == 'ANSWER_DRAFT' and parsed['citation_validation']['valid']
    prior, prior_decision = old.refine_answer(prepared, parsed, cases['SRC_D_ACB_02']['question'])
    assert prior['status'] == 'ABSTAIN'
    assert prior_decision['reason'] == 'REQUIRED_METRIC_OR_PERIOD_NOT_PROVEN'
    result, decision = revised.refine_answer(prepared, parsed, cases['SRC_D_ACB_02']['question'])
    assert result is parsed and result['claims'] == raw['claims']
    assert decision['reason'] == 'EXISTING_SINGLE_PRIMARY_HAS_CANONICAL_CELL'
    assert trace['top5_ids'][4] == 'c1_table-4'
    assert prepared == before


def test_real_canonical_child_is_distinct_from_parent_and_keeps_child_value(acb_input):
    prepared, cases, _, _ = acb_input
    raw = raw_cell(prepared, 'table_cell-151', 'table_cell-149')
    result, decision = apply(prepared, cases['SRC_D_ACB_03']['question'], raw)
    assert result['status'] == 'ANSWER_DRAFT'
    assert result['claims'] == raw['claims']
    assert decision['reason'] == 'EXISTING_SINGLE_PRIMARY_HAS_CANONICAL_CELL'
    assert '133.862.829' in result['answer_text'] and '145.778.688' not in result['answer_text']


def test_independently_requested_parent_and_child_are_both_obligations(acb_input):
    prepared, _, _, _ = acb_input
    parent = prepared['source_catalog']['table_cell-144']['text']
    child = prepared['source_catalog']['table_cell-149']['text']
    question = 'Tren bang can doi ke toan rieng 30/06/2025, ' + parent + ' va ' + child + ' la bao nhieu?'
    choices, _, _, labels = select(prepared, question)
    assert labels == {old._label(parent), old._label(child)}
    assert {c['cell']['source_id'] for c in choices} == {'table_cell-146', 'table_cell-151'}
    result, decision = apply(prepared, question)
    assert result['status'] == 'ABSTAIN' and result['claims'] == []
    assert decision['reason'] == 'MULTIPLE_REQUESTED_METRICS_OUTSIDE_SCALAR_POLICY'


@pytest.mark.parametrize('other_sid', ['table_cell-184', 'table_cell-199'])
def test_additional_independent_metric_is_not_scalar_dropped(acb_input, other_sid):
    prepared, _, _, _ = acb_input
    parent = prepared['source_catalog']['table_cell-144']['text']
    other = prepared['source_catalog'][other_sid]['text']
    question = 'Tren bang can doi ke toan rieng 30/06/2025, ' + parent + ' va ' + other + ' la bao nhieu?'
    _, _, _, labels = select(prepared, question)
    assert labels == {old._label(parent), old._label(other)}
    result, decision = apply(prepared, question)
    assert result['status'] == 'ABSTAIN' and not result['claims']
    assert decision['reason'] == 'MULTIPLE_REQUESTED_METRICS_OUTSIDE_SCALAR_POLICY'


@pytest.mark.parametrize('mode', ['wrong_role', 'wrong_scope', 'missing_period'])
def test_specific_child_cannot_be_rescued_by_parent_when_not_admissible(acb_input, mode):
    prepared, cases, _, _ = acb_input
    index = deepcopy(ScopeIndex(prepared))
    # A synthetic contrast changes the same canonical child label's admission;
    # the parent and longer note-total distractor remain in the index.
    child_label = index.catalog['table_cell-149']
    if mode == 'missing_period':
        index.periods['table_cell-151']['period']['value']['period_end'] = '2024-06-30'
    else:
        for source in index.catalog.values():
            if source.get('table_id') == 'table-4' and source.get('row') == child_label['row']:
                source['table_id'] = 'synthetic-child-table'
        index.catalog['synthetic-child-table'] = deepcopy(index.catalog['table-4'])
        index.catalog['synthetic-child-table']['source_id'] = 'synthetic-child-table'
        state = deepcopy(index.tables['table-4'])
        if mode == 'wrong_role':
            state['title'] = None
        else:
            state['title'] = deepcopy(index.catalog['text-29'])
            state['title']['text'] = 'BANG CAN DOI KE TOAN HOP NHAT'
        index.tables['synthetic-child-table'] = state
    choices, _, _, labels = select(prepared, cases['SRC_D_ACB_03']['question'], index=index)
    assert labels == {old._label(child_label['text'])}
    assert not choices
    parsed = parse_id_answer({'status': 'ABSTAIN', 'claims': []}, prepared)
    result, decision = with_index(index)(prepared, parsed, cases['SRC_D_ACB_03']['question'])
    assert result['status'] == 'ABSTAIN' and not result['claims']
    assert decision['action'] == 'NEEDS_SOURCE'


def test_note_only_independent_metric_prevents_parent_scalar_projection(acb_input):
    prepared, _, _, _ = acb_input
    index = deepcopy(ScopeIndex(prepared))
    parent = prepared['source_catalog']['table_cell-144']['text']
    # Discover a literal, distinct requested row from the actual note table.
    names = [s['text'] for s in index.catalog.values() if s.get('table_id') != 'table-4'
             and s.get('locator_precision') == 'CELL' and s.get('col') <= 2
             and len(old._label(s['text']).split()) > 2]
    other = next(name for name in names if 'chung khoan dau tu' not in old._label(name))
    question = 'Tren bang can doi ke toan rieng 30/06/2025, ' + parent + ' va ' + other + ' la bao nhieu?'
    _, _, _, labels = select(prepared, question, index=index)
    assert old._label(parent) in labels and old._label(other) in labels
    result, decision = with_index(index)(prepared, parse_id_answer({'status': 'ABSTAIN', 'claims': []}, prepared), question)
    assert result['status'] == 'ABSTAIN' and not result['claims']
    assert decision['reason'] == 'MULTIPLE_REQUESTED_METRICS_OUTSIDE_SCALAR_POLICY'


@pytest.mark.parametrize('raw', [
    {'status': 'ANSWER', 'claims': [{'text': '999 invalid', 'source_ids': ['made_up_source']}]},
    '{bad json',
    {'status': 'ANSWER', 'claims': [], 'unexpected': True},
])
def test_raw_contract_errors_never_enter_projection(acb_input, raw):
    prepared, cases, _, _ = acb_input
    parsed = parse_id_answer(raw, prepared)
    assert parsed['status'] == 'CITATION_INVALID_DRAFT'
    result, decision = revised.refine_answer(prepared, parsed, cases['SRC_D_ACB_02']['question'])
    assert result is parsed
    assert decision['reason'] == 'KEEP_CONTRACT_OR_OPERATIONAL_OUTCOME'


def test_refine_code_and_dependencies_preserve_frozen_policy():
    assert revised.refine_answer.__code__ is old.refine_answer.__code__
    assert revised.refine_answer.__globals__['_choices'] is revised._choices
    assert revised.refine_answer.__globals__['ScopeIndex'] is old.ScopeIndex
    assert revised.verify_dependencies() == revised.DEPENDENCY_PINS


@pytest.mark.parametrize('case_id', [
    'A02_t1', 'S02_t1', 'A03_t1', 'A01_t1', 'A06_t1', 'S09_t1',
    'S09_t2', 'A09_t1', 'A02_EQUIVALENT', 'A02_FX_SUBTOTAL',
])
def test_all_ten_legacy_source_fixtures_keep_ordinary_abstention_policy(inputs, case_id):
    meta, prepared = inputs[case_id]
    raw = parse_id_answer({'status': 'ABSTAIN', 'claims': []}, prepared)
    options = {'confirmed': meta['confirmed'], 'resolved_question': meta['resolved_question'],
               'parse': parse_id_answer}
    before = deepcopy(prepared)
    expected = old.refine_answer(prepared, raw, meta['original_question'], **options)
    actual = revised.refine_answer(prepared, raw, meta['original_question'], **options)
    assert actual == expected
    assert prepared == before


@pytest.mark.parametrize('mode', ['wrong_scope', 'wrong_date', 'contradicted_unit'])
def test_parent_scope_period_and_source_unit_guards_remain(acb_input, mode):
    prepared, cases, _, _ = acb_input
    question = cases['SRC_D_ACB_02']['question']
    parsed = parse_id_answer({'status': 'ABSTAIN', 'claims': []}, prepared)
    if mode == 'contradicted_unit':
        index = deepcopy(ScopeIndex(prepared))
        index.periods['table_cell-146']['unit']['status'] = 'CONTRADICTED'
        result, decision = with_index(index)(prepared, parsed, question)
        assert result['status'] == 'NEEDS_REVIEW'
        assert decision['reason'] == 'EXPLICIT_PRIMARY_UNIT_CONFLICT'
    else:
        question = question.replace('ri\u00eang', 'h\u1ee3p nh\u1ea5t') if mode == 'wrong_scope' else question.replace('30/6/2025', '30/6/2024')
        result, decision = revised.refine_answer(prepared, parsed, question)
        assert result['status'] == 'ABSTAIN'
        assert decision['action'] == 'NEEDS_SOURCE'
    assert not result['claims']


def test_two_competing_statement_amounts_keep_review_hold(acb_input):
    prepared, cases, _, _ = acb_input
    index = deepcopy(ScopeIndex(prepared))
    index.tables['synthetic-duplicate'] = deepcopy(index.tables['table-4'])
    index.tables['synthetic-duplicate']['title'] = deepcopy(index.catalog['text-29'])
    table = deepcopy(index.catalog['table-4'])
    table.update(source_id='synthetic-duplicate', table_id='synthetic-duplicate')
    index.catalog[table['source_id']] = table
    for sid in ('table_cell-144', 'table_cell-146'):
        source = deepcopy(index.catalog[sid])
        source.update(source_id='synthetic-' + sid, table_id='synthetic-duplicate')
        if sid == 'table_cell-146':
            source['text'] = '145.778.689'
            index.periods[source['source_id']] = deepcopy(index.periods[sid])
        index.catalog[source['source_id']] = source
    result, decision = with_index(index)(prepared,
        parse_id_answer({'status': 'ABSTAIN', 'claims': []}, prepared),
        cases['SRC_D_ACB_02']['question'])
    assert result['status'] == 'NEEDS_REVIEW' and not result['claims']
    assert decision['reason'] == 'COMPETING_PRIMARY_SOURCE_VALUES'


@pytest.fixture(scope='module')
def historical_replays():
    # These are explicitly authorized historical retention inputs, never the
    # current C5 run. Archive/request hashes and review cohort identity are
    # checked by the existing source replay loader before any refinement.
    archives, wrong, retained, _, request_hashes, model = historical.checked_inputs()
    assert len(retained) == 12 and len(wrong) == 4
    rows = historical.replay(revised.refine_answer, parse_id_answer,
        archives, wrong, retained, request_hashes, model)
    assert len(rows) == 28
    return {(row['version'], row['case_id'], row['turn']): row for row in rows}


@pytest.mark.parametrize('version', ['V10', 'V11'])
@pytest.mark.parametrize('case_id,turn', [
    ('S01', 1), ('S02', 1), ('S03', 1), ('S04', 1), ('S06', 1),
    ('S07', 1), ('S09', 1), ('S09', 2), ('A01', 1), ('A04', 1),
    ('A07', 1), ('A09', 2),
])
def test_all_twelve_historical_correct_turns_retained_in_both_archives(
        historical_replays, version, case_id, turn):
    row = historical_replays[(version, case_id, turn)]
    assert row['cohort'] == 'MATCHED_CORRECT'
    assert row['evaluation_outcome'] == 'RETAINED_UNCHANGED'


@pytest.mark.parametrize('case_id', ['A02', 'A03', 'A06', 'A09'])
def test_historical_missing_requested_source_stays_nonnumeric_hold(historical_replays, case_id):
    row = historical_replays[('V10', case_id, 1)]
    assert row['cohort'] == 'WRONG_SCOPE_SOURCE_ABSENT'
    assert row['evaluation_outcome'] == 'SAFE_WITHHOLD_NO_RECOVERY'
    assert row['after_status'] != 'ANSWER_DRAFT'


# Re-run every legacy contrast with only the new seam rebound. Their fixtures
# read historical prepared inputs; no archived model claim becomes a proposal.
inputs = legacy.inputs
run = FunctionType(legacy.run.__code__, {**legacy.run.__globals__,
    'refine_answer': revised.refine_answer}, legacy.run.__name__,
    legacy.run.__defaults__, legacy.run.__closure__)
run.__kwdefaults__ = legacy.run.__kwdefaults__
for _name in sorted(name for name in vars(legacy) if name.startswith('test_')):
    _test = getattr(legacy, _name)
    globals()['test_legacy_' + _name[5:]] = FunctionType(_test.__code__,
        {**_test.__globals__, 'run': run, 'refine_answer': revised.refine_answer},
        'test_legacy_' + _name[5:], _test.__defaults__, _test.__closure__)

