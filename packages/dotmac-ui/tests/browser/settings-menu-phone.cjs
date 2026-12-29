// On a phone the settings groups menu is closed on first load, on every settings page (brand pages
// included); on a desktop it is open. A page that forgets settings.js leaves it open at 390.
//   BASE=http://127.0.0.1:8007 SETTINGS_PAGES=/settings/hub,/admin/settings/organisation node settings-menu-phone.cjs
let chromium;
try { ({chromium} = require('playwright')); } catch (error) { console.log('skip: playwright not installed'); process.exit(77); }
const BASE = process.env.BASE || 'http://127.0.0.1:8007';
const PAGES = (process.env.SETTINGS_PAGES || '').split(',').filter(Boolean);
const failures = [];
(async () => {
    let browser;
    try { browser = await chromium.launch({channel: 'chrome'}); } catch (error) { console.log('skip: no browser'); process.exit(77); }
    for (const [w, h, shouldBeOpen] of [[320, 700, false], [390, 844, false], [1366, 768, true]]) {
        for (const path of PAGES) {
            const context = await browser.newContext({viewport: {width: w, height: h}});
            const page = await context.newPage();
            const response = await page.goto(BASE + path, {waitUntil: 'load'});
            if (!response || response.status() >= 400) { failures.push(`${path}: answers ${response && response.status()}`); await context.close(); continue; }
            await page.waitForTimeout(150);
            const state = await page.evaluate(() => { const d = document.querySelector('details[data-settings-nav]'); return d ? d.open : null; });
            if (state === null) failures.push(`${path}: no groups menu at ${w}px`);
            else if (state !== shouldBeOpen) failures.push(`${path}: the groups menu is ${state ? 'open' : 'closed'} at ${w}px`);
            await context.close();
        }
    }
    await browser.close();
    if (failures.length) { console.log(failures.join('\n')); process.exit(1); }
    console.log(`settings-menu-phone: pass (${PAGES.length} pages, 3 widths)`);
})();
