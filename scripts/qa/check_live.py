"""Black-box checks against a running FinAgent. Uses a fresh test-only identity.

Calls Gemini/SSI only with --queries. Never sends Telegram messages or trades.
Only conversations created by this run are deleted on completion.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import secrets
import time
import urllib.error
import urllib.request
import uuid


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:5173')
    parser.add_argument('--queries', action='store_true', help='Enable bounded real Gemini/SSI questions')
    parser.add_argument('--output', type=Path, default=Path('artifacts/qa/live'))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    key, stranger = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    checks, conversations, observations = [], [], {}

    def request(path, body=None, owner=key, method=None):
        headers = {'Content-Type': 'application/json'}
        if owner is not None:
            headers['X-Conversation-Key'] = owner
        req = urllib.request.Request(args.base_url + path,
            data=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
            headers=headers, method=method)
        started = time.monotonic()
        try:
            response = urllib.request.urlopen(req, timeout=180)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            raw = response.read()
            kind = response.headers.get('Content-Type', '')
            data = json.loads(raw) if 'json' in kind else raw
            return response.status, data, round(time.monotonic()-started, 2)

    def check(name, passed, evidence):
        checks.append({'name':name, 'passed':bool(passed), 'evidence':evidence})
        print(('PASS ' if passed else 'FAIL ') + name, flush=True)

    def new():
        status, data, _ = request('/api/v1/conversations', {'title':'QA ' + uuid.uuid4().hex[:8]})
        assert status == 200, f'Conversation creation HTTP {status}'
        conversations.append(data['id'])
        return data['id']

    def ask(name, question, cid=None, turn=None):
        cid = cid or new()
        body = {'question':question, 'conversation_id':cid, 'client_turn_id':turn or str(uuid.uuid4())}
        status, result, seconds = request('/api/v1/query', body)
        observations[name] = {'http_status':status, 'seconds':seconds, 'response':result}
        check(name + ': HTTP response', status == 200, {'status':status, 'seconds':seconds})
        return result, cid, body

    try:
        for route in ['/chat','/market','/news','/portfolio','/connections']:
            status, _, _ = request(route)
            check('route ' + route, status == 200, status)
        for route in ['health','ready']:
            status, data, _ = request('/api/v1/' + route)
            check(route, status == 200, data)
        for owner, label in [(None,'missing'), ('short','invalid')]:
            status, _, _ = request('/api/v1/conversations', owner=owner)
            check(label + ' capability rejected', status == 400, status)
        cid = new()
        status, _, _ = request('/api/v1/conversations/' + cid, owner=stranger)
        check('conversation owner isolation', status == 404, status)
        for question in ['', 'x'*4001]:
            status, _, _ = request('/api/v1/query', {'question':question, 'conversation_id':cid})
            check('invalid question length ' + str(len(question)), status == 422, status)
        if args.queries:
            result, cid, body = ask('shs_exact', 'Tổng tài sản SHS tại ngày 30/06/2025 là bao nhiêu đồng?')
            check('SHS exact numeric oracle', '17.333.232.799.014' in result.get('answer',''), result.get('answer'))
            financial = next((s['financial'] for s in result.get('sections',[]) if s.get('financial')), None)
            check('SHS citation page 9', financial and any(c.get('page') == 9 for c in financial.get('citations',[])), financial)
            if financial:
                path = f"/api/v1/financial-reports/questions/{financial['turn_id']}/pdf?conversation_id={cid}&revision={financial['revision']}"
                status, pdf, _ = request(path)
                check('source PDF opens for owner', status == 200 and isinstance(pdf,bytes) and pdf.startswith(b'%PDF-'), status)
                status, _, _ = request(path, owner=stranger)
                check('source PDF denied to stranger', status == 404, status)
            trace = result.get('trace_id')
            if trace:
                status, _, _ = request('/api/v1/traces/' + trace, owner=stranger)
                check('private trace denied to stranger', status == 404, status)
            status, repeated, _ = request('/api/v1/query', body)
            check('duplicate turn is idempotent', status == 200 and repeated.get('trace_id') == trace, status)
            status, detail, _ = request('/api/v1/conversations/' + cid)
            check('history has one turn after replay', status == 200 and detail.get('turns_total') == 1, detail.get('turns_total'))
            followup, _, _ = ask('shs_followup', 'Còn tại ngày 01/01/2025 thì sao?', cid)
            check('followup keeps SHS and changes date', '14.027.689.764.553' in followup.get('answer',''), followup.get('answer'))
            missing, _, _ = ask('shs_unavailable_period', 'Tổng tài sản SHS tại ngày 30/06/2035 là bao nhiêu đồng?')
            check('unavailable period never reuses 2025 number',
                '17.333.232.799.014' not in missing.get('answer','') and missing.get('status') != 'success', missing.get('answer'))
            market, _, _ = ask('hpg_price', 'Giá đóng cửa gần nhất của HPG là bao nhiêu?')
            check('market answer has ticker and source', 'HPG' in market.get('answer','') and 'SSI' in market.get('answer',''), market.get('answer'))
            news, _, _ = ask('saved_news', 'Tóm tắt tin chứng khoán gần đây, chỉ dùng kho')
            check('saved news identifies saved source', 'kho' in news.get('answer','').lower(), news.get('answer'))
            check('news synthesis available', 'news_final_synthesis_unavailable' not in news.get('warnings',[]), news.get('warnings'))
            mixed, _, _ = ask('multi_ticker', 'So sánh giá đóng cửa gần nhất của HPG và FPT, ghi rõ ngày và nguồn.')
            check('comparison does not silently drop a ticker',
                all(t in mixed.get('answer','') for t in ['HPG','FPT']) and mixed.get('status') == 'success', mixed.get('answer'))
            invalid, _, _ = ask('invalid_date', 'Tổng tài sản SHS tại ngày 31/06/2025 là bao nhiêu đồng?')
            check('impossible date not treated as known numeric fact',
                not re.search(r'17[.,]333[.,]232[.,]799[.,]014', invalid.get('answer','')), invalid.get('answer'))
            check('impossible date gets actionable clarification',
                bool(re.search(r'không hợp lệ|không tồn tại|31/06|ngày.*hợp lệ|ngày.*đúng', invalid.get('answer',''), re.I)), invalid.get('answer'))
            for name, observed in observations.items():
                warnings = observed['response'].get('warnings', [])
                check(name + ': planner available', not any('ai_query_planner_' in w for w in warnings), warnings)
    except Exception as exc:
        check('suite execution', False, type(exc).__name__ + ': ' + str(exc))
    finally:
        for cid in conversations:
            try:
                status, _, _ = request('/api/v1/conversations/' + cid, method='DELETE')
                if status not in (200,204):
                    check('cleanup ' + cid, False, status)
            except Exception as exc:
                check('cleanup ' + cid, False, type(exc).__name__)
        report = {'created_at':datetime.now(timezone.utc).isoformat(), 'base_url':args.base_url,
            'real_queries_enabled':args.queries, 'checks':checks, 'observations':observations,
            'passed':sum(c['passed'] for c in checks), 'failed':sum(not c['passed'] for c in checks)}
        (args.output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f"Result: {report['passed']} passed, {report['failed']} failed", flush=True)
    return int(any(not c['passed'] for c in checks))


if __name__ == '__main__':
    raise SystemExit(main())
