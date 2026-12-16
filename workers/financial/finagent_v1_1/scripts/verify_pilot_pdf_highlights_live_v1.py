"""Check source highlights and registered page renders; never call generation."""
from collections import Counter
from datetime import datetime, timezone
from io import BytesIO
import hashlib
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]
OUT = ROOT / 'runs/pilot_pdf_highlight_20261102_a'


def load(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def main():
    import requests
    from PIL import Image, ImageDraw
    from finagent_pilot_visual.geometry import source_location
    assert not (OUT / 'live_validation.json').exists(), 'retain existing validation receipt'
    access = load(ROOT / '.runtime_cache/pilot_a_v1/demo_access.json')
    session = requests.Session()
    session.trust_env = False
    session.headers['Authorization'] = 'Bearer ' + access['api_key']
    base = access['url'].rstrip('/')
    events, last_request = [], [0]

    def request(method, path, *, body=None, status=200, authorized=True):
        assert not path.startswith(('/v1/answer', '/v1/search'))
        for attempt in range(2):
            pause = max(0, 2.2 - (time.monotonic() - last_request[0]))
            if pause:
                time.sleep(pause)
            if authorized:
                response = session.request(method, base + path, json=body, timeout=60)
            else:
                response = requests.request(method, base + path, json=body, timeout=60)
            last_request[0] = time.monotonic()
            if response.status_code != 429:
                break
            for _ in range(6):
                time.sleep(10)
        events.append({'method': method, 'path': path, 'http_status': response.status_code})
        assert response.status_code == status, (path, response.status_code)
        assert response.headers['cache-control'] == 'no-store'
        assert response.headers['x-content-type-options'] == 'nosniff'
        return response

    assert request('GET', '/v1/visual/status').json()['version'] == 'pilot-a-v2-source-highlight'
    assert b'/assets/pilot_a_v2/app.js' in request('GET', '/').content
    request('POST', '/v1/source-highlight', body={'document_id': 'acb_dev2',
        'draft_id': 'a' * 32 + '-' + 'b' * 64, 'source_id': 'table_cell-1'}, authorized=False, status=401)
    request('GET', '/v1/documents/acb_dev2/pages/8/image', authorized=False, status=401)
    records, previews, chosen = [], [], set()
    qs = load(ROOT / 'runs/pilot_a_integration_20261102_a/questions20.json')['questions']
    for question in qs:
        folder = ROOT / 'runs/pilot_a_integration_20261102_a/live20_after_cache_fix' / question['qa_id']
        original = load(folder / 'response.json')['body']
        draft_id, result = original['review']['draft_id'], original['result']
        for citation in result['citations']:
            body = {'document_id': question['document_id'], 'draft_id': draft_id,
                    'source_id': citation['source_id']}
            located = request('POST', '/v1/source-highlight', body=body).json()
            assert located['document_id'] == question['document_id']
            assert located['source_document_id'] == citation['source_document_id']
            geometry = located['page_geometry']
            expected = source_location(citation, page_count=geometry['page_count'])
            assert all(located[key] == value for key, value in expected.items())
            assert located['semantic_answer_verified'] is False
            record = {'qa_id': question['qa_id'], 'document_id': question['document_id'],
                      'draft_id': draft_id, 'source_id': citation['source_id'], 'pdf_page': located['pdf_page'],
                      'status': located['status'], 'granularity': located['granularity'],
                      'boxes': located['boxes'], 'rotation': geometry['rotation']}
            records.append(record)
            doc_id = question['document_id']
            if located['status'] == 'LOCATED' and doc_id not in chosen:
                page = located['pdf_page']
                png = request('GET', f'/v1/documents/{doc_id}/pages/{page}/image')
                assert png.headers['content-type'].startswith('image/png')
                assert png.content.startswith(b'\x89PNG\r\n\x1a\n')
                assert png.headers['x-document-sha256'] == located['document_sha256']
                with Image.open(BytesIO(png.content)) as rendered:
                    picture = rendered.convert('RGBA')
                assert abs(picture.width / picture.height - geometry['width'] / geometry['height']) < .005
                overlay = Image.new('RGBA', picture.size)
                draw = ImageDraw.Draw(overlay)
                for box in located['boxes']:
                    rect = [box['left'] * picture.width, box['top'] * picture.height,
                            box['right'] * picture.width, box['bottom'] * picture.height]
                    draw.rectangle(rect, fill=(255, 214, 65, 72), outline=(190, 135, 0, 220), width=2)
                filename = f'{doc_id}_p{page:03d}_live_overlay.png'
                output = OUT / 'previews' / filename
                output.parent.mkdir(parents=True, exist_ok=True)
                encoded = BytesIO()
                Image.alpha_composite(picture, overlay).convert('RGB').save(encoded, format='PNG')
                if output.exists():
                    assert output.read_bytes() == encoded.getvalue(), 'retain different preview as a separate attempt'
                else:
                    with output.open('xb') as stream:
                        stream.write(encoded.getvalue())
                previews.append({'document_id': doc_id, 'page': page, 'source_id': citation['source_id'],
                    'path': str(output.relative_to(ROOT)), 'registered_pdf_sha256': located['document_sha256'],
                    'png_sha256': hashlib.sha256(png.content).hexdigest(), 'rotation': geometry['rotation']})
                chosen.add(doc_id)
        print(json.dumps({'qa_id': question['qa_id'], 'validated_citation_occurrences': len(records)}), flush=True)
    assert len(records) == 50 and chosen == {'sawaco_dev', 'acb_dev2', 'hpg_dev3'}
    # Attempt to substitute a different document or browser-supplied box. Neither is trusted.
    first = records[0]
    request('POST', '/v1/source-highlight', body={'document_id': 'acb_dev2',
        'draft_id': first['draft_id'], 'source_id': first['source_id']}, status=403)
    request('POST', '/v1/source-highlight', body={'document_id': first['document_id'],
        'draft_id': first['draft_id'], 'source_id': 'nonexistent-source'}, status=404)
    request('POST', '/v1/source-highlight', body={'document_id': first['document_id'],
        'draft_id': first['draft_id'], 'source_id': first['source_id'], 'boxes': [dict(left=0, top=0, right=1, bottom=1)]}, status=422)
    request('GET', '/v1/documents/acb_dev2/pages/0/image', status=404)
    request('GET', '/v1/documents/acb_dev2/pages/8/image?scale=99', status=400)
    request('GET', '/v1/documents/acb_dev2/pages/90/image', status=404)
    report = {'created_at': datetime.now(timezone.utc).isoformat(),
        'status': 'PASS_LIVE_CANONICAL_SOURCE_HIGHLIGHTS', 'inference_calls': 0, 'Gemini_calls': 0,
        'citation_occurrences': len(records), 'location_counts': dict(Counter(row['status'] for row in records)),
        'wrong_document_rejected': True, 'browser_geometry_rejected': True, 'unauthorized_rejected': True,
        'retrieval_changed': False, 'semantic_accuracy_scored': False, 'human_approval': False,
        'browser_visual_QA': 'UNAVAILABLE_BROWSER_HOST', 'previews': previews, 'records': records,
        'http_events': events}
    write(OUT / 'live_validation.json', report)
    print(json.dumps({key: report[key] for key in ('status', 'citation_occurrences', 'location_counts', 'Gemini_calls')}))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        write(OUT / ('failure_' + str(time.time_ns()) + '.json'), {
            'status': 'LIVE_HIGHLIGHT_CHECK_FAILED', 'error_type': type(exc).__name__,
            'detail': str(exc), 'inference_calls': 0, 'Gemini_calls': 0})
        raise
