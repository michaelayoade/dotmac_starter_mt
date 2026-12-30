// Settings at scale: every setting on one page loads fast, search finds one, a group is two clicks away,
// Changed / Needs attention narrow the list, and a phone has no sideways scroll.
//   BASE=http://127.0.0.1:8007 HUB_PATH=/settings/hub node settings-scale.cjs
let chromium;
try { ({chromium} = require('playwright')); } catch (error) { console.log('skip: playwright not installed'); process.exit(77); }
const BASE = process.env.BASE || 'http://127.0.0.1:8007';
const HUB = process.env.HUB_PATH || '/settings/hub';
const MAX_LOAD_MS = Number(process.env.MAX_LOAD_MS || 1500);
const MAX_H_DESKTOP = Number(process.env.MAX_H_DESKTOP || 1600); // a section page at 1366x768
const MAX_H_PHONE = Number(process.env.MAX_H_PHONE || 2600); // and at 390
const MAX_SECTION = Number(process.env.MAX_SECTION || 20);
const EXPECT_MIN = Number(process.env.EXPECT_MIN || 700);
const SAMPLE_WORDS = (process.env.SAMPLE_WORDS || 'drift,smtp,vllm,invoice,wireguard,quiet hours').split(',');
const failures = [];
(async () => {
    let browser;
    try { browser = await chromium.launch({channel: 'chrome'}); } catch (error) { console.log('skip: no browser'); process.exit(77); }
    for (const [w, h] of [[320, 700], [390, 844], [768, 1024], [1024, 768], [1366, 768]]) {
        const page = await browser.newPage({viewport: {width: w, height: h}});
        await page.goto(BASE + HUB, {waitUntil: 'load'});
        const m = await page.evaluate(() => ({ms: performance.getEntriesByType('navigation')[0].loadEventEnd, sideways: document.documentElement.scrollWidth > innerWidth + 1}));
        if (m.ms > MAX_LOAD_MS) failures.push(`${w}: the settings page took ${Math.round(m.ms)} ms to load`);
        if (m.sideways) failures.push(`${w}: the page scrolls sideways`);
        // Every section page: one page shows one section, never taller than the target, and together they hold every setting.
        if (w === 1366 || w === 390) {
            const hrefs = await page.evaluate(() => [...document.querySelectorAll('.dmui-settings__groups > :not(:first-child) .dmui-settings__page')].map((a) => a.getAttribute('href')));
            const limit = w >= 1024 ? MAX_H_DESKTOP : MAX_H_PHONE;
            let total = 0; let tallest = 0; let biggest = 0;
            for (const href of hrefs) {
                await page.goto(BASE + href);
                const r = await page.evaluate(() => ({h: document.documentElement.scrollHeight, items: document.querySelectorAll('.dmui-settings__item').length, side: document.documentElement.scrollWidth - innerWidth}));
                total += r.items; tallest = Math.max(tallest, r.h); biggest = Math.max(biggest, r.items);
                if (r.h > limit) failures.push(`${w}: ${href} is ${r.h}px tall, over ${limit}px`);
                if (r.items > MAX_SECTION) failures.push(`${w}: ${href} shows ${r.items} settings, over ${MAX_SECTION}`);
                if (r.side > 1) failures.push(`${w}: ${href} scrolls sideways`);
            }
            if (total < EXPECT_MIN) failures.push(`${w}: the section pages hold ${total} settings, expected at least ${EXPECT_MIN}`);
            console.log(`  ${w}px: ${hrefs.length} section pages, ${total} settings, tallest ${tallest}px, most on a page ${biggest}`);
            // Any setting in three steps: open settings, type its name, Enter (two), and its place is named.
            const sample = await page.evaluate(() => [...document.querySelectorAll('.dmui-settings__page')].length);
            for (const word of SAMPLE_WORDS) {
                await page.goto(BASE + HUB);
                const box = page.locator('.dmui-settings__search input');
                await box.fill(word); await box.press('Enter'); await page.waitForLoadState();
                const found = await page.locator('.dmui-settings__item').count();
                const placed = await page.locator('.dmui-settings__item .dmui-field-notes__hint a').count();
                if (found < 1) failures.push(`${w}: searching "${word}" found nothing`);
                else if (placed !== found) failures.push(`${w}: ${found - placed} of ${found} results for "${word}" do not say where they live`);
            }
            // Changed and Needs attention across all groups, with the count per group in the menu.
            for (const show of ['changed', 'attention']) {
                await page.goto(`${BASE}${HUB}?g=*&show=${show}`);
                const info = await page.evaluate(() => ({
                    groups: [...document.querySelectorAll('.dmui-settings__group-title .dmui-settings__filter-count, .dmui-settings__groups > .dmui-settings__pages .dmui-settings__filter-count')].map((c) => Number(c.textContent)),
                    filter: Number([...document.querySelectorAll('.dmui-settings__filter')].find((f) => f.getAttribute('aria-current'))?.querySelector('.dmui-settings__filter-count')?.textContent || -1),
                    items: document.querySelectorAll('.dmui-settings__item').length,
                }));
                if (info.items < 1) failures.push(`${w}: ${show} across all groups shows nothing`);
                if (info.groups.length < 3) failures.push(`${w}: the menu shows a count for only ${info.groups.length} groups under ${show}`);
                const sum = info.groups.slice(1).reduce((a, b) => a + b, 0);
                if (info.filter > 0 && sum !== info.filter) failures.push(`${w}: ${show}: the groups count ${sum} but the filter says ${info.filter}`);
            }
        }
        // The page names the open place, in the heading and in the closed phone menu; empty fields show their default.
        await page.goto(BASE + HUB + '?g=billing&s=prepaid');
        const named = await page.evaluate(() => ({
            heading: (document.querySelector('.dmui-settings__current') || {}).textContent,
            title: (document.querySelector('.dmui-settings__jump-title') || {}).textContent,
            empty: [...document.querySelectorAll('.dmui-settings__item input[type="text"], .dmui-settings__item input[type="number"]')].filter((i) => i.value === '' && !i.placeholder).length,
            gap: (() => { const n = document.querySelector('.dmui-settings__item .dmui-field-notes'); if (!n) return null; const f = n.previousElementSibling.getBoundingClientRect(); return n.getBoundingClientRect().top - f.bottom; })(),
        }));
        if (named.heading !== 'Billing / Prepaid') failures.push(`${w}: the heading says "${named.heading}"`);
        // the closed menu names the open page itself; the heading above it names group and page
        if (named.title.trim() !== 'Prepaid') failures.push(`${w}: the closed menu says "${named.title}"`);
        if (named.empty > 0) failures.push(`${w}: ${named.empty} empty fields show neither a default nor "Not set"`);
        await page.goto(BASE + HUB + '?g=*&show=attention');
        const gap = await page.evaluate(() => { const n = document.querySelector('.dmui-settings__item .dmui-field-notes'); const f = n && n.previousElementSibling.getBoundingClientRect(); return n ? n.getBoundingClientRect().top - f.bottom : null; });
        if (gap !== null && gap < 2) failures.push(`${w}: the note touches its field (${gap}px)`);
        // The editor itself (every field kind, notes, advanced, value list) fits the window.
        await page.goto(BASE + '/settings');
        const wide = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
        if (wide > 1) failures.push(`${w}: the settings editor runs ${wide}px beyond the window`);
        // The file control is our button and the file's name, not the browser's own.
        const imageField = page.locator('[data-image-field]').first();
        if ((await imageField.count()) > 0) {
            const look = await imageField.evaluate((f) => {
                const input = f.querySelector('input[type="file"]');
                const button = f.querySelector('label.dmui-button');
                const r = input.getBoundingClientRect();
                return {tiny: r.width <= 2 && r.height <= 2, button: !!button && button.getBoundingClientRect().width > 0, name: (f.querySelector('[data-image-name]') || {}).textContent};
            });
            if (!look.tiny) failures.push(`${w}: the browser's own file control is drawn`);
            if (!look.button) failures.push(`${w}: the file control has no shared button`);
            await imageField.locator('input[type="file"]').setInputFiles({name: 'brand-logo.png', mimeType: 'image/png', buffer: Buffer.from('x')});
            const shown = (await imageField.locator('[data-image-name]').innerText()).trim();
            if (shown !== 'brand-logo.png') failures.push(`${w}: the chosen file's name is not shown (${shown})`);
            await imageField.locator('input[type="file"]').focus();
            const ring = await imageField.locator('input[type="file"] + label.dmui-button').evaluate((l) => getComputedStyle(l).outlineStyle);
            if (ring === 'none') failures.push(`${w}: keyboard focus on the file control shows no ring`);
        }
        await page.goto(BASE + HUB);
        const q = page.locator('.dmui-settings__search input');
        await q.fill('drift'); await q.press('Enter'); await page.waitForLoadState();
        if ((await page.locator('.dmui-settings__item').count()) < 1) failures.push(`${w}: search found nothing`);
        await page.goto(BASE + HUB);
        if (w < 640) await page.locator('.dmui-settings__jump-title').click();
        const group = page.locator('.dmui-settings__group-title').nth(2); await group.click();
        await group.locator('..').locator('.dmui-settings__page').first().click(); await page.waitForLoadState();
        if ((await page.locator('.dmui-settings__item').count()) < 1) failures.push(`${w}: a group opened no settings`);
        // Changed: every item shown says it changed.
        await page.goto(BASE + HUB + '?g=*&show=changed');
        const changed = await page.locator('.dmui-settings__item').count();
        const marked = await page.locator('.dmui-settings__item', {hasText: 'Changed'}).count();
        if (changed < 1 || marked !== changed) failures.push(`${w}: Changed shows ${changed} settings, ${marked} marked changed`);
        // Saving: edit one setting, Save, and the page confirms it.
        await page.goto(BASE + HUB);
        const field = page.locator('.dmui-settings__item input[type="text"]').first();
        await field.fill('saved-by-test');
        await page.locator('form[data-unsaved-guard] button[type="submit"]').last().click();
        await page.waitForURL(/msg=saved/);
        if ((await page.locator('.dmui-messages').innerText().catch(() => '')).trim() === '') failures.push(`${w}: saving shows no confirmation`);
        // Keyboard only: reach the search box with Tab, search with Enter, then save with Enter in a field.
        await page.goto(BASE + HUB);
        let reached = false;
        for (let i = 0; i < 60 && !reached; i += 1) {
            await page.keyboard.press('Tab');
            reached = await page.evaluate(() => document.activeElement && document.activeElement.matches('.dmui-settings__search input'));
        }
        if (!reached) failures.push(`${w}: the settings search cannot be reached with the keyboard`);
        else {
            await page.keyboard.type('drift');
            await Promise.all([page.waitForURL(/q=drift/), page.keyboard.press('Enter')]);
            if ((await page.locator('.dmui-settings__item').count()) < 1) failures.push(`${w}: keyboard search found nothing`);
            const first = page.locator('.dmui-settings__item input[type="text"], .dmui-settings__item select').first();
            if ((await first.count()) > 0) {
                await first.focus();
                const tag = await first.evaluate((e) => e.tagName);
                if (tag === 'INPUT') { await page.keyboard.type('x'); await page.keyboard.press('Enter'); await page.waitForURL(/msg=saved/); }
            }
        }
        // A keyboard user can open a group and its first page.
        await page.goto(BASE + HUB);
        if (w < 640) await page.locator('.dmui-settings__jump-title').focus().then(() => page.keyboard.press('Enter')).catch(() => {});
        const title = page.locator('.dmui-settings__group-title').nth(2);
        await title.focus(); await page.keyboard.press('Enter');
        const pageLink = title.locator('..').locator('.dmui-settings__page').first();
        await pageLink.focus();
        await Promise.all([page.waitForURL(/g=/), page.keyboard.press('Enter')]);
        if ((await page.locator('.dmui-settings__item').count()) < 1) failures.push(`${w}: a group opened from the keyboard shows no settings`);
        await page.close();
    }
    await browser.close();
    if (failures.length) { console.log(failures.join('\n')); process.exit(1); }
    console.log('settings at scale: pass');
})();
