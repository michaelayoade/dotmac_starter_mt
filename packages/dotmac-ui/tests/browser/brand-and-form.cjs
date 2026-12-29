// Logos keep their ratio, stay inside their place's size, and bring the name beside them when drawn
// under the minimum height; the sticky Save bar covers no field or focused control; form cards sit
// in two columns aligned at the top. All seven widths, light and dark.
//   BASE=... LOGO_PATH=/parts FORM_PATH=/form node brand-and-form.cjs     Exit 0 pass, 1 failed, 77 no browser.
let chromium;
try { ({chromium} = require('playwright')); } catch (error) { console.log('skip: playwright not installed'); process.exit(77); }
const BASE = process.env.BASE || 'http://127.0.0.1:8007';
const LOGO = process.env.LOGO_PATH || '/parts';
const FORM = process.env.FORM_PATH || '/form';
const WIDTHS = [320, 360, 390, 768, 1024, 1366, 1440];
const CAP = {shell: [32, 160], signin: [56, 240]};
const failures = [];
(async () => {
    let browser;
    try { browser = await chromium.launch({channel: 'chrome'}); } catch (error) { console.log('skip: no browser'); process.exit(77); }
    for (const w of WIDTHS) {
        for (const theme of ['light', 'dark']) {
            const page = await browser.newPage({viewport: {width: w, height: 800}});
            await page.goto(`${BASE}${LOGO}${LOGO.includes('?') ? '&' : '?'}theme=${theme}`);
            await page.waitForTimeout(250);
            const marks = await page.evaluate(() => [...document.querySelectorAll('.logo-sample [data-brand-mark]')].map((m) => {
                const img = [...m.querySelectorAll('img')].find((i) => i.getBoundingClientRect().height > 0);
                const r = img.getBoundingClientRect();
                const place = /dmui-brand-mark--(\w+)/.exec(m.className)[1];
                return {place, w: r.width, h: r.height, nw: img.naturalWidth, nh: img.naturalHeight, beside: m.hasAttribute('data-name-beside'), nameShown: !m.querySelector('[data-brand-name]').hidden, alt: img.getAttribute('alt'), min: Number(m.getAttribute('data-min-height'))};
            }));
            if (marks.length < 8) failures.push(`${w}px ${theme}: only ${marks.length} logo samples`);
            for (const m of marks) {
                const tag = `${w}px ${theme} ${m.place} ${m.nw}x${m.nh}`;
                const [maxH, maxW] = CAP[m.place];
                if (m.h > maxH + 0.5 || m.w > maxW + 0.5) failures.push(`${tag}: drawn ${m.w.toFixed(1)}x${m.h.toFixed(1)}, over ${maxW}x${maxH}`);
                const ratio = (m.w / m.h) / (m.nw / m.nh);
                if (m.h > 2 && m.w > 2 && Math.abs(ratio - 1) > 0.08) failures.push(`${tag}: the ratio is not kept (${ratio.toFixed(2)})`);
                if ((m.h < m.min) !== m.beside || m.beside !== m.nameShown) failures.push(`${tag}: drawn ${m.h.toFixed(1)}px high but the name is ${m.nameShown ? 'shown' : 'not shown'}`);
                if (m.beside && m.alt !== '') failures.push(`${tag}: the name is shown and the picture is also named`);
                if (!m.beside && !m.alt) failures.push(`${tag}: the picture has no name`);
            }
            await page.close();
        }
        // The form: two aligned cards, a Save bar that covers nothing.
        const page = await browser.newPage({viewport: {width: w, height: 700}});
        await page.goto(BASE + FORM);
        const cards = await page.evaluate(() => [...document.querySelectorAll('.dmui-layout-grid--form > .dmui-section-card')].map((c) => { const r = c.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top + scrollY)]; }));
        const columns = new Set(cards.map((c) => c[0])).size;
        const wantColumns = w >= 640 ? 2 : 1;
        if (cards.length < 4) failures.push(`${w}px form: only ${cards.length} form cards`);
        if (columns !== wantColumns) failures.push(`${w}px form: ${columns} card columns, expected ${wantColumns}`);
        if (wantColumns === 2) { const firstRow = cards.filter((c) => c[1] === cards[0][1]); if (firstRow.length !== 2) failures.push(`${w}px form: cards in a row do not start at the same height`); }
        const tight = await page.evaluate(() => [...document.querySelectorAll('.dmui-section-card__body .dmui-field')].map((f, i, all) => { const n = all[i + 1]; return n && n.parentElement === f.parentElement ? n.getBoundingClientRect().top - f.getBoundingClientRect().bottom : 99; }).filter((g) => g < 6).length);
        if (tight > 0) failures.push(`${w}px form: ${tight} fields sit closer than 6px to the next label`);
        const bar = page.locator('.dmui-form-actions--sticky');
        const box = async () => bar.evaluate((b) => { const r = b.getBoundingClientRect(); return {top: r.top, bottom: r.bottom, vh: innerHeight}; });
        let b = await box();
        if (!(b.bottom <= b.vh + 1 && b.top < b.vh)) failures.push(`${w}px form: the Save bar is not in view at the top of the page`);
        // Tab through every control: none may sit under the bar.
        const count = await page.locator('form input, form select, form textarea, form button, form a[href]').count();
        for (let i = 0; i < Math.min(count + 2, 60); i += 1) {
            await page.keyboard.press('Tab');
            const hit = await page.evaluate(() => {
                const a = document.activeElement; const bar = document.querySelector('.dmui-form-actions--sticky');
                if (!a || !bar || bar.contains(a) || !a.closest('form')) return null;
                const r = a.getBoundingClientRect(); const s = bar.getBoundingClientRect();
                return r.bottom > s.top + 1 && r.top < s.bottom - 1 ? (a.id || a.name || a.tagName) : null;
            });
            if (hit) { failures.push(`${w}px form: the Save bar covers the focused control ${hit}`); break; }
        }
        await page.mouse.wheel(0, 100000);
        await page.waitForTimeout(100);
        const last = await page.evaluate(() => { const f = [...document.querySelectorAll('.dmui-field')].pop().getBoundingClientRect(); const s = document.querySelector('.dmui-form-actions--sticky').getBoundingClientRect(); return f.bottom <= s.top + 1 || f.top >= s.bottom; });
        if (!last) failures.push(`${w}px form: the Save bar covers the last field at the end of the page`);
        await page.close();
    }
    await browser.close();
    if (failures.length) { console.log(failures.join('\n')); process.exit(1); }
    console.log('brand and form: pass');
})();
