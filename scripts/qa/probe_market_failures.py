"""Inspect only public malformed history rows for observed whole-market failures."""
import asyncio
from datetime import UTC,datetime,timedelta
from pathlib import Path
import sys

repo=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(repo/'backend'))

async def main():
    from app.core.config import Settings
    from app.contexts.market.infrastructure.full_market_client import FullMarketClient
    from app.contexts.market.infrastructure.ssi_normalizers import normalize_ohlc
    from app.workers.full_market import closed_cutoff
    client=FullMarketClient(Settings())
    end=closed_cutoff(datetime.now(UTC));start=end-timedelta(days=400)
    try:
        for ticker in ['BNW','AMY','ATP']:
            try:
                payload=await client.ohlc(ticker,start,end)
                bad=[]
                for row in payload['data']:
                    try: normalize_ohlc({'data':[row]},ticker=ticker)
                    except Exception as exc: bad.append({'row':row,'error_type':type(exc).__name__,'reason':str(exc)})
                print(ticker,'rows',len(payload['data']),'invalid',bad[:4],flush=True)
            except Exception as exc:
                print(ticker,type(exc).__name__,getattr(exc,'code',''),str(exc) if type(exc).__name__=='SsiV3MarketContractError' else '',flush=True)
                raw=await client._get(client.endpoints.ohlc_path,params={'symbol':ticker,'from':start.strftime('%Y/%m/%d %H:%M:%S'),'to':end.strftime('%Y/%m/%d %H:%M:%S'),'timeFrame':'1d','pageIndex':1,'pageSize':1000})
                print('public-envelope',raw if not isinstance(raw,dict) else {k:v for k,v in raw.items() if k!='data'},'data type',type(raw.get('data')).__name__ if isinstance(raw,dict) else '',flush=True)
    finally:await client.close()

asyncio.run(main())
