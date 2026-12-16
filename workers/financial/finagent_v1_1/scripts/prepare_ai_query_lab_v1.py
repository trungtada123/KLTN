"""Prepare source-only context and a non-numeric authoring catalog."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
from pathlib import Path

from finagent_pilot.engine import CandidateAEngine
from finagent_pilot_clarify.understanding import make_context

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/ai_query_interpreter_20261102_a'


def write(path, value):
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def main():
    OUT.mkdir(exist_ok=True)
    contexts, catalogs, witness_map = [], {}, {}
    for identity in ('sawaco_dev', 'acb_dev2', 'hpg_dev3'):
        engine = CandidateAEngine(ROOT, identity, source_manifest=ROOT / 'configs/pilot_source_manifest.json')
        contexts.append(make_context(engine))
        witness_map[identity] = {}
        by_source = {row.get('source_unit_id', row.get('source_id')): row for row in engine.document.registry}
        chunks_by_table = {}
        for chunk in engine.document.chunks:
            table = chunk.get('table_id') or chunk.get('block_id')
            if table:
                chunks_by_table.setdefault(table, []).append(chunk['chunk_id'])
        records = []
        seen = set()
        for candidate in engine.document.metadata.get('candidates', {}).values():
            period = candidate.get('period') or {}
            states = [{'status': 'VERIFIED', 'value': deepcopy(state['value'])}
                      for state in period.get('states', []) if state.get('status') == 'VERIFIED']
            for metric in candidate.get('metrics', []):
                source_id = metric.get('proof', {}).get('source_unit_id')
                source = by_source.get(source_id)
                label = metric.get('phrase')
                if not source or not isinstance(label, str) or not any(char.isalpha() for char in label):
                    continue
                key = (source_id, json.dumps([state.get('value') for state in states], sort_keys=True))
                if key in seen:
                    continue
                seen.add(key)
                table_id = (source.get('table') or {}).get('table_id') or source.get('table_id')
                header_labels = [{'source_id': row.get('source_unit_id', row.get('source_id')),
                    'row': (row.get('table') or {}).get('row'), 'col': (row.get('table') or {}).get('col'), 'text': row.get('text')}
                    for row in engine.document.registry if table_id and (row.get('table') or {}).get('table_id') == table_id
                    and isinstance((row.get('table') or {}).get('row'), int) and row['table']['row'] <= 3
                    and isinstance(row.get('text'), str) and len(row['text']) <= 200
                    and not re.fullmatch(r'[\d.,()\-\s]+%?', row['text'].strip())]
                records.append({'source_id': source_id, 'table_id': table_id,
                    'page': source.get('page'), 'metric_label': source.get('text', label),
                    'normalized_label': label, 'period_states': states,
                    'period_status': period.get('status'), 'header_labels': header_labels,
                    'scope': {'status': (candidate.get('scope') or {}).get('status'),
                              'value': (candidate.get('scope') or {}).get('value')},
                    'unit_values': [deepcopy(unit.get('value')) for unit in candidate.get('source_units', [])
                                    if unit.get('status') == 'VERIFIED']})
                witness_map[identity][source_id] = {'document_id': identity, 'source_document_id': engine.source_document_id,
                    'chunk_ids': chunks_by_table.get(table_id or source.get('block_id'), [])}
                for header in header_labels:
                    witness_map[identity][header['source_id']] = {'document_id': identity,
                        'source_document_id': engine.source_document_id,
                        'chunk_ids': chunks_by_table.get(table_id, [])}
        catalogs[identity] = records
        print(json.dumps({'document_id': identity, 'catalog_records': len(records),
                          'sample_candidate_keys': list(next(iter(engine.document.metadata['candidates'].values())).keys())}, ensure_ascii=False), flush=True)
    # Available labels/context only: no source financial value field is copied.
    write(OUT / 'source_contexts.json', contexts)
    write(OUT / 'author_catalog.json', catalogs)
    write(OUT / 'source_witness_to_chunk.json', witness_map)
    write(OUT / 'source_preparation.json', {'created_at': datetime.now(timezone.utc).isoformat(),
        'source_documents': list(catalogs), 'retrieval_calls': 0, 'Gemini_calls': 0,
        'Gold_reads': 0, 'FPT_reads': 0, 'financial_value_fields_copied': False,
        'hashes': {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in
                   (OUT / 'source_contexts.json', OUT / 'author_catalog.json', OUT / 'source_witness_to_chunk.json')}})


if __name__ == '__main__':
    main()
