// Build the GitHub Pages demo site.
//
// Drives the live dashboard (tools/serve.py on the demo database) in headless
// Chrome, records every API response it fetches while clicking through all
// junctions, and writes a static copy of the dashboard that replays them.
//
//   python tools/serve.py --db demo.db --port 8010      (in another terminal)
//   node tools/build_pages.js http://localhost:8010 ../site
//
// Needs the `playwright` package and a Chrome install (CHROME env var to override the path).
const fs = require('fs');
const path = require('path');
const { chromium } = require('playwright');

const BASE = process.argv[2] || 'http://localhost:8010';
const OUT = path.resolve(process.argv[3] || path.join(__dirname, '..', '..', 'site'));
const SPLIT = '2026-01-19';     // the demo's intervention day (tools/demo.py: day 15)
const CDAYS = '14';
const CHROME = process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe';

(async () => {
  const browser = await chromium.launch({ executablePath: fs.existsSync(CHROME) ? CHROME : undefined });
  const page = await browser.newPage({ viewport: { width: 1500, height: 1000 } });
  const responses = {};
  page.on('response', async (r) => {
    const u = new URL(r.url());
    if (!u.pathname.startsWith('/api/') || r.status() !== 200) return;
    responses[u.pathname + u.search] = await r.json();
  });
  const idle = () => page.waitForLoadState('networkidle');
  await page.goto(BASE);
  await idle();

  const rows = await page.$$eval('#rank tbody tr', (trs) => trs.length);
  for (let i = 0; i < rows; i++) {
    await page.click(`#rank tbody tr:nth-child(${i + 1})`);
    await idle();
    await page.check('#sevonly'); await idle();
    await page.uncheck('#sevonly'); await idle();
    await page.fill('#split', SPLIT);
    await page.fill('#cdays', CDAYS);
    await page.$eval('#ctrl', (s) => [...s.options].forEach((o) => (o.selected = true)));
    for (const sev of [false, true]) {
      await page.setChecked('#csev', sev);
      await page.click('#runcmp');
      await idle();
    }
    await page.setChecked('#csev', false);
  }
  await browser.close();

  // the snapshot is replayed for "now", so devices must not look offline because time moved on
  for (const k of Object.keys(responses)) {
    if (k.startsWith('/api/devices')) responses[k].devices.forEach((d) => (d.online = true));
  }

  const src = path.join(__dirname, '..', 'sj_server', 'static', 'index.html');
  const snapshot = JSON.stringify({ split: SPLIT, cdays: CDAYS, responses }).replace(/</g, '\\u003c');
  // function replacement: a plain string would treat "$" in the text as a pattern
  const html = fs.readFileSync(src, 'utf8').replace(
    /<script>(\r?\n)const \$/,
    (_, nl) => `<script>window.SJ_STATIC = ${snapshot};</script>${nl}<script>${nl}const $`);
  if (html.indexOf('window.SJ_STATIC =') < 0) throw new Error('could not inject the snapshot');
  fs.mkdirSync(path.join(OUT, 'dashboard'), { recursive: true });
  fs.writeFileSync(path.join(OUT, 'dashboard', 'index.html'), html);
  console.log(`recorded ${Object.keys(responses).length} API responses -> ${path.join(OUT, 'dashboard', 'index.html')}`);
})();
