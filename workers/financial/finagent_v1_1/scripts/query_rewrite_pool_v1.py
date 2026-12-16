"""Research-only original-plus-one-query fusion around the unchanged V4 scorer.

The accepted scorer is max40. Its metadata/query feature extraction uses the
full metadata catalog; candidate score deltas do not depend on pool membership.
This adapter therefore calls that exact scorer on batches of at most forty,
then restores its exact global tie key. No frozen source/global policy is
modified, no candidate is truncated and no new source metadata is inferred.

This is a new max80 query-fusion experiment, not historical exact retrieval.
"""
from copy import deepcopy
import math

try:
    from scripts import source_partial_period_relation_v3 as source_ranker
except ModuleNotFoundError:
    import source_partial_period_relation_v3 as source_ranker


RULE_VERSION = 'original_plus_one_aux_query_pool_v1'
POLICY = {
    'classification': 'RESEARCH_QUERY_FUSION_NOT_FROZEN_EXACT_MAX40',
    'original_query_weight': 2 / 3,
    'auxiliary_query_weight': 1 / 3,
    'maximum_original_pool': 40,
    'maximum_auxiliary_pool': 40,
    'maximum_union_pool': 80,
    'source_scorer_batch_limit': 40,
    'source_scorer': 'source_partial_period_relation_v3',
    'source_metadata_requirement_query': 'ORIGINAL_QUESTION',
    'top_k': 5,
    'original_pool_truncated': False,
    'tie_break': ['source_rerank_score_desc', 'weighted_rrf_score_desc',
                  'best_component_rank_across_branches_asc', 'canonical_corpus_position_asc',
                  'weighted_pool_input_index_asc'],
}


def _require(condition, message):
    if not condition:
        raise ValueError('QUERY_REWRITE_POOL: ' + message)


def _check_pool(pool, *, branch):
    _require(isinstance(pool, list), branch + ' pool must be a list')
    _require(len(pool) <= 40, branch + ' pool exceeds max40')
    identities, positions = set(), set()
    for entry in pool:
        _require(isinstance(entry, dict), branch + ' entry must be a mapping')
        identity, position, score = entry.get('chunk_id'), entry.get('position'), entry.get('rrf_score')
        _require(isinstance(identity, str) and identity and identity not in identities,
                 branch + ' duplicate or invalid chunk ID')
        _require(type(position) is int and position >= 0 and position not in positions,
                 branch + ' duplicate or invalid corpus position')
        _require(type(score) in (int, float) and math.isfinite(score), branch + ' finite RRF score required')
        for name in ('dense_rank', 'bm25_rank', '_best_rank'):
            value = entry.get(name)
            _require(value is None or type(value) is int and value >= 1, branch + ' invalid component rank')
        identities.add(identity)
        positions.add(position)


def _best(entry):
    values = [entry.get(name) for name in ('dense_rank', 'bm25_rank', '_best_rank')]
    return min((value for value in values if type(value) is int), default=10**9)


def _branch_proof(entry, rank):
    if entry is None:
        return None
    return {'rrf_rank': rank, 'rrf_score': entry['rrf_score'], 'position': entry['position'],
            **{key: deepcopy(entry.get(key)) for key in
               ('dense_rank', 'bm25_rank', 'dense_score', 'bm25_score', '_best_rank')}}


def fuse_query_pools(original_pool, auxiliary_pool):
    """Keep the complete union and raw branch score/rank lineage; no sources I/O."""
    _check_pool(original_pool, branch='original')
    _check_pool(auxiliary_pool, branch='auxiliary')
    original = {row['chunk_id']: (row, index) for index, row in enumerate(original_pool, 1)}
    auxiliary = {row['chunk_id']: (row, index) for index, row in enumerate(auxiliary_pool, 1)}
    ids = list(dict.fromkeys([*original, *auxiliary]))
    _require(len(ids) <= POLICY['maximum_union_pool'], 'complete union exceeds max80')
    by_position, fused, provenance = {}, [], {}
    for union_index, identity in enumerate(ids):
        left, left_rank = original.get(identity, (None, None))
        right, right_rank = auxiliary.get(identity, (None, None))
        seed = left if left is not None else right
        position = seed['position']
        _require(left is None or right is None or left['position'] == right['position'],
                 'same chunk ID has different canonical positions')
        _require(position not in by_position or by_position[position] == identity,
                 'different chunk IDs have the same canonical position')
        by_position[position] = identity
        left_score = 0.0 if left is None else left['rrf_score']
        right_score = 0.0 if right is None else right['rrf_score']
        score = POLICY['original_query_weight'] * left_score + POLICY['auxiliary_query_weight'] * right_score
        entry = deepcopy(seed)
        entry.update(rrf_score=score, _best_rank=min(_best(left or {}), _best(right or {})))
        proof = {'chunk_id': identity, 'position': position, 'first_seen_union_index': union_index,
                 'original': _branch_proof(left, left_rank), 'auxiliary': _branch_proof(right, right_rank),
                 'weighted_rrf_score': score, 'seed_native_fields_branch': 'original' if left is not None else 'auxiliary'}
        provenance[identity] = proof
        fused.append(entry)
    fused.sort(key=lambda entry: (-entry['rrf_score'], entry['_best_rank'], entry['position'],
                                  provenance[entry['chunk_id']]['first_seen_union_index']))
    for rank, entry in enumerate(fused, 1):
        provenance[entry['chunk_id']]['weighted_pool_rank'] = rank
    return fused, [provenance[entry['chunk_id']] for entry in fused]


