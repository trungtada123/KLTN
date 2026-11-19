import { createRequire } from 'node:module';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const web = process.env.ASTROFI_WEB_URL ?? 'http://127.0.0.1:5173';
const { chromium } = createRequire(path.join(repo, '.runtime/qa-browser/package.json'))('playwright');
const output = path.join(repo, 'artifacts/qa/workspace-ui');
await mkdir(output, { recursive: true });
const browser = await chromium.launch({ channel: 'chrome', headless: true });
const report = { pages: [], interactions: [], errors: [] };
try {
  for (const [mode, width, height, theme] of [['desktop',1440,1000,'light'],['mobile',390,844,'light'],['dark',1440,1000,'dark'],['narrow',320,740,'light'],['tablet',768,1024,'light']]) {
    const context = await browser.newContext({ viewport: { width, height }, reducedMotion: 'reduce' });
    await context.addInitScript(theme => localStorage.setItem('astrofi_theme', theme), theme);
    const page = await context.newPage();
    page.on('pageerror', error => report.errors.push(error.message));
    for (const route of ['/market','/asset/FPT','/chat','/portfolio','/news','/connections']) {
      await page.goto(`${web}${route}`, { waitUntil: 'domcontentloaded' });
      await page.locator('main h1').waitFor();
      await page.waitForTimeout(1300);
      const name = route.replaceAll('/','-').slice(1);
      await page.screenshot({ path: path.join(output, `${mode}-${name}.png`), fullPage: true });
      const metrics = await page.evaluate(() => ({
        title: document.title,
        width: innerWidth,
        contentWidth: document.documentElement.scrollWidth,
        headings: Array.from(document.querySelectorAll('h1')).map(x => x.textContent),
        unlabeledInputs: Array.from(document.querySelectorAll('main input,main select,main textarea')).filter(x => !x.getAttribute('aria-label') && !x.labels?.length && !x.getAttribute('aria-labelledby')).map(x => x.outerHTML.slice(0,160)),
      }));
      report.pages.push({ mode, route, ...metrics });
      assert(metrics.contentWidth <= width + 1, `${mode} ${route} overflows: ${metrics.contentWidth}`);
      assert.equal(metrics.unlabeledInputs.length, 0, `${route} has unlabeled fields`);
      assert(metrics.title.includes('Astro Fi'), 'Missing page title');
      if (route === '/market') {
        assert.equal(await page.getByRole('region',{name:'Lịch sử từ snapshot ETL'}).count(),0,'Admin snapshot tools leaked into market page');
        assert.equal(await page.locator('#market-operations').count(),0,'Admin operations leaked into market page');
        if (width >= 1000) assert((await page.locator('.market-toolbar').boundingBox()).y < 700,'Search is buried below operations');
        if (width <= 700) {
          const price = await page.getByRole('columnheader',{name:'Giá nguồn',exact:true}).boundingBox();
          assert(price.x + price.width <= width,'Mobile price requires horizontal scrolling');
        }
        const contrasts = await page.evaluate(() => {
          const style = getComputedStyle(document.documentElement);
          const token = name => style.getPropertyValue(name).trim();
          const luminance = hex => {
            const rgb = hex.replace('#','').match(/../g).map(v=>parseInt(v,16)/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4);
            return rgb[0]*.2126+rgb[1]*.7152+rgb[2]*.0722;
          };
          const ratio = (a,b) => { const x=luminance(token(a)),y=luminance(token(b));return (Math.max(x,y)+.05)/(Math.min(x,y)+.05); };
          return Object.fromEntries(['--text-main','--text-secondary','--text-muted','--price-up','--price-down'].map(t=>[t,ratio(t,'--bg-surface')]));
        });
        report.pages.at(-1).criticalTextContrasts = contrasts;
        assert(Object.values(contrasts).every(r=>r>=4.5),'Critical text contrast is below 4.5:1');
      }
    }
    await context.close();
  }
  const context = await browser.newContext({ viewport: {width:1440,height:1000} });
  const page = await context.newPage();
  const check = name => report.interactions.push({name,passed:true});
  await page.goto('http://127.0.0.1:5173/market');
  await page.keyboard.press('Tab');
  assert.equal(await page.locator(':focus').innerText(),'Đi tới nội dung');
  await page.keyboard.press('Enter');
  assert.equal(await page.locator(':focus').getAttribute('id'),'research-content');
  check('Keyboard skip link reaches main content');
  const table = page.getByRole('region',{name:'Bảng mã toàn thị trường'});
  await page.getByLabel('Sàn thị trường').selectOption('HNX');
  await page.waitForFunction(()=>document.querySelector('.market-quotes-table tbody td:nth-child(3)')?.textContent==='HNX');
  assert((await table.locator('tbody tr td:nth-child(3)').allTextContents()).every(s=>s==='HNX'));
  check('Exchange filter returns the requested board');
  await page.getByLabel('Sàn thị trường').selectOption('');
  await page.getByLabel('Tìm mã toàn thị trường').fill('FPT');
  await table.getByRole('link',{name:'FPT',exact:true}).waitFor();
  check('Search finds a stock');
  await page.getByLabel('Tìm mã toàn thị trường').fill('zzzzzzmissing');
  await page.getByRole('heading',{name:'Chưa có mã khớp'}).waitFor();
  await page.getByRole('button',{name:'Xóa bộ lọc'}).click();
  await page.waitForFunction(()=>document.querySelectorAll('.market-quotes-table tbody tr').length===50);
  check('Empty search can be reset');
  await page.getByLabel('Tìm mã cổ phiếu',{exact:true}).fill('FPT');
  await page.getByLabel('Tìm mã cổ phiếu',{exact:true}).press('Enter');
  await page.getByRole('heading',{name:'FPT',exact:true}).waitFor();
  check('Global search opens the stock profile');
  await page.getByRole('button',{name:'Chuyển sang giao diện tối',exact:true}).last().click();
  assert.equal(await page.locator('html').getAttribute('data-theme'),'dark');
  await page.reload();
  assert.equal(await page.locator('html').getAttribute('data-theme'),'dark');
  check('Theme choice persists across reloads');
  await page.setViewportSize({width:390,height:844});
  await page.getByRole('button',{name:'Thêm',exact:true}).click();
  const dialog = page.getByRole('dialog');
  await dialog.waitFor();
  assert(await dialog.evaluate(n=>n.contains(document.activeElement)));
  await page.keyboard.press('Escape');
  await dialog.waitFor({state:'hidden'});
  assert.equal(await page.locator(':focus').innerText(),'Thêm');
  check('Mobile menu opens, traps initial focus and returns it on Escape');
  await context.close();
  assert.equal(report.errors.length,0,'Browser errors');
} finally {
  await writeFile(path.join(output,'report.json'), JSON.stringify(report,null,2));
  await browser.close();
}
console.log(JSON.stringify({pages:report.pages.length,interactions:report.interactions.length,errors:report.errors}));
