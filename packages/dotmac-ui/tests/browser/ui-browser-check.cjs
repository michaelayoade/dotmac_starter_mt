// One command for every shared-UI browser check, on any app's own pages, in fresh sessions.
//   node ui-browser-check.cjs [--base http://127.0.0.1:8006] [--config my-pages.json]
// With no --base it starts the showcase in test mode. The config names the pages, the lists (with
// their default columns and one value to use for each control) and, if present, the home and
// settings pages; a check whose pages are not named is reported as skipped, never as passed.
// Prints a summary per rule and per page. Exit 0 pass, 1 failed, 77 no browser.
const {spawn, spawnSync} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const arg = (name) => { const i = process.argv.indexOf('--' + name); return i > -1 ? process.argv[i + 1] : null; };
const base0 = arg('base') || process.env.UI_CHECK_BASE || '';
const configPath = arg('config') || process.env.UI_CHECK_CONFIG || path.join(__dirname, 'showcase.config.json');
const config = JSON.parse(fs.readFileSync(configPath, 'utf8'));
const only = (arg('only') || '').split(',').filter(Boolean);
const here = __dirname;

function need(message) { console.error(`ui-browser-check cannot run: ${message}`); process.exit(2); }

function preflight(starting) {
    try { require.resolve('playwright'); } catch (error) { need('the node package "playwright" is not installed (set NODE_PATH to a node_modules that has it, or npm install playwright)'); }
    if (starting) {
        const python = process.env.UI_CHECK_PYTHON || 'python3';
        const probe = spawnSync(python, ['-c', 'import dotmac_ui, jinja2'], {cwd: process.env.UI_CHECK_ROOT || path.resolve(here, '../../../..'), encoding: 'utf8'});
        if (probe.error) need(`Python "${python}" cannot be run (${probe.error.message}); pass PYTHON=/path/to/python`);
        if (probe.status !== 0) need(`Python "${python}" lacks the Python packages (dotmac_ui, jinja2): ${(probe.stderr || '').trim().split('\n').pop()}; pass PYTHON=/path/to/the/project/python, or give --base of a running app`);
    }
}

async function startShowcase() {
    const port = 18000 + Math.floor(Math.random() * 1000);
    let errors = '';
    const child = spawn(process.env.UI_CHECK_PYTHON || 'python3', ['-m', 'tools.ui_showcase.server', '--port', String(port)], {
        cwd: process.env.UI_CHECK_ROOT || path.resolve(here, '../../../..'), env: {...process.env, UI_SHOWCASE_STRICT: '1'}, stdio: ['ignore', 'ignore', 'pipe'],
    });
    child.stderr.on('data', (d) => { errors += d; });
    let exited = false;
    child.on('exit', () => { exited = true; });
    for (let i = 0; i < 60 && !exited; i += 1) {
        try { const r = await fetch(`http://127.0.0.1:${port}/`); if (r.ok) return {base: `http://127.0.0.1:${port}`, child}; } catch (error) { /* not up yet */ }
        await new Promise((r) => setTimeout(r, 250));
    }
    child.kill();
    need(`the showcase did not start. Its error:\n${errors.trim() || '(no output)'}`);
}

const lists = config.lists || [];
const RULES = [
    {name: 'links answer (unknown parameters fail)', script: 'links.cjs', needs: true, env: (c) => ({PAGES: c.pages.join(',')})},
    {name: 'every page fits at seven widths', script: 'all-pages.cjs', needs: true, env: (c) => ({PAGES: c.pages.join(',')})},
    ...lists.map((l) => ({name: `list layout ${l.path}`, script: 'list-layout.cjs', needs: true, env: (c) => ({LIST_PATH: l.path, HOME_PATH: c.home || '/'})})),
    {name: 'page, sort, tab, filter, search, columns, page size and view keep each other', script: 'list-state.cjs', needs: lists.length > 0, env: () => ({STATE_LISTS: JSON.stringify(lists)})},
    {name: 'searching while typing keeps what is typed; Back and Clear filters follow the address', script: 'live-search.cjs', needs: lists.length > 0, env: () => ({LIVE_PATHS: lists.map((l) => l.path).join(',')})},
    {name: 'default columns in a fresh session', script: 'default-columns.cjs', needs: lists.length > 0, env: () => ({LISTS: JSON.stringify(lists.map(({path: p, required, defaults}) => ({path: p, required, defaults})))})},
    {name: 'preview returns focus', script: 'preview-focus.cjs', needs: lists.length > 0, env: () => ({PREVIEW_PATHS: lists.map((l) => l.path).join(',')})},
    {name: 'a list works after every in-place change (dialogs, menu, preview, columns, bulk bar, export)', script: 'after-refresh.cjs', needs: lists.length > 0, env: () => ({REFRESH_PATHS: lists.map((l) => l.path).join(',')})},
    {name: 'every figure opens its list with the same total', script: 'two-clicks.cjs', needs: !!config.home, env: (c) => ({HOME_PATH: c.home})},
    {name: 'logo sizes, sticky Save bar, two-column form cards', script: 'brand-and-form.cjs', needs: !!(config.logo && config.form), env: (c) => ({LOGO_PATH: c.logo, FORM_PATH: c.form})},
    {name: 'groups menu is closed on a phone and open on a desktop, on every settings page', script: 'settings-menu-phone.cjs', needs: !!(config.settingsPages && config.settingsPages.length), env: (c) => ({SETTINGS_PAGES: c.settingsPages.join(',')})},
    {name: 'settings at scale', script: 'settings-scale.cjs', needs: !!config.hub, env: (c) => ({HUB_PATH: c.hub})},
];

