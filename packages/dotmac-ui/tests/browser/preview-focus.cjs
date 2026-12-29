// Closing a preview returns focus to the record that opened it: after Close, after Escape, after
// the list was refreshed in place under the open preview, and to the list when the record is gone.
//   BASE=http://127.0.0.1:8007 node preview-focus.cjs     Exit 0 pass, 1 failed, 77 no browser.
let chromium;
try { ({chromium} = require('playwright')); } catch (error) { console.log('skip: playwright not installed'); process.exit(77); }
const BASE = process.env.BASE || 'http://127.0.0.1:8007';
const failures = [];
const where = () => document.activeElement && (document.activeElement.getAttribute('data-peek') || ('<' + document.activeElement.tagName.toLowerCase() + ' ' + (document.activeElement.getAttribute('data-list-refresh') !== null ? 'list' : document.activeElement.className) + '>'));
(async () => {
    let browser;
    try { browser = await chromium.launch({channel: 'chrome'}); } catch (error) { console.log('skip: no browser'); process.exit(77); }
    for (const [w, h] of [[390, 844], [1366, 800]]) {
        for (const path of (process.env.PREVIEW_PATHS || '/tickets,/list').split(',')) {
            for (const how of ['close', 'escape', 'refreshed', 'gone']) {
                const tag = `${w}px ${path} ${how}`;
                const page = await browser.newPage({viewport: {width: w, height: h}});
                await page.goto(BASE + path);
                const link = page.locator('.dmui-table__row a[data-peek]').nth(2);
                const ref = await link.getAttribute('data-peek');
                await link.scrollIntoViewIfNeeded();
                await link.click();
                await page.waitForSelector('dialog[open] [data-qv-record]');
                if (how === 'refreshed' || how === 'gone') {
                    await page.evaluate(([r, drop]) => {
                        const old = document.querySelector(`a[data-peek="${r}"]`);
                        const part = old.closest('[data-list-part]');
                        part.innerHTML = part.innerHTML; // what an in-place refresh does: new elements
                        if (drop) document.querySelector(`a[data-peek="${r}"]`).closest('tr, li, article').remove();
                    }, [ref, how === 'gone']);
                }
                if (how === 'escape') await page.keyboard.press('Escape');
                else await page.locator('dialog[open] [data-qv-close]').click();
                await page.waitForFunction(() => !document.querySelector('dialog[open]'));
                await page.waitForTimeout(200);
                const now = await page.evaluate(where);
                if (how === 'gone') { if (!/list/.test(now)) failures.push(`${tag}: focus is on ${now}, expected the list`); }
                else if (now !== ref) failures.push(`${tag}: focus is on ${now}, expected ${ref}`);
                await page.close();
            }
        }
    }
    await browser.close();
    if (failures.length) { console.log(failures.join('\n')); process.exit(1); }
    console.log('preview focus: pass');
})();
