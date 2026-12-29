// Searching while typing: a refresh never rewrites what is being typed, and after Back or
// "Clear filters" the field shows what the address says.
//   BASE=http://127.0.0.1:8007 LIVE_PATHS=/list,/tickets node live-search.cjs
// Exit 0 pass, 1 failed, 77 no browser.
let chromium;
try { ({chromium} = require('playwright')); } catch (error) { console.log('skip: playwright not installed'); process.exit(77); }
const BASE = process.env.BASE || 'http://127.0.0.1:8007';
const PATHS = (process.env.LIVE_PATHS || '/list,/tickets').split(',');
const failures = [];

(async () => {
    let browser;
    try { browser = await chromium.launch({channel: 'chrome'}); } catch (error) { console.log('skip: no browser'); process.exit(77); }
    for (const path of PATHS) {
        const page = await browser.newPage({viewport: {width: 1366, height: 768}});
        const field = page.locator('form[data-list-form] [data-filter-query]').first();
        const settle = async () => { await page.waitForTimeout(900); await page.waitForLoadState('networkidle'); };
        const addressed = () => new URL(page.url()).searchParams.get('search') || '';
        const expect = async (step, shown, address) => {
            const got = [await field.inputValue(), addressed()];
            if (got[0] !== shown || got[1] !== address) failures.push(`${path} ${step}: field ${JSON.stringify(got[0])}, address ${JSON.stringify(got[1])}`);
        };
        await page.goto(BASE + path);
        await field.pressSequentially('a ', {delay: 40}); await settle();
        await field.pressSequentially('e', {delay: 40}); await settle();
        await expect('space, pause, further typing', 'a e', 'a e');

        await page.goto(BASE + path);
        await field.fill('a'); await settle();
        await page.locator('[data-list-part] th a[href*="sort="]').first().click(); await settle();
        await field.fill('e'); await settle();
        await page.goBack(); await settle();
        await expect('Back', 'a', 'a');
        await page.goForward(); await settle();
        await expect('Forward', 'e', 'e');

        await field.fill('zzzz-none'); await settle();
        await page.getByRole('link', {name: 'Clear filters'}).first().click(); await settle();
        await expect('Clear filters', '', '');
        await page.close();
    }
    await browser.close();
    failures.forEach((f) => console.log('FAIL', f));
    console.log(`${PATHS.length} lists checked, ${failures.length} problems`);
    process.exit(failures.length ? 1 : 0);
})();
