// Two clicks: every figure opens its filtered list, and the list opens the preview.
// A module runs this on its own figures:
//   BASE=http://127.0.0.1:8007 HOME_PATH=/home TWO_CLICKS='[{"figure":"Unassigned"}]' node two-clicks.cjs
// Each entry: figure (its label). The check reads the figure's number, clicks it (click 1), expects
// that many rows (or a full first page when the number is larger), clicks the first record (click 2)
// and expects the preview open with a title and facts. Exit 0 pass, 1 failed, 77 no browser.
let chromium;
try { ({chromium} = require('playwright')); } catch (error) { console.log('skip: playwright not installed'); process.exit(77); }
const BASE = process.env.BASE || 'http://127.0.0.1:8007';
const HOME = process.env.HOME_PATH || '/home';
let SPEC = process.env.TWO_CLICKS ? JSON.parse(process.env.TWO_CLICKS) : null; // null: every figure on the page that links somewhere
const SIZES = [[390, 844], [1366, 768]];
const failures = [];

// Figures that load after the page (hx-trigger=load) are waited for: a card is real once nothing is busy.
async function settled(page) {
    await page.waitForLoadState('networkidle');
    await page.waitForFunction(() => !document.querySelector('[aria-busy="true"]'), null, {timeout: 10000}).catch(() => {});
}
(async () => {
    let browser;
    try { browser = await chromium.launch({channel: 'chrome'}); } catch (error) { console.log('skip: no browser'); process.exit(77); }
    if (SPEC === null) {
        const probe = await browser.newPage({viewport: {width: 1366, height: 900}});
        await probe.goto(BASE + HOME);
        await settled(probe);
        const labels = await probe.evaluate(() => [...document.querySelectorAll('.dmui-figure')].filter((f) => f.querySelector('a.dmui-figure__link')).map((f) => f.querySelector('.dmui-figure__label').textContent.trim()));
        await probe.close();
        SPEC = labels.map((figure) => ({figure}));
        if (SPEC.length < 4) failures.push(`only ${SPEC.length} linked figures found on ${HOME}`);
    }
    for (const [w, h] of SIZES) {
        for (const entry of SPEC) {
            const tag = `${w}px ${entry.figure}`;
            const page = await browser.newPage({viewport: {width: w, height: h}});
            const errors = [];
            page.on('pageerror', (e) => errors.push(String(e)));
            await page.goto(BASE + HOME);
            await settled(page);
            const card = page.locator('.dmui-figure', {has: page.locator('.dmui-figure__label', {hasText: new RegExp('^' + entry.figure + '$')})}).first();
            if ((await card.count()) === 0) { failures.push(`${tag}: no such figure on the home page`); await page.close(); continue; }
            const number = Number((await card.locator('.dmui-figure__value').innerText()).replace(/[^0-9]/g, ''));
            await card.locator('a.dmui-figure__link').click(); // click 1
            await page.waitForLoadState();
            const rows = await page.locator('.dmui-table__row').count();
            // The list's own total: "1-25 / 45" under the table (nothing there means no rows).
            const summary = await page.locator('.dmui-pagination__summary').first().innerText().catch(() => '');
            const total = /\/\s*(\d+)/.test(summary) ? Number(/\/\s*(\d+)/.exec(summary)[1]) : 0;
            const perPage = Number(new URL(page.url()).searchParams.get('per_page') || 25);
            if (entry.rows === undefined && total !== number) failures.push(`${tag}: the figure says ${number} but the list it opens has ${total} (${page.url().replace(BASE, '')})`);
            const wantRows = entry.rows !== undefined ? entry.rows : Math.min(number, perPage);
            if (rows !== wantRows) failures.push(`${tag}: the figure says ${number} but the list shows ${rows} rows, expected ${wantRows}`);
            if (number === 0) { await page.close(); continue; } // nothing to open
            const peek = page.locator('.dmui-table__row a[data-peek]').first();
            if ((await peek.count()) === 0) { failures.push(`${tag}: the list rows offer no preview`); await page.close(); continue; }
            await peek.click(); // click 2
            try {
                await page.waitForSelector('dialog[open] [data-qv-record]', {timeout: 5000});
                const title = (await page.locator('dialog[open] [data-qv-title]').innerText()).trim();
                const facts = await page.locator('dialog[open] .dmui-quick-view__fact').count();
                if (!title) failures.push(`${tag}: the preview has no title`);
                if (facts === 0) failures.push(`${tag}: the preview shows no facts`);
            } catch (error) { failures.push(`${tag}: the preview did not open`); }
            if (errors.length) failures.push(`${tag}: script errors ${errors.join(';')}`);
            await page.close();
        }
    }
    await browser.close();
    if (failures.length) { console.log(failures.join('\n')); process.exit(1); }
    console.log('two clicks: pass');
})();
