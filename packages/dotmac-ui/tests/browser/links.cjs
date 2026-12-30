// Every link on every page leads somewhere that answers. In test mode an app answers 400 for a
// query parameter its list does not declare, so a link carrying one fails here with the page it is on.
//   BASE=http://127.0.0.1:8007 PAGES=/list,/home node links.cjs      Exit 0 pass, 1 failed, 77 no browser.
let chromium;
try { ({chromium} = require('playwright')); } catch (error) { console.log('skip: playwright not installed'); process.exit(77); }
const BASE = process.env.BASE || 'http://127.0.0.1:8007';
const PAGES = (process.env.PAGES || '/list,/tickets,/home,/settings,/settings/hub,/parts').split(',');
const SKIP = (process.env.LINK_SKIP || '/out,/logout,/search').split(',');
const failures = [];
(async () => {
    let browser;
    try { browser = await chromium.launch({channel: 'chrome'}); } catch (error) { console.log('skip: no browser'); process.exit(77); }
    const seen = new Set();
    for (const path of PAGES) {
        const context = await browser.newContext({viewport: {width: 1366, height: 900}});
        const page = await context.newPage();
        const response = await page.goto(BASE + path);
        if (!response || response.status() >= 400) failures.push(`${path}: the page itself answers ${response && response.status()}`);
        const links = await page.evaluate(() => [...document.querySelectorAll('a[href], form[method="get" i][action]')].map((e) => e.getAttribute('href') || e.getAttribute('action')));
        for (const raw of new Set(links)) {
            if (!raw || raw.startsWith('#') || raw.startsWith('mailto:') || raw.startsWith('javascript:')) continue;
            const url = new URL(raw, BASE + path);
            if (url.origin !== new URL(BASE).origin) continue;
            if (SKIP.some((s) => url.pathname === s)) continue;
            const key = url.pathname + url.search;
            if (seen.has(key)) continue;
            seen.add(key);
            const got = await page.request.get(url.href, {maxRedirects: 5}).catch((error) => ({status: () => 0, text: async () => String(error)}));
            if (got.status() >= 400 || got.status() === 0) failures.push(`${path}: link ${key} answers ${got.status()} ${(await got.text()).slice(0, 120).replace(/\s+/g, ' ')}`);
        }
        await context.close();
    }
    await browser.close();
    if (failures.length) { console.log(failures.join('\n')); process.exit(1); }
    console.log(`links: pass (${seen.size} distinct links)`);
})();
