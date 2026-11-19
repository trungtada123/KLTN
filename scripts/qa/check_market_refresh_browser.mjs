// Measure UI polling with a controlled cache response; never writes simulated prices to DB.
import {createRequire} from 'node:module';
import {mkdir,writeFile} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import assert from 'node:assert/strict';
const repo=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const {chromium}=createRequire(path.join(repo,'.runtime/qa-browser/package.json'))('playwright');
const output=path.join(repo,'artifacts/qa/etl-handoff');
await mkdir(output,{recursive:true});
const browser=await chromium.launch({channel:'chrome',headless:true});
const page=await browser.newPage({viewport:{width:1440,height:1000}});
const errors=[],upstream=[];
page.on('pageerror',e=>errors.push(e.message));
page.on('request',r=>{const u=new URL(r.url());if(u.hostname.endsWith('ssi.com.vn')||u.pathname.startsWith('/api/v1/market/ssi/'))upstream.push(r.url());});
try{
  await page.goto('http://127.0.0.1:5173/market');
  await page.getByLabel('Tìm mã toàn thị trường').fill('HPG');
  const row=page.getByRole('region',{name:'Bảng mã toàn thị trường'}).locator('tbody tr').filter({has:page.getByRole('link',{name:'HPG',exact:true})});
  await row.waitFor();
  const payload=await(await page.request.get('http://127.0.0.1:5173/api/v1/market/full/instruments?search=HPG')).json();
  const baseline=payload.items.find(i=>i.ticker==='HPG').price;
  const controlled=Number(baseline)+1234;
  const shown=new Intl.NumberFormat('vi-VN',{maximumFractionDigits:2}).format(controlled);
  let fulfilled=0;
  await page.route('**/api/v1/market/full/instruments?**',async route=>{
    const response=await route.fetch();
    const body=await response.json();
    body.items=body.items.map(item=>item.ticker==='HPG'?{...item,price:controlled}:item);
    fulfilled++;
    await route.fulfill({response,json:body});
  });
  const start=Date.now();
  await row.getByText(shown,{exact:true}).waitFor({timeout:10000});
  const latency=Date.now()-start;
  assert(fulfilled>0&&latency<=10000&&errors.length===0&&upstream.length===0);
  await page.unrouteAll({behavior:'wait'});
  const after=await(await page.request.get('http://127.0.0.1:5173/api/v1/market/full/instruments?search=HPG')).json();
  assert(Number(after.items.find(i=>i.ticker==='HPG').price)===Number(baseline),'controlled price must not reach DB');
  const report={kind:'controlled_cached_API_response_to_real_browser_polling',
    'ui_refresh_observed_ms':latency,'browser_errors':errors,'upstream_requests':upstream,
    'database_price_unchanged':true,'provider_latency_measured':false};
  await writeFile(path.join(output,'browser-refresh.json'),JSON.stringify(report,null,2));
  console.log(JSON.stringify(report));
}finally{await browser.close();}
