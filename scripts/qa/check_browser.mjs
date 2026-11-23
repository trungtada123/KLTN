// Uses a separate temporary browser profile, never the user's signed-in profile.
import { createRequire } from 'node:module';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const web = process.env.ASTROFI_WEB_URL ?? 'http://127.0.0.1:5173';
const require = createRequire(path.join(repo, '.runtime/qa-browser/package.json'));
const { chromium } = require('playwright');
const output = path.join(repo, 'artifacts/qa/browser');
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ channel: 'chrome', headless: true });
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
const errors = [], serverErrors = [], pages = [], interactions = [];
page.on('pageerror', error => errors.push(error.message));
page.on('response', response => {
  if (response.status() >= 500) serverErrors.push({ path: new URL(response.url()).pathname, status: response.status() });
});
try {
  for (const route of ['/chat', '/market', '/news', '/portfolio', '/connections']) {
    const response = await page.goto(web + route, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('#root > *', { timeout: 15000 });
    await page.waitForTimeout(2500);
    const body = await page.locator('body').innerText();
    const filename = route.slice(1) + '.png';
    await page.screenshot({ path: path.join(output, filename), fullPage: true });
    pages.push({ route, status: response.status(), text: body, screenshot: filename,
      horizontalOverflow: await page.evaluate(() => document.documentElement.scrollWidth > innerWidth),
      inputs: await page.locator('input,textarea').evaluateAll(nodes => nodes.map(n => ({ tag:n.tagName, placeholder:n.getAttribute('placeholder'), type:n.getAttribute('type') }))),
      buttons: await page.getByRole('button').allTextContents() });
    console.log(route, response.status(), body.length, 'characters');
  }
  await page.goto(web + '/market');
  await page.getByPlaceholder('Tìm mã hoặc tên doanh nghiệp').fill('HPG');
  await page.waitForTimeout(500);
  interactions.push({name:'market ticker filter',passed:await page.locator('tbody tr').count()===1});
  await page.goto(web + '/backtest');
  await page.waitForURL(web + '/market');
  await page.getByRole('heading',{name:'Thị trường cổ phiếu',exact:true}).waitFor();
  interactions.push({name:'legacy backtest URL returns to Market',passed:true});
  interactions.push({name:'Market has no backtest link',passed:await page.locator('a[href^="/backtest"]').count()===0});
  const retired = await page.request.post(web + '/api/v1/backtests',{data:{}});
  interactions.push({name:'retired backtest API returns 404',passed:retired.status()===404,status:retired.status()});
  await page.goto(web + '/chat');
  await page.getByPlaceholder('Hỏi về giá, tin tức hoặc báo cáo tài chính…').fill('Tổng tài sản SHS tại ngày 30/06/2025 là bao nhiêu đồng?');
  await page.getByRole('button',{name:'Gửi câu hỏi',exact:true}).click();
  await page.getByText(/17\.333\.232\.799\.014/).first().waitFor({timeout:120000});
  interactions.push({name:'chat submit grounded SHS answer',passed:true});
  await page.screenshot({path:path.join(output,'chat-shs-result.png'),fullPage:true});
  await page.reload();
  await page.getByText(/17\.333\.232\.799\.014/).first().waitFor({timeout:20000});
  interactions.push({name:'chat history survives browser reload',passed:true});
  const ownIdentity = await page.evaluate(()=>({id:localStorage.getItem('astrofi_selected_conversation_v1'),key:localStorage.getItem('astrofi_conversation_key_v1')}));
  if(ownIdentity.id&&ownIdentity.key){
    const removed=await page.request.delete(web + '/api/v1/conversations/'+ownIdentity.id,{headers:{'X-Conversation-Key':ownIdentity.key}});
    const absent=await page.request.get(web + '/api/v1/conversations/'+ownIdentity.id,{headers:{'X-Conversation-Key':ownIdentity.key}});
    interactions.push({name:'test conversation cleanup',passed:[200,204].includes(removed.status())&&absent.status()===404,status:removed.status()});
  }
  await page.setViewportSize({width:390,height:844});
  await page.goto(web + '/chat');
  await page.waitForTimeout(2000);
  await page.screenshot({path:path.join(output,'chat-mobile.png'),fullPage:true});
  pages.push({route:'/chat mobile', horizontalOverflow:await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)});
} catch(error) {
  errors.push(error.message);
} finally {
  await browser.close();
  await writeFile(path.join(output, 'report.json'), JSON.stringify({pages, interactions, errors, serverErrors}, null, 2));
}
process.exitCode = errors.length || serverErrors.length || pages.some(p=>p.horizontalOverflow) || interactions.some(i=>!i.passed) ? 1 : 0;
