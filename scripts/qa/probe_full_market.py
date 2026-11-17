"""Bounded public market discovery + subscription probe; no OTP/Trading calls."""
import asyncio
import json
from pathlib import Path
import sys
import re

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / 'backend'))


async def main():
    from app.workers.market import _issue_token, _new_market_client
    import websockets
    settings, token = await _issue_token()
    client = _new_market_client('v3', settings, token)
    report = {'boards':{}, 'stream':{}}
    for board in ['HOSE','HNX','UPCOM']:
        payload = await client.securities_by_board(board)
        rows = payload.get('data',[]) if isinstance(payload,dict) else payload
        if isinstance(rows,dict):
            report['boards'][board]={'shape':list(rows)}
        else:
            report['boards'][board]={'count':len(rows),'keys':list(rows[0]) if rows else [],
                                     'symbols':[r.get('symbol') or r.get('Symbol') for r in rows]}
            report['boards'][board]['board_values']=sorted({str(r.get('board')) for r in rows})
            report['boards'][board]['stock_types']=sorted({str(r.get('stockType')) for r in rows})
            report['boards'][board]['special']=[{k:r.get(k) for k in ['symbol','board','stockType']} for r in rows if r.get('board')!=board or ' ' in str(r.get('symbol'))]
            report['boards'][board]['invalid_symbols']=[r.get('symbol') for r in rows if not re.fullmatch(r'[A-Z0-9_]{1,16}',str(r.get('symbol') or '').upper())]
    indexes=await client.client.index_list()
    report['indexes']=indexes
    print('indexes',indexes,flush=True)
    try:
        async with websockets.connect('wss://stream.ssi.com.vn/ws/v3',
            additional_headers={'Authorization':'Bearer '+token},ping_interval=None) as socket:
            await socket.send(json.dumps({'method':'SUBSCRIBE','channel':'DATA',
                'topics':['trade.hose','trade.hnx','trade.upcom']}))
            for _ in range(8):
                frame=json.loads(await asyncio.wait_for(socket.recv(),timeout=12))
                method=frame.get('method')
                report['stream']={'method':method,'channel':frame.get('channel'),
                                  'status':frame.get('status'),'code':frame.get('code'),'keys':list(frame)}
                if method=='SUBSCRIBE':
                    break
                if method=='PING':
                    await socket.send(json.dumps({'method':'PONG','channel':'HEARTBEAT','time':frame.get('time')}))
    except Exception as exc:
        report['stream']['error_type']=type(exc).__name__
    output=repo/'artifacts/qa/full-market'
    output.mkdir(parents=True,exist_ok=True)
    (output/'probe.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'boards':{b:{k:r.get(k) for k in ['count','board_values','invalid_symbols','stock_types','special']} for b,r in report['boards'].items()},'stream':report['stream']}))


if __name__=='__main__':
    asyncio.run(main())
