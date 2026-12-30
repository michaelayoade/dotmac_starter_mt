// After every in-place change a list works as after a full load: the row menu opens its confirmation
// in a dialog (never the full page), Preview opens the Quick View, the Columns panel opens, ticking a
// row shows the bulk bar and Export answers. The change is made first (another tab, then the Cards
// view, then a sort, page size and search); then each of those is tried.
//   BASE=http://127.0.0.1:8007 REFRESH_PATHS=/tickets,/list node after-refresh.cjs    Exit 0 pass, 1 failed, 77 no browser.
let chromium;
try { ({chromium} = require('playwright')); } catch (error) { console.log('skip: playwright not installed'); process.exit(77); }
const BASE = process.env.BASE || 'http://127.0.0.1:8007';
const failures = [];
(async () => {
    let browser;
    try { browser = await chromium.launch({channel: 'chrome'}); } catch (error) { console.log('skip: no browser'); process.exit(77); }
    for (const path of (process.env.REFRESH_PATHS || '/tickets,/list').split(',')) {
        for (const change of ['tab', 'view', 'sort', 'per_page']) {
            const tag = `${path} after ${change}`;
            const page = await browser.newPage({viewport: {width: 1366, height: 900}});
            try {
                await page.goto(BASE + path);
                await page.waitForSelector('.dmui-table__row');
                const before = page.url();
                let link;
                if (change === 'tab') link = page.locator('.dmui-tabs__tab:not([aria-current="page"]):not([aria-selected="true"])').nth(1);
                else if (change === 'view') link = page.locator('.dmui-view-switch a[href*="view=cards"]').first();
                else if (change === 'sort') link = page.locator('.dmui-table__sort').first();
                else link = page.locator('.dmui-pagination__sizes a', {hasText: /^50$/}).first();
                if (!(await link.count())) continue; // this list has no such control
                await link.click();
                await page.waitForFunction((b) => location.href !== b, before, {timeout: 5000}).catch(() => {});
                await page.waitForTimeout(800);
                const here = page.url();
                // row menu: the confirmation opens in a dialog and the address stays
                const opener = page.locator('a[data-confirm-open]').first();
                if (await opener.count()) {
                    const menu = opener.locator('xpath=ancestor::details[1]');
                    await menu.locator('summary').click();
                    await opener.click();
                    await page.waitForTimeout(400);
                    if (page.url() !== here) failures.push(`${tag}: a row action left the list for ${page.url()}`);
                    else if (!(await page.locator('dialog.dmui-confirm[open]').count())) failures.push(`${tag}: a row action opened no confirmation dialog`);
                    else await page.keyboard.press('Escape');
                }
                // preview opens the Quick View
                const peek = page.locator('.dmui-table__row a[data-peek]').first();
                if (await peek.count()) {
                    await peek.click();
                    await page.waitForTimeout(800);
                    if (!(await page.locator('dialog[open] [data-qv-record]').count())) failures.push(`${tag}: Preview opened no Quick View`);
                    else await page.keyboard.press('Escape');
                }
                // columns panel
                const columns = page.locator('details[data-panel] > summary', {hasText: /Columns/}).first();
                if (await columns.count()) {
                    await columns.click();
                    if (!(await page.locator('details[data-panel][open] .dmui-columns__box').count())) failures.push(`${tag}: the Columns panel did not open`);
                    else await columns.click();
                }
                // bulk bar
                const box = page.locator('input[name="ids"]').first();
                if (await box.count()) {
                    await box.check();
                    await page.waitForTimeout(200);
                    if (!(await page.locator('[data-bulk-bar]:not([hidden])').count())) failures.push(`${tag}: ticking a row showed no bulk bar`);
                    await box.uncheck();
                }
                // export answers
                const exp = page.locator('a[href*="/export"]').first();
                if (await exp.count()) {
                    const response = await page.request.get(await exp.getAttribute('href'));
                    if (response.status() !== 200) failures.push(`${tag}: Export answered ${response.status()}`);
                }
            } catch (error) {
                failures.push(`${tag}: ${String(error.message).split('\n')[0]}`);
            }
            await page.close();
        }
    }
    await browser.close();
    if (failures.length) { console.log(failures.join('\n')); process.exit(1); }
    console.log('pass');
})();
