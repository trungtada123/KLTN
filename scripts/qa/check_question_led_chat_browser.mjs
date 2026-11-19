import {createRequire} from 'node:module';
import {mkdir,writeFile} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import assert from 'node:assert/strict';

const repo=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const {chromium}=createRequire(path.join(repo,'.runtime/qa-browser/package.json'))('playwright');
const output=path.join(repo,'artifacts/qa/question-led-market/browser');
await mkdir(output,{recursive:true});
const browser=await chromium.launch({channel:'chrome',headless:true});
const context=await browser.newContext({viewport:{width:1440,height:1000},reducedMotion:'reduce'});
const page=await context.newPage();
const report={checks:[],errors:[]};
let conversation;
function check(name,value){assert.ok(value,name);report.checks.push(name);}
page.on('pageerror',error=>report.errors.push(error.message));
try {
  await page.goto('http://127.0.0.1:5173/chat');
  await page.getByLabel('Câu hỏi của bạn').fill('So sánh giá đóng cửa bình quân, giá cao nhất và tổng khối lượng của HPG và FPT trong 5 phiên gần nhất của từng mã.');
  const responsePromise=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/v1/query/stream'&&r.request().method()==='POST',{timeout:90000});
  await page.getByRole('button',{name:'Gửi câu hỏi',exact:true}).click();
  const response=await responsePromise;
  const packets=(await response.text()).split(/\r?\n\r?\n/).filter(p=>p.includes('data: '));
  const result=packets.filter(p=>p.startsWith('event: result')).map(p=>JSON.parse(p.split('data: ')[1]))[0];
  conversation=result?.conversation_id;
  report.result={status:result?.status,warnings:result?.warnings,hasSynthesis:!!result?.synthesis};
  check('stream completed with final synthesis',result?.status==='success'&&!!result?.synthesis);
  check('Market used model SQL',result.sections[0]?.sql_trace?.sql_origin==='model');
  check('model reviewed candidate before execution',result.sections[0]?.sql_trace?.model_review?.performed===true);
  check('one task returned multiple result columns',result.sections.length===1&&result.sections[0].market_query.columns.length>=4);
  const region=page.getByRole('region',{name:'Kết quả SQL thị trường'});
  await region.waitFor();
  check('table shows both tickers',(await region.textContent()).includes('HPG')&&(await region.textContent()).includes('FPT'));
  check('table renders all rows',await region.locator('tbody tr').count()===2);
  check('no misleading missing-news evidence',(await region.textContent()).includes('Chưa có nhận định đủ điều kiện')===false);
  await page.screenshot({path:path.join(output,'desktop.png'),fullPage:true});
  await page.setViewportSize({width:390,height:844});
  check('mobile page fits viewport',await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.screenshot({path:path.join(output,'mobile.png'),fullPage:true});
  check('no browser runtime errors',report.errors.length===0);
} catch(error){report.errors.push(String(error));process.exitCode=1;}
finally {
  try {
    conversation??=await page.evaluate(()=>localStorage.getItem('astrofi_selected_conversation_v1'));
    const key=await page.evaluate(()=>localStorage.getItem('astrofi_conversation_key_v1'));
    if(conversation&&key){
      const deleted=await page.request.delete('http://127.0.0.1:5173/api/v1/conversations/'+conversation,{headers:{'X-Conversation-Key':key}});
      assert.ok(deleted.ok(),'Own QA conversation cleanup failed');
    }
  } catch(error){report.errors.push(String(error));process.exitCode=1;}
  await writeFile(path.join(output,'report.json'),JSON.stringify(report,null,2));
  await browser.close();
}
console.log(JSON.stringify({checks:report.checks.length,errors:report.errors}));
