// Browser check of the shared list at the sizes people use. Run against any page that draws
// the shared list (the showcase's /list by default):
//   BASE=http://127.0.0.1:8007 LIST_PATH=/list node list-layout.cjs
// Exit 0 = pass, 1 = failed, 77 = no browser available (skipped).
let chromium;
try { ({chromium} = require('playwright')); } catch (error) { console.log('skip: playwright not installed'); process.exit(77); }
const BASE = process.env.BASE || 'http://127.0.0.1:8007';
const PATH = process.env.LIST_PATH || '/list';
const SIZES = [[320, 700], [360, 740], [390, 844], [768, 1024], [1024, 768], [1366, 768], [1440, 900]];
const failures = [];
const check = (ok, message) => { if (!ok) failures.push(message); };

(async () => {
    let browser;
    try { browser = await chromium.launch({channel: 'chrome'}); } catch (error) { console.log('skip: no browser'); process.exit(77); }
    for (const [w, h] of SIZES) {
        const page = await browser.newPage({viewport: {width: w, height: h}});
        const errors = [];
        page.on('pageerror', (e) => errors.push(String(e)));
        await page.goto(BASE + PATH);
        await page.waitForTimeout(300);
        const tag = `${w}x${h}`;
        const m = await page.evaluate(() => {
            const row = document.querySelector('.dmui-table__row');
            const wrap = document.querySelector('.dmui-table-wrap');
            const inside = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.left >= -1 && r.right <= innerWidth + 1; };
            const visibleCells = [...row.querySelectorAll('td')].filter((td) => td.getBoundingClientRect().width > 0);
            return {
                sideways: document.documentElement.scrollWidth > innerWidth + 1,
                wrapScrolls: wrap.scrollWidth > wrap.clientWidth + 1,
                cellsInside: visibleCells.every((td) => td.getBoundingClientRect().right <= innerWidth + 1),
                menuInside: row.querySelector('.dmui-row-menu__summary') ? inside(row.querySelector('.dmui-row-menu__summary')) : true, // a list without row actions has none to hide
                title: visibleCells.some((td) => td.classList.contains('dmui-table__cell--title') && inside(td)),
                rail: document.querySelector('[data-shell]').getAttribute('data-rail'),
            };
        });
        const fill = await page.evaluate(() => {
            const wrap = document.querySelector('.dmui-table-wrap');
            const table = wrap.querySelector('table');
            const cards = getComputedStyle(table).display === 'block';
            const gap = wrap.clientWidth - table.getBoundingClientRect().width;
            // would a hidden column fit? show the highest-priority hidden one and see if it overflows
            const hiddenCells = [...table.querySelectorAll('[data-fit-hidden]')];
            let fitsWithMore = false;
            if (hiddenCells.length) {
                const cols = [...table.querySelectorAll('colgroup > col')];
                const idx = cols.map((c, i) => [Number(c.getAttribute('data-priority') || 1), i]).filter(([p, i]) => p > 1 && table.querySelector('tr > :nth-child(' + (i + 1) + ')[data-fit-hidden]')).sort((a, b) => a[0] - b[0] || a[1] - b[1])[0][1];
                const cells = table.querySelectorAll('tr > :nth-child(' + (idx + 1) + ')');
                cells.forEach((c) => c.removeAttribute('data-fit-hidden'));
                fitsWithMore = wrap.scrollWidth <= wrap.clientWidth + 1;
                cells.forEach((c) => c.setAttribute('data-fit-hidden', ''));
            }
            return {cards, gap, fitsWithMore};
        });
        check(fill.cards || fill.gap <= 2, `${tag}: the table stops ${Math.round(fill.gap)}px short of its card`);
        check(!fill.fitsWithMore, `${tag}: a column is hidden although it would fit`);
        check(!m.sideways, `${tag}: the page scrolls sideways`);
        check(!m.wrapScrolls, `${tag}: the table scrolls inside itself (a column is cut off)`);
        check(m.cellsInside, `${tag}: a cell reaches beyond the window`);
        check(m.menuInside && m.title, `${tag}: name or row actions are not visible`);
        if (w >= 640 && w < 1024) check(m.rail === 'collapsed', `${tag}: the menu is not the icon rail by default`);
        // panels: one at a time, inside the window; Escape and outside click close; focus returns
        await page.locator('summary:has-text("Filters")').click();
        const apply = await page.evaluate(() => { const r = document.querySelector('.dmui-toolbar__filters [data-filter-apply]').getBoundingClientRect(); return [r.top, r.bottom, r.left, r.right, innerHeight]; });
        check(apply[0] >= 0 && apply[1] <= apply[4] + 1 && apply[2] >= 0 && apply[3] <= w + 1, `${tag}: the Apply button is not fully in view`);
        let s = await page.evaluate(() => { const r = document.querySelector('.dmui-toolbar__filters .dmui-toolbar__sheet').getBoundingClientRect(); return [r.left, r.right]; });
        check(s[0] >= -1 && s[1] <= w + 1, `${tag}: the Filters panel reaches outside the window`);
        await page.locator('summary:has-text("Columns")').click();
        s = await page.evaluate(() => { const r = document.querySelector('.dmui-columns .dmui-toolbar__sheet').getBoundingClientRect(); return [r.left, r.right]; });
        check(s[0] >= -1 && s[1] <= w + 1, `${tag}: the Columns panel reaches outside the window`);
        check((await page.locator('details[data-panel][open], details[data-row-menu][open]').count()) === 1, `${tag}: two panels are open at once`);
        await page.keyboard.press('Escape');
        check((await page.locator('details[open]').count()) === 0, `${tag}: Escape did not close the panel`);
        check((await page.evaluate(() => document.activeElement.innerText.trim())) === 'Columns', `${tag}: focus did not return to the panel button`);
        await page.locator('summary:has-text("Filters")').click();
        await page.mouse.click(w - 4, 4);
        check((await page.locator('details[data-panel][open]').count()) === 0, `${tag}: a click outside did not close the panel`);
        // bulk bar: visible while a row far down is ticked, clear of the focused control
        const boxes = page.locator('[data-select-row]');
        const n = await boxes.count();
        if (n > 0) { // a list without row selection has no bulk bar
            await boxes.nth(n - 1).focus();
            await boxes.nth(n - 1).press('Space');
            await page.waitForTimeout(150);
            const bar = await page.evaluate(() => {
                const bar = document.querySelector('[data-bulk-bar]');
                const b = bar.getBoundingClientRect(); const f = document.activeElement.getBoundingClientRect();
                return {hidden: bar.hidden, inView: b.top >= 0 && b.bottom <= innerHeight + 1, clear: f.bottom <= b.top + 1 || f.top >= b.bottom - 1};
            });
            check(!bar.hidden && bar.inView, `${tag}: the bulk bar is not visible with a row ticked`);
            check(bar.clear, `${tag}: the bulk bar covers the focused control`);
        }
        check(errors.length === 0, `${tag}: script errors ${errors.join(';')}`);
        await page.close();
    }
    // the home: figures stay inside the window at every size
    for (const [w, h] of SIZES) {
        const page = await browser.newPage({viewport: {width: w, height: h}});
        await page.goto(BASE + (process.env.HOME_PATH || '/home'));
        await page.waitForTimeout(200);
        const home = await page.evaluate(() => ({
            sideways: document.documentElement.scrollWidth > innerWidth + 1,
            outside: [...document.querySelectorAll('.dmui-figure')].filter((f) => { const r = f.getBoundingClientRect(); return r.left < -1 || r.right > innerWidth + 1; }).length,
            figures: document.querySelectorAll('.dmui-figure').length,
        }));
        check(home.figures > 0, `home ${w}: no figures`);
        check(!home.sideways && home.outside === 0, `home ${w}: a figure reaches outside the window or the page scrolls sideways`);
        await page.close();
    }
    // cards: the three dots sit in the same corner on every card
    for (const [w, h] of [[390, 844], [1366, 768]]) {
        const page = await browser.newPage({viewport: {width: w, height: h}});
        await page.goto(BASE + PATH + (PATH.includes('?') ? '&' : '?') + 'view=cards');
        const offsets = await page.evaluate(() => [...document.querySelectorAll('.dmui-table__row')].filter((r) => r.querySelector('.dmui-row-menu__summary')).slice(0, 8).map((r) => {
            const c = r.getBoundingClientRect(); const m = r.querySelector('.dmui-row-menu__summary').getBoundingClientRect();
            return `${Math.round(c.right - m.right)},${Math.round(m.top - c.top)}`;
        }));
        check(new Set(offsets).size <= 1, `${w}: the card menu moves between cards (${[...new Set(offsets)].join(' / ')})`);
        await page.close();
    }
    await browser.close();
    if (failures.length) { console.log(failures.join('\n')); process.exit(1); }
    console.log('list layout: pass');
})();
