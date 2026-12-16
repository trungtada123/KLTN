"""Offline, post-joint-lock audit of the fixed control Dense20 U BM2520 pool.

No inference, model loading, network, source/Gold writes, or reranker tuning.
Gold bits retain exact frozen Phase6 evidence-target semantics.
"""
import argparse
import copy
from datetime import datetime, timezone
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import sys

OWN = Path(__file__).resolve().parents[1]
PROJECT = OWN.parent
SOURCE = OWN / 'runs/context_retrieval_microbatch1_20261027_b'
DESTINATION = OWN / 'runs/pool_ceiling_audit_20261027_a'
LOCK_SHA256 = 'f7ae5c79999d45e52d069ee3e1434c0a5097950a17d3cdffd8a6a35a12d81b47'
DATASETS = ('sawaco_dev', 'acb_dev2', 'hpg_dev3')
sys.dont_write_bytecode = True
sys.path.insert(0, str(OWN / 'src'))


def require(ok, message):
    if not ok:
        raise ValueError('POOL_CEILING_AUDIT: ' + message)


def local(value, project=PROJECT):
    value = str(value).replace('\\', '/')
    if os.name == 'nt' and re.match(r'^/mnt/[A-Za-z]/', value):
        value = value[5] + ':/' + value[7:]
    elif os.name != 'nt' and re.match(r'^[A-Za-z]:/', value):
        value = '/mnt/' + value[0].lower() + value[2:]
    path = Path(value)
    return path.resolve() if path.is_absolute() else (Path(project) / path).resolve()


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def read(path, jsonl=False):
    if jsonl:
        return [json.loads(line) for line in Path(path).read_text(encoding='utf8').splitlines() if line]
    return json.loads(Path(path).read_bytes())


