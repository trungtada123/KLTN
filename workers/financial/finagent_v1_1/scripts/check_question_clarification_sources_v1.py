"""Smoke the interpreter on three real DEV source registries, without inference."""
from datetime import datetime, timezone
import json
from pathlib import Path

from finagent_pilot.engine import CandidateAEngine
from finagent_pilot_clarify.understanding import make_context, interpret_question

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'runs/pilot_question_clarification_20261102_a'


def main():
    rows = []
    for identity, clear in (
        ('sawaco_dev', 'Lợi nhuận sau thuế trong quý 3 năm 2025 là bao nhiêu?'),
        ('acb_dev2', 'Lợi nhuận sau thuế trong sáu tháng đầu năm 2025 là bao nhiêu?'),
        ('hpg_dev3', 'Tổng tài sản tại ngày 30/6/2025 là bao nhiêu?'),
    ):
        engine = CandidateAEngine(ROOT, identity, source_manifest=ROOT / 'configs/pilot_source_manifest.json')
        context = make_context(engine)
        resolved = interpret_question(clear, context)
        assert resolved['action'] == 'SEARCH' and resolved['resolved_question'] == clear, resolved
        vague = interpret_question('Lợi nhuận kỳ này bao nhiêu?', context)
        assert vague['action'] == 'CLARIFY' and 'metric' in vague['missing_fields'], vague
        assert len(vague['options']) >= 2, ('need source-grounded suggestions', identity, context)
        registry = {r.get('source_unit_id', r.get('source_id')): r for r in engine.document.registry}
        for option in context['period_options'] + context['metric_options']:
            for witness in option['witnesses']:
                record = registry[witness['source_unit_id']]
                assert witness['source_document_id'] == engine.source_document_id
                assert witness['exact_quote'] in record['text']
        rows.append({'document_id': identity, 'context': context,
                     'clear_question': resolved, 'ambiguous_question': vague})
    report = {'status': 'PASS_REAL_SOURCE_CONTEXT_NO_INFERENCE', 'created_at': datetime.now(timezone.utc).isoformat(),
              'documents': rows, 'retrieval_calls': 0, 'Gemini_calls': 0, 'Gold_content_reads': 0,
              'FPT_content_reads': 0, 'source_witnesses_resolved': True}
    with (OUT / 'real_source_context_validation.json').open('x', encoding='utf8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    print(json.dumps({'status': report['status'], 'documents': [row['document_id'] for row in rows],
                      'period_options': [len(row['context']['period_options']) for row in rows],
                      'metric_options': [len(row['context']['metric_options']) for row in rows]}))


if __name__ == '__main__':
    main()
