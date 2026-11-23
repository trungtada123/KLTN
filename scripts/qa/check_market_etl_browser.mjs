import { createRequire } from 'node:module';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';

const repo=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const web=process.env.ASTROFI_WEB_URL??'http://127.0.0.1:5173';
const {chromium}=createRequire(path.join(repo,'.runtime/qa-browser/package.json'))('playwright');
const output=path.join(repo,'artifacts/qa/market-etl-browser');
await mkdir(output,{recursive:true});
const browser=await chromium.launch({channel:'chrome',headless:true});
const page=await browser.newPage({viewport:{width:1440,height:1000}});
const errors=[], checks=[];
page.on('pageerror',e=>errors.push(e.message));
const check=(name,value)=>{assert(value,name);checks.push({name,passed:true});};
let metadata,chart;
try {
  const catalog=await (await page.request.get(web+'/api/v1/market/snapshots')).json();
  metadata=catalog.snapshots.find(s=>s.tickers.length===5&&s.tickers.includes('HPG')&&s.tickers.includes('FPT')&&s.data_kind!=='fixture');
  check('five-symbol published SSI snapshot exists',metadata&&metadata.tickers.length===5);
  const historyPath=`/api/v1/market/snapshots/${metadata.id}/history/HPG`;
  const historyResponse=page.waitForResponse(r=>new URL(r.url()).pathname===historyPath);
  await page.goto(`${web}/asset/HPG?snapshot=${encodeURIComponent(metadata.id)}`);
  chart=await (await historyResponse).json();
  check('chart consumes selected snapshot and manifest hash',chart.dataset_snapshot_id===metadata.id&&chart.snapshot.content_hash===metadata.content_hash);
  await page.getByRole('heading',{name:'Lịch sử snapshot đã chọn'}).waitFor();
  check('chart has real history',chart.bars.length>200&&chart.bars.every(b=>b.trading_date===b.timestamp.slice(0,10)));
  await page.screenshot({path:path.join(output,'snapshot-chart.png')});
  await page.getByText('Nguồn dữ liệu của biểu đồ',{exact:true}).click();
  check('manifest hash is visible',await page.getByText(`SHA-256: ${metadata.content_hash}`,{exact:true}).isVisible());
  for (const ticker of metadata.tickers) {
    const response=await page.request.get(`${web}/api/v1/market/snapshots/${encodeURIComponent(metadata.id)}/history/${encodeURIComponent(ticker)}`);
    const history=await response.json();
    check(`${ticker} has validated trading dates in the same snapshot`,response.ok()
      && history.snapshot.content_hash===metadata.content_hash
      && history.bars.length>0
      && history.bars.every(bar=>bar.trading_date===bar.timestamp.slice(0,10)));
  }
  const missing=await page.request.get(web+'/api/v1/market/snapshots/not-published/history/HPG');
  check('history returns 404 for an unknown snapshot',missing.status()===404);
  check('no runtime JS errors',errors.length===0);
  await page.setViewportSize({width:390,height:844});
  for(const route of ['market','asset/HPG']){
    await page.goto(`${web}/${route}`);
    await page.waitForTimeout(1000);
    check(route+' snapshot controls fit mobile viewport',await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await page.screenshot({path:path.join(output,route.replaceAll('/','-')+'-mobile.png')});
  }
} catch(e){errors.push(e.message);process.exitCode=1;}
finally {
  await browser.close();
  await writeFile(path.join(output,'report.json'),JSON.stringify({checks,errors,snapshot:metadata,chartRows:chart?.bars.length},null,2));
  console.log(JSON.stringify({checks:checks.length,errors,snapshot:metadata?.id}));
}
