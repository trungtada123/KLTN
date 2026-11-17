import { createRequire } from 'node:module';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';

const repo=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const {chromium}=createRequire(path.join(repo,'.runtime/qa-browser/package.json'))('playwright');
const output=path.join(repo,'artifacts/qa/market-etl-browser');
await mkdir(output,{recursive:true});
const browser=await chromium.launch({channel:'chrome',headless:true});
const page=await browser.newPage({viewport:{width:1440,height:1000}});
const errors=[], checks=[];
page.on('pageerror',e=>errors.push(e.message));
const check=(name,value)=>{assert(value,name);checks.push({name,passed:true});};
let metadata,chart,replay;
try {
  await page.goto('http://127.0.0.1:5173/backtest');
  const catalog=await (await page.request.get('http://127.0.0.1:5173/api/v1/market/snapshots')).json();
  metadata=catalog.snapshots.find(s=>s.tickers.length===5&&s.tickers.includes('HPG')&&s.tickers.includes('FPT')&&s.data_kind!=='fixture');
  check('five-symbol published SSI snapshot exists',metadata&&metadata.tickers.length===5);
  const historyPath=`/api/v1/market/snapshots/${metadata.id}/history/HPG`;
  const historyResponse=page.waitForResponse(r=>new URL(r.url()).pathname===historyPath);
  await page.goto(`http://127.0.0.1:5173/asset/HPG?snapshot=${metadata.id}`);
  chart=await (await historyResponse).json();
  check('chart consumes selected snapshot and manifest hash',chart.dataset_snapshot_id===metadata.id&&chart.snapshot.content_hash===metadata.content_hash);
  await page.getByRole('heading',{name:'Lịch sử snapshot đã chọn'}).waitFor();
  check('chart has real history',chart.bars.length>200&&chart.bars.every(b=>b.trading_date===b.timestamp.slice(0,10)));
  await page.screenshot({path:path.join(output,'snapshot-chart.png')});
  await page.goto('http://127.0.0.1:5173/backtest');
  await page.getByLabel('Snapshot dữ liệu đầu vào').selectOption(metadata.id);
  const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/v1/backtests'&&r.request().method()==='POST');
  await page.getByRole('button',{name:'Chạy Backtest',exact:true}).click();
  const received=await response;
  replay=await received.json();
  check('backtest succeeds with same snapshot',received.status()===200&&replay.dataset_snapshot_id===metadata.id);
  check('backtest uses same manifest hash as chart',replay.dataset_snapshot.content_hash===chart.snapshot.content_hash);
  check('only five actual covered symbols enter replay',Object.keys(replay.calendar_alignment.input_sessions).sort().join(',')===metadata.tickers.slice().sort().join(','));
  check('source is stored, never fixture',replay.dataset_snapshot.data_kind!=='fixture');
  check('backtest and chart retain Vietnam trading dates',replay.start_at.slice(0,10)===chart.bars[0].trading_date&&replay.end_at.slice(0,10)===chart.bars.at(-1).trading_date);
  await page.getByText('Mô phỏng hồi cứu từ lịch sử đã thu thập',{exact:false}).waitFor();
  check('retrospective availability limitation is visible',await page.getByText('Mô phỏng hồi cứu từ lịch sử đã thu thập',{exact:false}).isVisible());
  await page.screenshot({path:path.join(output,'snapshot-backtest.png')});
  const missing=await page.request.post('http://127.0.0.1:5173/api/v1/backtests',{data:{strategy_id:'BKT-0'}});
  check('live mode rejects implicit fixture default',missing.status()===422);
  const fake=await page.request.post('http://127.0.0.1:5173/api/v1/backtests',{data:{dataset_snapshot_id:'fixture-core-v0'}});
  check('live mode rejects explicit fixture',fake.status()===422);
  check('no runtime JS errors',errors.length===0);
  await page.setViewportSize({width:390,height:844});
  for(const route of ['market','backtest']){
    await page.goto('http://127.0.0.1:5173/'+route);
    await page.waitForTimeout(1000);
    check(route+' snapshot controls fit mobile viewport',await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await page.screenshot({path:path.join(output,route+'-mobile.png')});
  }
} catch(e){errors.push(e.message);process.exitCode=1;}
finally {
  await browser.close();
  await writeFile(path.join(output,'report.json'),JSON.stringify({checks,errors,snapshot:metadata,chartRows:chart?.bars.length,replay},null,2));
  console.log(JSON.stringify({checks:checks.length,errors,snapshot:metadata?.id}));
}
