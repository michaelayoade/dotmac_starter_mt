// A fresh session shows every default column that fits, at all seven widths; a saved choice that is
// empty (or only the required column) means the defaults; a card shows title, badge and one more value.
//   BASE=http://127.0.0.1:8007 node default-columns.cjs      Exit 0 pass, 1 failed, 77 no browser.
let chromium;
try { ({chromium} = require('playwright')); } catch (error) { console.log('skip: playwright not installed'); process.exit(77); }
const BASE = process.env.BASE || 'http://127.0.0.1:8007';
const WIDTHS = [320, 360, 390, 768, 1024, 1366, 1440];
// The defaults each list declares (its column catalogue marks them default on).
const LISTS = JSON.parse(process.env.LISTS || JSON.stringify([
    {path: '/list', required: 'name', defaults: ['Name', 'Account', 'Status', 'Segment', 'Created']},
    {path: '/tickets', required: 'id', defaults: ['Ticket', 'Subject', 'Status', 'Assignee', 'Created']},
]));
const failures = [];
const {resetColumns} = require('./reset-columns.cjs');
(async () => {
    let browser;
    try { browser = await chromium.launch({channel: 'chrome'}); } catch (error) { console.log('skip: no browser'); process.exit(77); }
    for (const list of LISTS) await resetColumns(browser, BASE, list.path); // nothing saved from an earlier rule
    for (const w of WIDTHS) {
        for (const list of LISTS) {
            for (const query of ['', '?columns=', '?columns=' + (list.required || '')]) {
                const tag = `${w}px ${list.path}${query}`;
                const context = await browser.newContext({viewport: {width: w, height: 800}}); // fresh: nothing saved
                const page = await context.newPage();
                await page.goto(BASE + list.path + query);
                const m = await page.evaluate(() => {
                    const shown = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && !e.hasAttribute('data-fit-hidden') && getComputedStyle(e).visibility !== 'hidden'; };
                    const heads = [...document.querySelectorAll('.dmui-table__heading')].filter(shown).map((h) => h.textContent.trim());
                    const row = document.querySelector('.dmui-table__row');
                    const cells = row ? [...row.querySelectorAll('.dmui-table__cell')].filter(shown).map((c) => c.textContent.trim()).filter(Boolean) : [];
                    const hidden = [...document.querySelectorAll('.dmui-table__heading[data-fit-hidden]')].map((h) => h.textContent.trim());
                    const ticked = [...document.querySelectorAll('input.dmui-columns__box:checked')].map((b) => b.closest('label').textContent.trim());
                    const cards = !!document.querySelector('.dmui-table-wrap--cards') || getComputedStyle(document.querySelector('.dmui-table-wrap')).getPropertyValue('--dmui-layout').includes('cards');
                    return {heads, cells, hidden, ticked, badge: !!(row && [...row.querySelectorAll('.dmui-status-badge')].some(shown)), cards, rows: document.querySelectorAll('.dmui-table__row').length};
                });
                if (m.rows === 0) failures.push(`${tag}: no rows`);
                const missing = list.defaults.filter((d) => !m.ticked.includes(d) && d !== list.defaults[0]);
                if (missing.length) failures.push(`${tag}: the Columns panel does not tick the defaults ${missing.join(', ')}`);
                const lost = list.defaults.filter((d) => !m.heads.includes(d) && !m.hidden.includes(d));
                if (lost.length) failures.push(`${tag}: default columns not shown: ${lost.join(', ')}`);
                // Only what does not fit may be hidden, and the title column is never one of them.
                if (!m.heads.includes(list.defaults[0]) && !m.cells.length) failures.push(`${tag}: the title column is gone`);
                if (m.cells.length < 3) failures.push(`${tag}: a record shows only ${m.cells.length} value(s): ${m.cells.join(' | ')}`);
                if (w <= 400 && !m.badge) failures.push(`${tag}: the phone card shows no badge`);
                await context.close();
            }
        }
    }
    await browser.close();
    if (failures.length) { console.log(failures.join('\n')); process.exit(1); }
    console.log('default columns: pass');
})();
