import {createRequire} from 'node:module';
import {mkdir,writeFile} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import assert from 'node:assert/strict';

const repo=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../..');
const {chromium}=createRequire(path.join(repo,'.runtime/qa-browser/package.json'))('playwright');
const output=path.join(repo,'artifacts/qa/chat-orchestrator-audit-20261116/browser');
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
  await page.getByLabel('Câu hỏi của bạn').fill('Giải thích SMA bằng lời dễ hiểu, không cần giá hiện tại.');
  const resultResponse=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/v1/query/stream'&&r.request().method()==='POST',{timeout:90000});
  await page.getByRole('button',{name:'Gửi câu hỏi',exact:true}).click();
  const response=await resultResponse;
  const packets=(await response.text()).split(/\r?\n\r?\n/);
  const payloads=packets.filter(p=>p.includes('data: ')).map(p=>({
    kind:p.split(/\r?\n/)[0],data:JSON.parse(p.split('data: ')[1]),
  }));
  const result=payloads.find(p=>p.kind==='event: result')?.data;
  conversation=result?.conversation_id;
  report.result={status:result?.status,warnings:result?.warnings,hasSynthesis:!!result?.synthesis};
  report.progress=payloads.filter(p=>p.kind==='event: progress').map(p=>p.data);
  check('actual streamed conversation completed',result?.status==='success');
  check('general branch did not create market-number claims',result.claims.length===0&&result.sections.every(s=>s.service==='general'));
  check('final synthesis returned conceptual explanation',result.synthesis?.answer.includes('Giải thích chung:'));
  check('server reported real general and final stages',['general','synthesis'].every(stage=>report.progress.some(e=>e.stage===stage&&e.state==='running')&&report.progress.some(e=>e.stage===stage&&e.state==='completed')));
  await page.getByRole('region',{name:'Tổng hợp',exact:true}).waitFor();
  const chips=page.locator('.chat-agent-chip');
  await page.waitForFunction(()=>document.querySelectorAll('.chat-agent-chip.status-completed').length>=2);
  check('UI shows separate general and synthesis agents',(await chips.allTextContents()).some(t=>t.includes('Giải thích'))&&(await chips.allTextContents()).some(t=>t.includes('Tổng hợp')));
  check('no active processing remains after completed stream',await page.locator('.chat-agent-chip.status-running').count()===0);
  await page.screenshot({path:path.join(output,'desktop.png'),fullPage:true});
  await page.setViewportSize({width:390,height:844});
  check('chat answer fits mobile',await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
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
