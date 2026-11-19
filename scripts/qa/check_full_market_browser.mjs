import {createRequire} from 'node:module';
import {mkdir,writeFile} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import assert from 'node:assert/strict';

const repo=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const {chromium}=createRequire(path.join(repo,'.runtime/qa-browser/package.json'))('playwright');
const output=path.join(repo,'artifacts/qa/full-market-browser');
await mkdir(output,{recursive:true});
const browser=await chromium.launch({channel:'chrome',headless:true});
const page=await browser.newPage({viewport:{width:1440,height:1000}});
const checks=[],errors=[],upstream=[],metadata={};
page.on('pageerror',e=>errors.push(e.message));
page.on('request',r=>{const url=new URL(r.url());if(url.hostname.endsWith('ssi.com.vn')||url.pathname.startsWith('/api/v1/market/ssi/'))upstream.push(r.url());});
const check=(name,value)=>{assert(value,name);checks.push({name,passed:true});};
try{
  let status;
  for(let attempt=0;attempt<60;attempt++){
    status=await(await page.request.get('http://127.0.0.1:5173/api/v1/market/full/status')).json();
    if(status.phase==='ready'&&status.worker_running)break;
    await page.waitForTimeout(500);
  }
  check('supervised leader is alive',status.worker_running&&status.leader_lock_held);
  Object.assign(metadata,{dataset_snapshot_id:status.snapshot_id,expected_count:status.expected_count,scope:status.scope});
  check('whole discovered stock universe finished',status.expected_count>1500&&status.failed_count===0&&status.pending_count===0&&status.ready_count+status.no_data_count===status.expected_count);
  const universe=await(await page.request.get('http://127.0.0.1:5173/api/v1/market/full/instruments?limit=200')).json();
  check('active list contains stocks only',universe.items.every(i=>i.asset_type==='Stock')&&Object.keys(status.boards).every(b=>['HOSE','HNX','UPCOM'].includes(b)));
  for(const excluded of ['VNINDEX','VN30','VN30F2612']){
    const found=await(await page.request.get('http://127.0.0.1:5173/api/v1/market/full/instruments?search='+excluded)).json();
    check(excluded+' is excluded',found.items.every(i=>i.ticker!==excluded));
    const detail=await page.request.get('http://127.0.0.1:5173/api/v1/market/full/history/'+excluded);
    check(excluded+' has no active stock profile',detail.status()===404);
  }
  const snapshots=await(await page.request.get('http://127.0.0.1:5173/api/v1/market/snapshots')).json();
  check('mixed-asset snapshots are excluded from active choices',snapshots.snapshots.every(s=>s.asset_scope!=='mixed_assets'));
  const selectedSnapshot=snapshots.snapshots.find(s=>s.id===status.snapshot_id);
  const historyPath=`/api/v1/market/snapshots/${status.snapshot_id}/history/HPG`;
  const historyResponse=page.waitForResponse(r=>new URL(r.url()).pathname===historyPath);
  await page.goto(`http://127.0.0.1:5173/asset/HPG?snapshot=${status.snapshot_id}`);
  const chart=await(await historyResponse).json();
  check('full-market chart pins the selected immutable snapshot',chart.dataset_snapshot_id===status.snapshot_id&&chart.snapshot.content_hash===selectedSnapshot.content_hash&&chart.bars.length>200);
  await page.goto('http://127.0.0.1:5173/market');
  const table=page.getByRole('region',{name:'Bảng mã toàn thị trường'});
  await table.locator('tbody tr').first().waitFor();
  check('page is bounded to 50 rows',await table.locator('tbody tr').count()===50);
  const first=await table.locator('tbody tr').first().innerText();
  const next=page.waitForResponse(r=>r.url().includes('/market/full/instruments?')&&r.url().includes('offset=50'));
  await table.getByRole('button',{name:'Sau',exact:true}).click();await next;
  await page.waitForTimeout(200);
  check('second page contains distinct symbols',await table.locator('tbody tr').first().innerText()!==first);
  await page.getByLabel('Tìm mã toàn thị trường').fill('BNW');
  await table.getByRole('link',{name:'BNW',exact:true}).waitFor();
  await table.getByRole('link',{name:'BNW',exact:true}).click();
  await page.getByRole('heading',{name:'BNW',exact:true}).waitFor();
  await page.getByText(/Đã cách ly 1 dòng sai từ nguồn/).waitFor();
  check('invalid source observation is disclosed',true);
  await page.screenshot({path:path.join(output,'asset-quality.png')});
  await page.goto('http://127.0.0.1:5173/backtest');
  await page.getByLabel('Snapshot dữ liệu đầu vào').selectOption(status.snapshot_id);
  const replay=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/v1/backtests'&&r.request().method()==='POST');
  await page.getByRole('button',{name:'Chạy Backtest',exact:true}).click();
  const response=await replay;const data=await response.json();
  check('full snapshot supports explicit stock subset',response.status()===200&&data.dataset_snapshot_id===status.snapshot_id&&Object.keys(data.calendar_alignment.input_sessions).length===5);
  check('full-market chart and backtest share the identical manifest hash',data.dataset_snapshot.content_hash===chart.snapshot.content_hash);
  check('full-market replay preserves actual chart trading dates',data.start_at.slice(0,10)===chart.bars[0].trading_date&&data.end_at.slice(0,10)===chart.bars.at(-1).trading_date);
  check('snapshot retains no-data and quarantine provenance',data.dataset_snapshot.no_data_symbols.length===status.no_data_count&&data.dataset_snapshot.rejected_count===1);
  await page.screenshot({path:path.join(output,'full-snapshot-backtest.png')});
  await page.setViewportSize({width:390,height:844});
  for(const route of ['market','asset/BNW','backtest']){
    await page.goto('http://127.0.0.1:5173/'+route);await page.waitForTimeout(700);
    check(route+' fits mobile',await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  }
  check('browser only consumes shared cache',upstream.length===0);
  check('no JavaScript runtime errors',errors.length===0);
}catch(error){errors.push(String(error));process.exitCode=1;}
finally{await writeFile(path.join(output,'report.json'),JSON.stringify({...metadata,checks,errors},null,2));await browser.close();}
console.log(JSON.stringify({checks:checks.length,errors}));
