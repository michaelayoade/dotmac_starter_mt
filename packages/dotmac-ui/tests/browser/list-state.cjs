// List state: page, sort, tab, filter, search, columns, rows per page and table/cards keep each other.
// For every ordered pair (A, B): open the list with A applied, use B through its own control, and
// expect A to still be in the address (a page falls back to 1 when B changes which rows there are),
// B to be in the address, and the rows shown to equal what the counts say.
//   BASE=http://127.0.0.1:8007 node list-state.cjs
// Exit 0 pass, 1 failed, 77 no browser.
let chromium;
try { ({chromium} = require('playwright')); } catch (error) { console.log('skip: playwright not installed'); process.exit(77); }
const BASE = process.env.BASE || 'http://127.0.0.1:8007';
const failures = [];
let checked = 0;
let skipped = 0;

const DEFAULT_LISTS = [
    {path: '/list', tab: ['status', 'active', 'Suspended', 'suspended'], filter: ['segment', 'home', 'biz'], search: ['a', 'e'],
        sort: ['account', 'created', 'Created'], columns: ['name,account,created', 'created']},
    {path: '/tickets', tab: ['status', 'closed', 'Pending', 'pending'], filter: ['assignee', 'me', 'none'], search: ['a', 'e'],
        sort: ['created', 'id', 'Ticket'], columns: ['id,subject,created', 'created']},
];
const LISTS = process.env.STATE_LISTS ? JSON.parse(process.env.STATE_LISTS) : DEFAULT_LISTS;
const DIMENSIONS = ['tab', 'filter', 'search', 'sort', 'page', 'per_page', 'view', 'columns'];
// A change to one of these changes which rows there are, or their order: the page goes back to 1.
const RESETS_PAGE = new Set(['tab', 'filter', 'search', 'sort', 'per_page']);

function startQuery(list, dim, extra) {
    const q = new URLSearchParams();
    if (dim === 'tab') q.set(list.tab[0], list.tab[1]);
    if (dim === 'filter') q.set(list.filter[0], list.filter[1]);
    if (dim === 'search') q.set('search', list.search[0]);
    if (dim === 'sort') { q.set('sort', list.sort[0]); q.set('dir', 'desc'); }
    if (dim === 'page') q.set('page', '2');
    if (dim === 'per_page') q.set('per_page', '10');
    if (dim === 'view') q.set('view', 'cards');
    if (dim === 'columns' && !list.columnsSaved) q.set('columns', list.columns[0]); // columnsSaved: the app keeps the choice for the person, not in the address
    for (const [k, v] of Object.entries(extra)) if (!q.has(k)) q.set(k, v);
    return q;
}

async function useControl(page, list, dim) {
    const before = page.url();
    if (dim === 'tab') await page.locator('.dmui-tabs__tab', {hasText: new RegExp('^\\s*' + list.tab[2])}).first().click();
    else if (dim === 'filter') {
        const select = page.locator(`form[data-list-form] select[name="${list.filter[0]}"]`);
        if (!(await select.isVisible())) await page.locator('summary', {hasText: /Filters/}).first().click();
        await select.selectOption(list.filter[2]);
        const apply = page.locator('form[data-list-form] button[type="submit"]').first();
        await page.waitForTimeout(400);
        if (page.url() === before && (await apply.isVisible())) await apply.click();
    } else if (dim === 'search') {
        const box = page.locator('form[data-list-form] input[name="search"]');
        await box.fill(list.search[1]);
        await box.press('Enter');
    } else if (dim === 'sort') await page.locator('.dmui-table__sort', {hasText: list.sort[2]}).first().click();
    else if (dim === 'page') await page.locator('.dmui-pagination__pages a[aria-label="Page 1"], .dmui-pagination__pages a[aria-label="Page 2"]').first().click();
    else if (dim === 'per_page') await page.locator('.dmui-pagination__sizes a', {hasText: /^50$/}).first().click();
    else if (dim === 'view') await page.locator('.dmui-view-switch a[href*="view=cards"]').first().click();
    else if (dim === 'columns') {
        await page.locator('summary', {hasText: /Columns/}).first().click();
        await page.locator(`input.dmui-columns__box[value="${list.columns[1]}"]`).first().uncheck();
        await page.locator('button[name="save"]').first().click();
    }
    await page.waitForFunction((b) => location.href !== b, before, {timeout: 6000}).catch(() => {});
    await page.waitForLoadState('networkidle');
    await page.waitForTimeout(250);
}