(async () => {
    let server = null; let base = base0;
    preflight(!base);
    if (base) { try { await fetch(base); } catch (error) { need(`${base} cannot be reached (${error.cause ? error.cause.code || error.cause.message : error.message}); start the app or fix --base`); } }
    if (!base) { server = await startShowcase(); base = server.base; }
    const results = [];
    const probe = spawnSync('node', ['-e', "require('playwright').chromium.launch({channel:'chrome'}).then(b=>b.close()).catch(e=>{console.error(e.message.split('\\n')[0]);process.exit(3)})"], {encoding: 'utf8', env: process.env});
    if (probe.status !== 0) { if (server) server.child.kill(); need(`Chrome cannot be launched by playwright: ${(probe.stderr || '').trim()}`); }
    for (const rule of RULES) {
        if (only.length && !only.some((o) => rule.script.includes(o))) continue;
        if (!rule.needs) { results.push({rule, status: 'skipped', lines: ['not configured for this app']}); continue; }
        const done = spawnSync('node', [path.join(here, rule.script)], {env: {...process.env, BASE: base, ...rule.env(config)}, encoding: 'utf8', timeout: 900000});
        const lines = (done.stdout + done.stderr).split('\n').filter(Boolean);
        const status = done.status === 0 ? 'pass' : done.status === 77 ? 'no browser' : 'FAIL';
        results.push({rule, status, lines});
    }
    if (server) server.child.kill();
    const pages = [...new Set([...config.pages, ...lists.map((l) => l.path)])].sort((a, b) => b.length - a.length);
    const perPage = {};
    for (const r of results.filter((x) => x.status === 'FAIL')) {
        for (const line of r.lines) {
            const hit = pages.find((p) => line.split(/[ :]/).includes(p) || line.includes(p + ' ') || line.includes(p + ':') || line.includes(p + '?'));
            const key = hit || '(whole run)';
            (perPage[key] = perPage[key] || []).push(`${r.rule.name}: ${line}`);
        }
    }
    console.log(`\nui-browser-check on ${base} (${path.basename(configPath)})\n`);
    console.log('By rule');
    for (const r of results) console.log(`  ${r.status.padEnd(10)} ${r.rule.name}${r.status === 'FAIL' ? ` (${r.lines.length} line${r.lines.length === 1 ? '' : 's'})` : ''}`);
    console.log('\nBy page');
    for (const p of config.pages) console.log(`  ${(perPage[p] ? 'FAIL' : 'pass').padEnd(10)} ${p}${perPage[p] ? ` (${perPage[p].length})` : ''}`);
    if (perPage['(whole run)']) console.log(`  FAIL       (whole run) (${perPage['(whole run)'].length})`);
    const failed = results.filter((x) => x.status === 'FAIL');
    if (failed.length) {
        console.log('\nFailures');
        for (const [p, items] of Object.entries(perPage)) { console.log(`  ${p}`); items.slice(0, 12).forEach((i) => console.log(`    ${i}`)); if (items.length > 12) console.log(`    ... ${items.length - 12} more`); }
        process.exit(1);
    }
    if (results.every((x) => x.status === 'no browser')) { console.log('\nno browser available: nothing was checked'); process.exit(77); }
    console.log('\nall checks passed' + (results.some((x) => x.status === 'skipped') ? ' (some skipped: not configured)' : ''));
})();
