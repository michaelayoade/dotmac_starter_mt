// Every page at all seven widths: nothing runs past the window, nothing needs sideways scrolling,
// no script errors, and a list's first record starts near the top on a phone.
//   BASE=http://127.0.0.1:8007 node all-pages.cjs      Exit 0 pass, 1 failed, 77 no browser.
let chromium;
try { ({chromium} = require('playwright')); } catch (error) { console.log('skip: playwright not installed'); process.exit(77); }
const BASE = process.env.BASE || 'http://127.0.0.1:8007';
const WIDTHS = [320, 360, 390, 768, 1024, 1366, 1440];
const PAGES = (process.env.PAGES || '/list,/tickets,/home,/settings,/settings/hub,/parts,/parts?state=filters,/parts?state=columns,/parts?state=rowmenu,/form').split(',');
const FIRST_RECORD_MAX = Number(process.env.FIRST_RECORD_MAX || 240);
const failures = [];
(async () => {
    let browser;
    try { browser = await chromium.launch({channel: 'chrome'}); } catch (error) { console.log('skip: no browser'); process.exit(77); }
    for (const w of WIDTHS) {
        for (const path of PAGES) {
            const tag = `${w}px ${path}`;
            const page = await browser.newPage({viewport: {width: w, height: w < 600 ? 800 : 900}});
            const errors = [];
            page.on('pageerror', (e) => errors.push(String(e)));
            await page.goto(BASE + path);
            await page.waitForTimeout(150);
            const m = await page.evaluate(() => {
                const W = document.documentElement.clientWidth;
                const past = [];
                for (const e of document.querySelectorAll('body *')) {
                    const r = e.getBoundingClientRect();
                    if (!r.width || r.right <= W + 1) continue;
                    const st = getComputedStyle(e);
                    const shut = e.closest('details:not([open])');
                    if (shut && !e.closest('summary')) continue; // closed: nothing is drawn
                    if (st.position === 'fixed' || st.visibility === 'hidden' || st.display === 'none') continue;
                    // Inside a box that scrolls on its own (a wide table) is allowed.
                    let scrolls = false;
                    for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) {
                        const o = getComputedStyle(p).overflowX;
                        if (o === 'auto' || o === 'scroll' || o === 'hidden') { scrolls = true; break; }
                    }
                    if (!scrolls) past.push(`${e.tagName.toLowerCase()}.${String(e.className).split(' ')[0]} +${Math.round(r.right - W)}`);
                }
                const row = document.querySelector('.dmui-table__row');
                return {sideways: document.documentElement.scrollWidth - innerWidth, past: past.slice(0, 4), first: row ? Math.round(row.getBoundingClientRect().top) : null};
            });
            if (m.sideways > 1) failures.push(`${tag}: scrolls sideways by ${m.sideways}px`);
            if (m.past.length) failures.push(`${tag}: runs past the window: ${m.past.join(', ')}`);
            if (w <= 480 && /^\/(list|tickets)/.test(path) && m.first !== null && m.first > FIRST_RECORD_MAX) failures.push(`${tag}: the first record starts at ${m.first}px`);
            if (errors.length) failures.push(`${tag}: script errors ${errors.join(';')}`);
            await page.close();
        }
    }
    await browser.close();
    if (failures.length) { console.log(failures.join('\n')); process.exit(1); }
    console.log('all pages at seven widths: pass');
})();