def write_new(path, value, jsonl=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8', newline='\n') as stream:
        if jsonl:
            for row in value:
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
        else:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
        stream.flush()
        os.fsync(stream.fileno())


def verify_artifacts(root, pins):
    root = Path(root).resolve()
    require(isinstance(pins, dict) and pins, 'empty artifact pins')
    for relative, expected in pins.items():
        target = (root / relative).resolve()
        require(not Path(relative).is_absolute() and target != root and target.is_relative_to(root),
                'artifact path escape')
        require(sha(target) == expected, 'artifact drift: ' + str(target))


def verify_source(source=SOURCE, project=PROJECT):
    """All verification here precedes any Gold content read."""
    from finagent_v11.frozen_reference_r5 import verify_frozen_package
    source, project = local(source), local(project)
    require(sha(source / 'prediction_lock.json') == LOCK_SHA256, 'joint lock SHA drift')
    lock = read(source / 'prediction_lock.json')
    require(lock.get('PREDICTIONS_LOCKED') is True and lock.get('all_datasets_all_arms_before_gold') is True
            and lock.get('gold_reads_before_lock') == 0, 'joint pre-Gold lock required')
    require(lock['preregistration_sha256'] == sha(source / 'preregistration.json')
            and lock['prepared_lock_sha256'] == sha(source / 'prepared_lock.json'), 'joint lock chain drift')
    verify_artifacts(source, lock['artifact_pins'])
    prepared_lock = read(source / 'prepared_lock.json')
    require(prepared_lock.get('PREPARED_INPUTS_LOCKED') is True and prepared_lock.get('qa_count') == 150,
            'prepared lock missing')
    verify_artifacts(source, prepared_lock['artifact_pins'])
    prereg, prepared = read(source / 'preregistration.json'), read(source / 'prepared.json')
    require(tuple(prereg['dataset_order']) == DATASETS, 'dataset order drift')
    require(prereg['policy']['raw_dense_top_k'] == 20 and prereg['policy']['raw_bm25_top_k'] == 20
            and prereg['policy']['rrf_k'] == 60 and prereg['policy']['raw_top_k'] == 5, 'pool policy drift')
    pin_count = 0
    for name in ('input_pins', 'implementation_pins'):
        for filename, expected in prereg[name].items():
            target = local(filename, project)
            require('fpt' not in str(target).casefold() and target.name != '.env', 'forbidden pin')
            require(sha(target) == expected, 'registered source/code drift: ' + str(target))
            pin_count += 1
    frozen, pins = verify_frozen_package(project)
    require(len(pins) == 95 and pins == prereg['frozen_package_pins'], 'frozen 95-file pins differ')
    require(prereg['frozen_pipeline_manifest_sha256'] == sha(frozen / 'FINAL_PIPELINE_MANIFEST.json'),
            'frozen manifest differs')
    access = read(source / 'access_log.json')
    require(access.get('gold_content_reads') == 0 and access.get('denied_events') == []
            and access.get('new_api_calls') == 0 and access.get('FPT_opened') is False,
            'pre-lock isolation failed')
    matrix = lock['predictions']
    require(len(matrix) == 6 and {(r['dataset'], r['arm']) for r in matrix}
            == {(d, a) for d in DATASETS for a in ('control', 'source_context')}, 'joint matrix differs')
    checkpoints = []
    for row in matrix:
        directory = source / Path(row['path']).parent
        require(row['sha256'] == sha(source / row['path'])
                and row['checkpoint_lock_sha256'] == sha(directory / 'checkpoint_lock.json'), 'checkpoint chain drift')
        checkpoint = read(directory / 'checkpoint_lock.json')
        require(checkpoint.get('PREDICTIONS_LOCKED') is True and checkpoint.get('qa_count') == 50,
                'checkpoint incomplete')
        verify_artifacts(directory, checkpoint['artifact_pins'])
        require(row['qa_count'] == 50 and len(row['qa_ids']) == len(set(row['qa_ids'])) == 50, 'QA matrix differs')
        checkpoints.append({'dataset': row['dataset'], 'arm': row['arm'], 'pins_verified': len(checkpoint['artifact_pins'])})
    return prereg, prepared, frozen, pins, {
        'joint_prediction_lock_sha256': LOCK_SHA256, 'joint_artifact_pins_verified': len(lock['artifact_pins']),
        'prepared_artifact_pins_verified': len(prepared_lock['artifact_pins']),
        'registered_source_and_implementation_pins_verified': pin_count,
        'frozen_package_files_verified': len(pins), 'checkpoints': checkpoints,
        'inherited_predictions_locked_before_gold': True, 'inherited_gold_reads_before_lock': 0,
        'Gold_read_policy': 'ONLY_REGISTERED_GOLD_AFTER_FULL_INHERITED_LOCK_VERIFICATION',
    }


def adapt_gold_schema(rows):
    rows = copy.deepcopy(rows)
    for qa in rows:
        for evidence in qa.get('evidence', []):
            if evidence.get('source_type') == 'table_cell':
                evidence['source_type'] = 'table'
            elif evidence.get('source_type') in {'narrative', 'text_block', 'paragraph'}:
                evidence['source_type'] = 'text'
    return rows


def exact_cover(masks, n_evidence, budget=5):
    """Exact 0/1 set-cover DP, keeping minimum-size witness per reachable OR mask.

    Evidence indices are the frozen target indices, not deduplicated canonical IDs.
    Each chunk may be selected at most once. Keeping one witness per mask is safe:
    processing a subsequent chunk depends only on covered bits and cardinality.
    """
    require(n_evidence > 0 and budget >= 0, 'invalid cover universe/budget')
    full = (1 << n_evidence) - 1
    require(all(isinstance(m, int) and 0 <= m <= full for m in masks), 'mask outside universe')
    states = {0: ()}
    for index, mask in enumerate(masks):
        if not mask:
            continue
        for covered, witness in list(states.items()):
            combined = covered | mask
            candidate = witness + (index,)
            previous = states.get(combined)
            if previous is None or (len(candidate), candidate) < (len(previous), previous):
                states[combined] = candidate
    union = 0
    for mask in masks:
        union |= mask
    eligible = [(mask, witness) for mask, witness in states.items() if len(witness) <= budget]
    best_mask, best_witness = min(eligible, key=lambda pair: (-pair[0].bit_count(), len(pair[1]), pair[1]))
    complete_witness = states.get(full)
    return {'union_mask': union, 'union_complete': union == full,
            'minimum_complete_chunks': len(complete_witness) if complete_witness is not None else None,
            'minimum_complete_witness_indices': list(complete_witness) if complete_witness is not None else None,
            'complete_within_budget': complete_witness is not None and len(complete_witness) <= budget,
            'maximum_covered_evidence_within_budget': best_mask.bit_count(),
            'maximum_coverage_mask_within_budget': best_mask,
            'maximum_coverage_witness_indices': list(best_witness), 'reachable_masks': len(states)}


def classify(top5_complete, cover):
    if top5_complete:
        return 'TOP5_GOLD_COMPLETE'
    if cover['complete_within_budget']:
        return 'POTENTIALLY_RESCUABLE_BY_RERANK_WITHIN5'
    if cover['union_complete']:
        return 'POOL_GOLD_COMPLETE_BUT_REQUIRES_MORE_THAN5'
    return 'CANONICAL_GOLD_MISSING_FROM_POOL'


def enrich(items, chunks):
    result = []
    for rank, item in enumerate(items, 1):
        canonical = chunks[item['chunk_id']]
        result.append({**canonical, **item, 'rank': rank, 'content': canonical['content'],
                       'table_id': canonical.get('table_id') or
                       (canonical.get('block_id') if canonical.get('source_type') == 'table' else None)})
    return result


def coverage(results, targets, raw):
    matched = [raw.matched_evidence_indices(item, targets) for item in results]
    covered, first, all_rank = set(), None, None
    for rank, indices in enumerate(matched, 1):
        if indices and first is None:
            first = rank
        covered.update(indices)
        if len(covered) == len(targets) and all_rank is None:
            all_rank = rank
    return {'result_count': len(results), 'Hit': bool(covered), 'EvidenceRecall': len(covered) / len(targets),
            'CompleteCoverage': len(covered) == len(targets), 'first_relevant_rank': first,
            'all_gold_coverage_rank': all_rank, 'covered_evidence_indices': sorted(covered),
            'missing_evidence_indices': sorted(set(range(len(targets))) - covered),
            'chunk_matches': [{'rank': rank, 'chunk_id': item['chunk_id'], 'page': item.get('page'),
                               'table_id': item.get('table_id'), 'matched_evidence_indices': indices}
                              for rank, (item, indices) in enumerate(zip(results, matched), 1)]}


def evidence_id(evidence, registry, normalize):
    identifier = next((evidence.get(k) for k in ('cell_id', 'source_unit_id', 'evidence_id', 'candidate_id')
                       if evidence.get(k)), None)
    if not identifier and evidence['source_type'] == 'text':
        identifier = evidence.get('block_id')
        if not identifier:
            quote = normalize(evidence.get('quote'))
            matches = [key for key, row in registry.items() if row.get('page') == evidence.get('page')
                       and quote and quote in normalize(row.get('markdown') or row.get('text'))]
            require(len(matches) == 1, 'ambiguous narrative locator')
            identifier = matches[0]
    require(identifier in registry, 'canonical evidence ID absent')
    return identifier


def clean_metric(value):
    # Frozen CorrectTable@5 is NaN for narrative-only targets.
    import math
    return {key: (None if isinstance(item, float) and not math.isfinite(item) else item)
            for key, item in value.items()}


def audit(source=SOURCE, destination=DESTINATION, project=PROJECT):
    from finagent_v11.frozen_reference_r5 import _frozen_imports
    source, destination, project = local(source), local(destination), local(project)
    require(destination == local(DESTINATION) and not destination.exists(), 'new exact audit output required')
    prereg, prepared, frozen, pins, verification = verify_source(source, project)
    records, gold_reads = [], []
    with _frozen_imports(frozen, pins):
        raw = importlib.import_module('finagent.evaluation.raw')
        target_module = importlib.import_module('finagent.evaluation.gold_targets')
        canonical_ids = importlib.import_module('finagent.evaluation.benchmark').canonical_gold_ids
        scoring = importlib.import_module('finagent.retrieval.scoring')
        rrf = scoring.create_search_functions(None, None, [], [])['rrf']
        for dataset in DATASETS:
            config = prereg['dataset_configs'][dataset]
            gold_path = local(config['gold_path'], project)
            require(sha(gold_path) == config['gold_sha256'], 'Gold pin drift')
            gold = adapt_gold_schema(read(gold_path, True))
            gold_reads.append({'dataset': dataset, 'path': str(gold_path), 'sha256': config['gold_sha256'],
                               'after_verified_inherited_joint_lock': True})
            questions = prepared['datasets'][dataset]['questions']
            require(len(gold) == 50 and [(q['id'], q['question']) for q in gold]
                    == [(q['qa_id'], q['question']) for q in questions], 'Gold/question order/string drift')
            chunks_list = read(local(config['chunks_path'], project), True)
            chunks = {r['chunk_id']: r for r in chunks_list}
            require(len(chunks) == len(chunks_list), 'duplicate C1 chunk IDs')
            registry_list = read(local(config['registry_path'], project), True)
            registry = {r.get('source_unit_id') or r.get('cell_id') or r.get('block_id'): r for r in registry_list}
            gold_ids = canonical_ids(gold, registry_list)
            tables = read(local(config['tables_path'], project))
            if isinstance(tables, dict):
                tables = tables['tables']
            table_map = {t['table_id']: t for t in tables}
            targets = {r['qa_id']: r for r in target_module.make_gold_targets(gold, tables)}
            root = source / 'predictions' / dataset / 'control'
            inputs = {name: read(root / filename, True) for name, filename in (
                ('top5', 'raw_top5.jsonl'), ('dense20', 'dense_top20.jsonl'),
                ('bm2520', 'bm25_top20.jsonl'), ('union', 'rrf_rankings.jsonl'))}
            for name, rows in inputs.items():
                require([r['qa_id'] for r in rows] == [q['qa_id'] for q in questions], name + ' QA matrix drift')
            for index, qa in enumerate(gold):
                qa_id = qa['id']
                rows = {name: values[index]['results'] for name, values in inputs.items()}
                require(len(rows['top5']) == 5 and len(rows['dense20']) == len(rows['bm2520']) == 20,
                        'fixed candidate count differs')
                for name in ('dense20', 'bm2520'):
                    require([r['rank'] for r in rows[name]] == list(range(1, 21)), 'rank sequence differs')
                    require(len({r['chunk_id'] for r in rows[name]}) == 20, 'duplicate ranking chunk')
                recomputed = rrf(rows['dense20'], rows['bm2520'], 60)
                require(len(recomputed) == len(rows['union']) <= 40, 'union cardinality drift')
                for actual, expected in zip(rows['union'], recomputed):
                    require({k: actual[k] for k in expected} == expected, 'frozen RRF order/score drift')
                    require(actual['chunk_id'] == chunks_list[actual['position']]['chunk_id'], 'position/chunk drift')
                require([r['chunk_id'] for r in rows['top5']] == [r['chunk_id'] for r in rows['union'][:5]],
                        'Top5 differs from locked RRF prefix')
                for item in rows['top5']:
                    canonical = chunks[item['chunk_id']]
                    require(item['content'] == canonical['content'] and item['page'] == canonical['page']
                            and item['source_type'] == canonical['source_type'], 'Top5 canonical payload drift')
                enriched = {name: enrich(items, chunks) for name, items in rows.items()}
                target = targets[qa_id]
                evidence_targets = target['evidence_targets']
                summaries = {name: coverage(items, evidence_targets, raw) for name, items in enriched.items()}
                frozen_metrics = clean_metric(raw.evaluate_question('R2_HYBRID_CONTROL_LOCKED', target,
                    {'qa_id': qa_id, 'results': enriched['top5']}))
                require(bool(frozen_metrics['CompleteCoverage@5']) == summaries['top5']['CompleteCoverage']
                        and frozen_metrics['EvidenceRecall@5'] == summaries['top5']['EvidenceRecall'], 'frozen parity failure')
                masks = [sum(1 << i for i in item['matched_evidence_indices'])
                         for item in summaries['union']['chunk_matches']]
                cover = exact_cover(masks, len(evidence_targets), 5)
                cover['minimum_complete_witness_chunk_ids'] = (
                    [enriched['union'][i]['chunk_id'] for i in cover['minimum_complete_witness_indices']]
                    if cover['minimum_complete_witness_indices'] is not None else None)
                cover['maximum_coverage_witness_chunk_ids'] = [enriched['union'][i]['chunk_id']
                    for i in cover['maximum_coverage_witness_indices']]
                evidence_rows = []
                for ei, (evidence, et) in enumerate(zip(qa['evidence'], evidence_targets)):
                    identifier = evidence_id(evidence, registry, raw.normalize_text)
                    source_item = registry[identifier]
                    table_id = et.get('table_id')
                    col = et.get('col')
                    header_values = []
                    if table_id and isinstance(col, int):
                        for row in (table_map[table_id].get('matrix_anchor') or [])[:5]:
                            if col < len(row) and row[col]:
                                header_values.append(str(row[col]))
                    evidence_rows.append({'evidence_index': ei, 'canonical_id': identifier,
                        'source_document_id': source_item.get('source_document_id'), 'source_type': et['source_type'],
                        'page': et.get('page'), 'table_id': table_id, 'block_id': et.get('block_id'),
                        'row': et.get('row'), 'col': col, 'cell_id': et.get('cell_id'),
                        'raw_value': et.get('raw_value'), 'row_label': et.get('row_label'), 'quote': et.get('quote'),
                        'period_metadata_as_recorded': {k: v for k, v in {**source_item, **evidence}.items()
                            if any(s in k.casefold() for s in ('period', 'date', 'year', 'quarter'))},
                        'column_first5_matrix_values_uninterpreted': header_values,
                        'first_matching_rank': {name: next((m['rank'] for m in summary['chunk_matches']
                            if ei in m['matched_evidence_indices']), None) for name, summary in summaries.items()},
                        'missing_from_top5': ei in summaries['top5']['missing_evidence_indices'],
                        'missing_from_pool': ei in summaries['union']['missing_evidence_indices']})
                # A pure location check is separate from the full-quote evaluator.
                for evidence_row in evidence_rows:
                    et = evidence_targets[evidence_row['evidence_index']]
                    evidence_row['canonical_location_chunks_in_entire_c1'] = [item['chunk_id'] for item in chunks_list
                        if item.get('page') == et.get('page') and ((et['source_type'] == 'table' and
                            (item.get('table_id') or item.get('block_id')) == et.get('table_id')) or
                            (et['source_type'] == 'text' and evidence_row['canonical_id'] in
                             (item.get('source_block_ids') or [item.get('block_id')])))]
                    evidence_row['entire_c1_exact_matching_chunk_ids'] = [item['chunk_id'] for item in
                        enrich([{'chunk_id': c['chunk_id']} for c in chunks_list], chunks)
                        if raw.matches_evidence(item, et)]
                records.append({'dataset': dataset, 'qa_id': qa_id, 'question': qa['question'],
                    'category': qa.get('category'), 'n_gold_evidence_targets': len(evidence_targets),
                    'canonical_gold_ids': gold_ids[qa_id], 'canonical_id_count': len(gold_ids[qa_id]),
                    'classification': classify(summaries['top5']['CompleteCoverage'], cover),
                    'frozen_phase6_top5_metrics': frozen_metrics, 'coverage': summaries,
                    'exact_at_most5_set_cover': cover, 'evidence': evidence_rows})
    summary = summarize(records)
    summary.update({'status': 'OFFLINE_POSTLOCK_CANONICAL_POOL_CEILING_AUDIT_COMPLETE',
        'source_run': str(source), 'source_prediction_lock_sha256': LOCK_SHA256,
        'evaluation_only': True, 'new_inference': False, 'new_api_calls': 0, 'BGE_loaded': False,
        'FPT_opened': False, 'Gold_modified': False, 'source_predictions_modified': False,
        'HPG_human_review_pending': True, 'semantic_support_audit_run': False,
        'actual_reranker_measured': False, 'verification': verification,
        'evaluation_gold_reads_after_inherited_joint_lock': gold_reads,
        'method': {'gold_targets': 'EXACT_FROZEN_PHASE5_MAKE_GOLD_TARGETS_PLUS_SCHEMA_ONLY_ADAPTER',
                   'matching': 'EXACT_FROZEN_PHASE6_RAW_MATCHED_EVIDENCE_INDICES',
                   'union_order': 'LOCKED_RRF_60_VERIFIED_WITH_EXACT_FROZEN_RRF',
                   'ceiling': 'EXACT_0_1_SET_COVER_BITMASK_DP_AT_MOST5_UNIQUE_POOL_CHUNKS',
                   'narrative': 'FULL_NORMALIZED_QUOTE_IN_ONE_SAME_PAGE_CHUNK_NO_CONCATENATION',
                   'label_limit': 'CANONICAL_GOLD_COVERAGE_NOT_SEMANTIC_FAILURE_OR_RERANK_GUARANTEE'}})
    destination.mkdir()
    write_new(destination / 'per_question.jsonl', records, True)
    write_new(destination / 'top5_missing.jsonl', [r for r in records if r['classification'] != 'TOP5_GOLD_COMPLETE'], True)
    write_new(destination / 'summary.json', summary)
    write_new(destination / 'audit_lock.json', {'created_at': datetime.now(timezone.utc).isoformat(),
        'source_prediction_lock_sha256': LOCK_SHA256, 'audit_script_sha256': sha(__file__),
        'artifact_pins': {name: sha(destination / name) for name in ('per_question.jsonl', 'top5_missing.jsonl', 'summary.json')},
        'Gold_pins_after_audit': {r['path']: sha(r['path']) for r in gold_reads},
        'new_api_calls': 0, 'Gold_modified': False})
    return summary


def summarize(records):
    groups = [(d, [r for r in records if r['dataset'] == d]) for d in DATASETS] + [('ALL', records)]
    output = []
    for dataset, rows in groups:
        if not rows:
            continue
        counts = {name: sum(r['classification'] == name for r in rows) for name in (
            'TOP5_GOLD_COMPLETE', 'POTENTIALLY_RESCUABLE_BY_RERANK_WITHIN5',
            'POOL_GOLD_COMPLETE_BUT_REQUIRES_MORE_THAN5', 'CANONICAL_GOLD_MISSING_FROM_POOL')}
        output.append({'dataset': dataset, 'qa_count': len(rows), 'top5_missing': len(rows) - counts['TOP5_GOLD_COMPLETE'],
            **counts, 'maximum_gold_complete_after_any_pool_only_top5_selection':
                sum(r['exact_at_most5_set_cover']['complete_within_budget'] for r in rows),
            'pools': {name: {'hit_count': sum(r['coverage'][name]['Hit'] for r in rows),
                'complete_count': sum(r['coverage'][name]['CompleteCoverage'] for r in rows),
                'mean_evidence_recall': sum(r['coverage'][name]['EvidenceRecall'] for r in rows) / len(rows)}
                for name in ('top5', 'dense20', 'bm2520', 'union')}})
    return {'qa_count': len(records), 'reports': output}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', default=str(SOURCE))
    parser.add_argument('--output', default=str(DESTINATION))
    parser.add_argument('--project-root', default=str(PROJECT))
    args = parser.parse_args()
    result = audit(args.source, args.output, args.project_root)
    print(json.dumps({'qa_count': result['qa_count'], 'reports': result['reports']}, ensure_ascii=True))