def _rerank_complete_union(question, pool, metadata):
    """Reuse exact independent score deltas, then globally restore V4 ordering."""
    _require(len(pool) <= POLICY['maximum_union_pool'], 'union exceeds max80')
    _require(source_ranker.base.POLICY['maximum_pool_size'] == POLICY['source_scorer_batch_limit'],
             'accepted scorer batch bound changed')
    traces, features = {}, None
    # Even an empty pool delegates source metadata/question validation upstream.
    offsets = range(0, len(pool), 40) if pool else (0,)
    for offset in offsets:
        batch = pool[offset:offset + 40]
        result = source_ranker.rerank_partial_period(question, pool=batch, metadata=metadata)
        if features is None:
            features = result['query_features']
        _require(result['query_features'] == features, 'source query features depend on batch membership')
        for trace in result['trace']:
            item = deepcopy(trace)
            item['original_rank'] += offset
            traces[item['chunk_id']] = item
    _require(set(traces) == {entry['chunk_id'] for entry in pool}, 'source scorer changed union membership')
    def key(index):
        entry = pool[index]
        return (-traces[entry['chunk_id']]['rerank_score'], -entry['rrf_score'],
                _best(entry), entry['position'], index)
    order = sorted(range(len(pool)), key=key)
    ranking = [pool[index] for index in order]
    ordered_trace = []
    for rank, entry in enumerate(ranking, 1):
        trace = traces[entry['chunk_id']]
        trace['reranked_rank'] = rank
        ordered_trace.append(trace)
    return {'rule_version': RULE_VERSION, 'ranking': ranking,
            'top5_ids': [entry['chunk_id'] for entry in ranking[:5]], 'trace': ordered_trace,
            'query_features': features, 'catalog_sha256': metadata['catalog_sha256'],
            'source_ranking_policy': deepcopy(source_ranker.base.POLICY),
            'adapter_policy': deepcopy(POLICY), 'pool_permutation_preserved': True,
            'original_pool_values_unchanged': True, 'question_used_to_assign_source_metadata': False,
            'source_score_method': 'UNCHANGED_V4_INDEPENDENT_MAX40_BATCHES_GLOBAL_TIE_MERGE'}


def rerank_original_and_auxiliary(question, *, original_pool, metadata,
                                  auxiliary_pool=None, auxiliary_valid=True):
    """Return exact original arm and independent max80 experimental candidate.

    ``auxiliary_valid=False`` means the question-only rewrite validator rejected
    the rewrite; no auxiliary pool is inspected and the accepted original arm
    is returned unchanged. Malformed pools from a supposedly valid retrieval
    are integrity failures, not a hidden success fallback.
    """
    _require(type(auxiliary_valid) is bool, 'auxiliary_valid must be an explicit bool')
    _check_pool(original_pool, branch='original')
    before_original, before_metadata = deepcopy(original_pool), deepcopy(metadata)
    original = source_ranker.rerank_partial_period(question, pool=original_pool, metadata=metadata)
    if not auxiliary_valid or auxiliary_pool is None or auxiliary_pool == []:
        reason = ('REWRITE_INVALID' if not auxiliary_valid else
                  'AUXILIARY_MISSING' if auxiliary_pool is None else 'AUXILIARY_EMPTY')
        return {'rule_version': RULE_VERSION, 'original': original, 'candidate': original,
                'fused_pool': original_pool, 'fusion_provenance': [],
                'auxiliary_used': False, 'fallback_reason': reason, 'adapter_policy': deepcopy(POLICY)}
    before_auxiliary = deepcopy(auxiliary_pool)
    pool, provenance = fuse_query_pools(original_pool, auxiliary_pool)
    candidate = _rerank_complete_union(question, pool, metadata)
    _require(original_pool == before_original and auxiliary_pool == before_auxiliary
             and metadata == before_metadata, 'caller inputs mutated')
    return {'rule_version': RULE_VERSION, 'original': original, 'candidate': candidate,
            'fused_pool': pool, 'fusion_provenance': provenance,
            'auxiliary_used': True, 'fallback_reason': None, 'adapter_policy': deepcopy(POLICY)}
