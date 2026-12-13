SELECT i.ticker, b.revision_id, (b.ts AT TIME ZONE 'Asia/Ho_Chi_Minh')::date AS session_date,
 b.open,b.high,b.low,b.close,b.adjustment_type
 FROM public.price_bars b JOIN public.instruments i ON i.id=b.instrument_id
 JOIN public.market_data_revisions r ON r.id=b.revision_id
 JOIN public.snapshot_market_revisions s ON s.revision_id=r.id
 WHERE r.provider='ssi-fcdata-v3' AND r.channel='historical' AND b.timeframe='1D'
 AND s.snapshot_id=%s AND i.ticker=ANY(%s)