const {resetColumns} = require('./reset-columns.cjs');
(async () => {
    let browser;
    try { browser = await chromium.launch({channel: 'chrome'}); } catch (error) { console.log('skip: no browser'); process.exit(77); }
    for (const list of LISTS) {
        for (const a of DIMENSIONS) {
            for (const b of DIMENSIONS) {
                if (a === b) continue;
                if (a === 'view' && b === 'sort') continue; // cards have no column heads to sort by
                const tag = `${list.path} ${a} then ${b}`;
                const page = await browser.newPage({viewport: {width: 1366, height: 900}});
                const errors = [];
                page.on('pageerror', (e) => errors.push(String(e)));
                // Using the pager needs a second page; using the page size needs a smaller one.
                const extra = b === 'page' ? {per_page: '10'} : {};
                const start = startQuery(list, a, extra);
                try {
                    if (a === 'columns' && list.columnsSaved) { await page.goto(BASE + list.path); await useControl(page, list, 'columns'); }
                    await page.goto(`${BASE}${list.path}?${start}`);
                    const had = new URL(page.url()).searchParams;
                    if (a === 'page' && !page.url().includes('page=2')) { /* clamped: fine */ }
                    if (b === 'page' && (await page.locator('.dmui-pagination__pages a[aria-label^="Page"]').count()) === 0) { skipped += 1; await page.close(); continue; } // one page only
                    await useControl(page, list, b);
                    const now = new URL(page.url()).searchParams;
                    for (const [k, v] of start) {
                        if (k === 'page' && (RESETS_PAGE.has(b) || (list.resetsPage || []).includes(b))) continue;
                        if (k === 'per_page' && b === 'per_page') continue;
                        if (k === 'columns' && b === 'columns') continue;
                        if (k === 'view' && b === 'view') continue;
                        if (b === 'tab' && k === list.tab[0]) continue;
                        if (b === 'filter' && k === list.filter[0]) continue;
                        if (b === 'search' && k === 'search') continue;
                        if (b === 'sort' && (k === 'sort' || k === 'dir')) continue;
                        if (now.get(k) !== v) failures.push(`${tag}: lost ${k}=${v}, address is now ${page.url().replace(BASE, '')}`);
                    }
                    if (b === 'page' && now.get('page') !== '1' && !now.get('page')) failures.push(`${tag}: no page in the address`);
                    // The rows shown are what the counts say.
                    const total = await page.evaluate((tabKey) => {
                        const tabs = [...document.querySelectorAll('.dmui-tabs__tab')];
                        const active = tabs.find((t) => t.getAttribute('aria-current') === 'page') || tabs[0];
                        const c = active && active.querySelector('.dmui-tabs__count');
                        return c ? Number(c.textContent.replace(/[^0-9]/g, '')) : null;
                    }, list.tab[0]);
                    const per = Number(now.get('per_page') || 25);
                    const pages = Math.max(1, Math.ceil(total / per));
                    const pg = Math.min(Number(now.get('page') || 1), pages);
                    const want = Math.max(0, Math.min(per, total - (pg - 1) * per));
                    const rows = await page.locator('.dmui-table__row').count();
                    if (total === null || rows !== want) failures.push(`${tag}: the count says ${total} (page ${pg} of ${pages}, ${per} a page, so ${want} rows) but ${rows} rows are shown`);
                    // The controls show what the address says.
                    if (now.get('view') === 'cards' && (await page.locator('.dmui-table-wrap--cards').count()) === 0) failures.push(`${tag}: view=cards but no cards`);
                    if (now.get('search') && (await page.locator('form[data-list-form] input[name="search"]').inputValue()) !== now.get('search')) failures.push(`${tag}: search box does not show the search`);
                    if (list.columnsSaved && a === 'columns' && b !== 'columns' && b !== 'view') {
                        const heads = await page.locator('.dmui-table__heading').allInnerTexts();
                        if (heads.join(' ').toLowerCase().includes(list.columns[1])) failures.push(`${tag}: the saved choice is lost, the ${list.columns[1]} column is back`);
                    }
                    if (now.get('columns') && b === 'columns') {
                        const heads = await page.locator('.dmui-table__heading').allInnerTexts();
                        if (heads.join(' ').toLowerCase().includes(list.columns[1])) failures.push(`${tag}: the ${list.columns[1]} column is still shown`);
                    }
                    checked += 1;
                } catch (error) {
                    failures.push(`${tag}: ${String(error).split('\n')[0]}`);
                }
                if (errors.length) failures.push(`${tag}: script errors ${errors.join(';')}`);
                if (b === 'columns' || (a === 'columns' && list.columnsSaved)) { await page.close(); await resetColumns(browser, BASE, list.path); continue; }
                await page.close();
            }
        }
    }
    await browser.close();
    if (failures.length) { console.log(failures.join('\n')); console.log(`${checked} pairs ok, ${failures.length} problems`); process.exit(1); }
    console.log(`list state: pass (${checked} pairs, ${skipped} with only one page of rows)`);
})();
