const test = require('node:test');
const assert = require('node:assert/strict');
const qv = require('../../src/dotmac_ui/static/dotmac-ui/js/quick-view.js');

// Minimal DOM: just what the controller touches.
function node(matches = [], extra = {}) {
    const attrs = {...(extra.attrs || {})};
    return Object.assign({
        children: [], textContent: '', innerHTML: '', hidden: false, focused: 0, className: '',
        setAttribute(k, v) { attrs[k] = String(v); },
        getAttribute(k) { return k in attrs ? attrs[k] : null; },
        hasAttribute(k) { return k in attrs; },
        appendChild(c) { this.children.push(c); return c; },
        focus() { this.focused += 1; env.focus = this; },
        closest(sel) { return matches.some(m => sel.includes(m)) ? this : null; },
        attrs,
    }, extra.props || {});
}

let env;
function setup({url = '/admin/billing/invoices?status=unpaid&page=2#top', fetchImpl} = {}) {
    env = {focus: null, region: null};
    const entries = [{url, state: null}];
    let index = 0;
    const popListeners = [];
    const win = {
        history: {
            get state() { return entries[index].state; },
            pushState(state, _t, u) { entries.splice(index + 1); entries.push({url: u, state}); index += 1; },
            replaceState(state, _t, u) { entries[index] = {url: u, state}; },
            go(n) { index = Math.max(0, Math.min(entries.length - 1, index + n)); fire(); },
            back() { this.go(-1); },
        },
        get location() {
            const u = new URL(entries[index].url, 'http://localhost');
            return {pathname: u.pathname, search: u.search, hash: u.hash};
        },
        addEventListener(type, fn, capture) { if (type === 'popstate') popListeners.push({fn, capture}); },
    };
    const stops = [];
    function fire() {
        const event = {state: entries[index].state, stopped: false,
            stopImmediatePropagation() { this.stopped = true; stops.push(true); }};
        for (const {fn} of popListeners) { if (!event.stopped) fn(event); }
        return event;
    }
    const title = node([], {});
    const openLink = node(['a[href]'], {attrs: {'data-qv-open': ''}});
    const backButton = node(['[data-qv-back]']);
    const closeButton = node(['[data-qv-close]']);
    const body = node();
    Object.defineProperty(body, 'textContent', {
        set() { this.children = []; }, get() { return ''; },
    });
    body.querySelector = function (sel) {
        const m = /data-qv-title-text="([^"]*)"(?: data-qv-href="([^"]*)")?/.exec(this.innerHTML || '');
        if (!m || sel !== '[data-qv-record]') return null;
        return node([], {attrs: {'data-qv-title-text': m[1], ...(m[2] ? {'data-qv-href': m[2]} : {})}});
    };
    const dialogListeners = {};
    const dialog = {
        open: false, showModal() { this.open = true; }, close() { this.open = false; },
        querySelector(sel) {
            return {'[data-qv-body]': body, '[data-qv-title]': title, '[data-qv-open]': openLink,
                '[data-qv-back]': backButton, '[data-qv-close]': closeButton}[sel] || null;
        },
        getAttribute(k) { return k === 'data-peek-url' ? '/admin/peek/{kind}/{id}' : null; },
        contains(n) { return n && n.inDialog === true; },
        addEventListener(t, fn) { dialogListeners[t] = fn; },
    };
    const heading = node([], {});
    const docListeners = {};
    const live = new Set();
    const doc = {
        createElement() { return node(); },
        contains(n) { return live.has(n); },
        get activeElement() { return env.focus; },
        querySelectorAll(sel) { return sel === 'a[data-peek]' ? [...live].filter((n) => n.hasAttribute('data-peek')) : []; },
        querySelector(sel) { return sel.includes('h1') ? heading : (sel === '[data-list-refresh]' ? env.region || null : null); },
        addEventListener(t, fn) { docListeners[t] = fn; },
    };
    const calls = [];
    const fetchFn = fetchImpl || (async (u, o) => { calls.push([u, o]);
        return {status: 200, ok: true, text: async () => '<div data-qv-record data-qv-title-text="INV-1" data-qv-href="/admin/billing/invoices/x"></div>'}; });
    const controller = qv.createController({win, doc, dialog, fetchFn});
    const link = (peek) => { const l = node(['a[data-peek]', 'a[href]'], {attrs: {'data-peek': peek, href: '/x'}, props: {tagName: 'A'}}); live.add(l); return l; };
    const click = (target, mods = {}) => {
        const event = {target, button: 0, defaultPrevented: false, prevented: false,
            preventDefault() { this.prevented = true; this.defaultPrevented = true; }, ...mods};
        (target.inDialog ? dialogListeners.click : docListeners.click)(event);
        if (target.inDialog && !event.prevented) docListeners.click(event);
        return event;
    };
    return {controller, win, entries, get index() { return index; }, dialog, dialogListeners, docListeners,
        title, openLink, backButton, body, heading, link, click, calls, stops, live, fire, doc};
}
const tick = () => new Promise(r => setImmediate(r));
const LIST = '/admin/billing/invoices?status=unpaid&page=2#top';

test('peek references are parsed strictly', () => {
    assert.deepEqual(qv.parsePeek('invoice:abc-123').kind, 'invoice');
    for (const bad of ['', 'invoice', 'invoice:', ':id', 'Invoice:1', 'invoice:a/b', 'invoice:a b', null]) {
        assert.equal(qv.parsePeek(bad), null, String(bad));
    }
});

test('peek is added and removed without touching the query or hash', () => {
    const open = qv.withPeek(LIST, 'invoice:1');
    assert.equal(new URL(open, 'http://x').searchParams.get('peek'), 'invoice:1');
    assert.equal(new URL(open, 'http://x').searchParams.get('status'), 'unpaid');
    assert.ok(open.endsWith('#top'));
    assert.equal(qv.withoutPeek(open), LIST);
    assert.ok(qv.onlyPeekDiffers(LIST, open));
    assert.ok(!qv.onlyPeekDiffers(LIST, LIST));
    assert.ok(!qv.onlyPeekDiffers(LIST, '/admin/billing/payments'));
    assert.ok(!qv.onlyPeekDiffers(LIST, open.replace('page=2', 'page=3')));
});

test('a plain click opens the panel, asks the server and focuses the heading', async () => {
    const t = setup();
    const a = t.link('invoice:i1');
    const event = t.click(a);
    assert.ok(event.prevented);
    assert.ok(t.dialog.open);
    assert.equal(new URL(t.entries[t.index].url, 'http://x').searchParams.get('peek'), 'invoice:i1');
    await tick();
    assert.equal(t.calls[0][0], '/admin/peek/invoice/i1');
    assert.equal(t.calls[0][1].headers['HX-Request'], 'true');
    assert.equal(t.calls[0][1].cache, 'no-store');
    assert.equal(t.title.textContent, 'INV-1');
    assert.equal(t.openLink.getAttribute('href'), '/admin/billing/invoices/x');
    assert.equal(env.focus, t.title);
});

test('Ctrl, Cmd, Shift, Alt and middle clicks stay ordinary links', () => {
    for (const mods of [{ctrlKey: true}, {metaKey: true}, {shiftKey: true}, {altKey: true}, {button: 1}]) {
        const t = setup();
        const event = t.click(t.link('invoice:i1'), mods);
        assert.ok(!event.prevented, JSON.stringify(mods));
        assert.ok(!t.dialog.open);
        assert.equal(t.entries.length, 1);
    }
});

test('a malformed peek value is left as an ordinary link', () => {
    const t = setup();
    assert.ok(!t.click(t.link('../../etc')).prevented);
    assert.ok(!t.dialog.open);
});

test('Esc, Close and Back each return to the list entry and give focus back', async () => {
    for (const how of ['esc', 'close', 'back']) {
        const t = setup();
        const a = t.link('invoice:i1');
        t.click(a);
        await tick();
        if (how === 'esc') {
            const e = {prevented: false, preventDefault() { this.prevented = true; }};
            t.dialogListeners.cancel(e);
            assert.ok(e.prevented);
        } else if (how === 'close') {
            const close = t.dialog.querySelector('[data-qv-close]');
            close.inDialog = true;
            t.click(close);
        } else {
            t.win.history.back();
        }
        assert.ok(!t.dialog.open, how);
        assert.equal(t.entries[t.index].url, LIST, how);
        assert.equal(t.win.location.search, '?status=unpaid&page=2', how);
        assert.equal(t.win.location.hash, '#top', how);
        assert.equal(env.focus, a, how);
    }
});

test('browser Back is claimed so HTMX does not restore a page snapshot', async () => {
    const t = setup();
    t.click(t.link('invoice:i1'));
    await tick();
    t.win.history.back();
    assert.deepEqual(t.stops, [true]);
});

test('other navigation is not claimed', async () => {
    const t = setup();
    t.click(t.link('invoice:i1'));
    await tick();
    t.entries.unshift({url: '/admin/billing/payments', state: null});
    t.win.history.go(-1);
    // index clamped to the first entry, which differs by more than peek
    assert.ok(!t.dialog.open);
    assert.deepEqual(t.stops, []);
});

test('a relationship opens in the same panel; Back steps through, then closes', async () => {
    const t = setup();
    const a = t.link('invoice:i1');
    t.click(a);
    await tick();
    const inner = t.link('invoice:i2');
    inner.inDialog = true;
    t.click(inner);
    await tick();
    assert.equal(t.entries.length, 3);
    assert.equal(t.backButton.hidden, false);
    t.win.history.back();
    await tick();
    assert.ok(t.dialog.open);
    assert.equal(t.calls.at(-1)[0], '/admin/peek/invoice/i1');
    t.win.history.back();
    assert.ok(!t.dialog.open);
    assert.equal(env.focus, a);
});

test('Close from two records deep unwinds to the list in one step', async () => {
    const t = setup();
    t.click(t.link('invoice:i1'));
    await tick();
    const inner = t.link('invoice:i2');
    inner.inDialog = true;
    t.click(inner);
    await tick();
    t.controller.requestClose();
    assert.ok(!t.dialog.open);
    assert.equal(t.entries[t.index].url, LIST);
});

test('a pasted address with peek opens the panel; closing drops peek and adds no entry', async () => {
    const t = setup({url: qv.withPeek(LIST, 'invoice:i9')});
    t.controller.init();
    assert.ok(t.dialog.open);
    await tick();
    assert.equal(t.calls[0][0], '/admin/peek/invoice/i9');
    t.controller.requestClose();
    assert.ok(!t.dialog.open);
    assert.equal(t.entries.length, 1);
    assert.equal(t.entries[0].url, LIST);
    assert.equal(env.focus, t.heading);
});

test('focus goes to the list heading when the opening link has gone', async () => {
    const t = setup();
    const a = t.link('invoice:i1');
    t.click(a);
    await tick();
    t.live.delete(a);
    t.controller.requestClose();
    assert.equal(env.focus, t.heading);
    assert.equal(t.heading.getAttribute('tabindex'), '-1');
});

test('focus finds the same record again when the list was refreshed in place', async () => {
    const t = setup();
    const a = t.link('invoice:i1');
    t.click(a);
    await tick();
    t.live.delete(a);                       // the refresh replaced the link ...
    const again = t.link('invoice:i1');     // ... with a new one for the same record
    t.controller.requestClose();
    assert.equal(env.focus, again);
});

test('focus goes to the list when the record is gone, and Esc does the same', async () => {
    const t = setup();
    env.region = node([], {props: {tagName: 'DIV'}});
    const a = t.link('invoice:i1');
    t.click(a);
    await tick();
    t.live.delete(a);
    t.dialogListeners.cancel({preventDefault() {}});
    assert.equal(env.focus, env.region);
    assert.equal(env.region.getAttribute('tabindex'), '-1');
});

test('404 reads Not available; a failure reads Could not load and Retry works', async () => {
    let status = 404;
    const t = setup({fetchImpl: async () => ({status, ok: status < 400, text: async () => ''})});
    t.click(t.link('invoice:i1'));
    await tick();
    assert.equal(t.body.children[0].textContent, 'Not available');
    assert.ok(t.dialog.open);
    status = 500;
    t.controller.load({kind: 'invoice', id: 'i1', ref: 'invoice:i1'});
    await tick();
    assert.equal(t.body.children[0].textContent, 'Could not load');
    assert.equal(t.body.children[1].textContent, 'Retry');
    status = 200;
    const retry = node(['[data-qv-retry]']);
    retry.inDialog = true;
    t.click(retry);
    await tick();
});

test('network error reads Could not load', async () => {
    const t = setup({fetchImpl: async () => { throw new Error('offline'); }});
    t.click(t.link('invoice:i1'));
    await tick();
    assert.equal(t.body.children[0].textContent, 'Could not load');
});

test('signed out is said as for a form, and Retry stays', async () => {
    const answer = {status: 401, ok: false, text: async () => '',
        headers: {get: (name) => (name === 'X-Error-Code' ? 'signed_out' : null)}};
    const t = setup({fetchImpl: async () => answer});
    t.click(t.link('invoice:i1'));
    await tick();
    assert.equal(t.body.children[0].textContent, 'You are signed out. Nothing was sent.');
    assert.equal(t.body.children[1].textContent, 'Retry');
    // The page's own words, where it has them.
    t.doc.querySelector = (sel) => (sel === '[data-message-host]' ? node([], {attrs: {'data-signed-out': 'S'}}) : null);
    t.controller.load({kind: 'invoice', id: 'i1', ref: 'invoice:i1'});
    await tick();
    assert.equal(t.body.children[0].textContent, 'S');
});

test('a redirect to the sign-in page is never shown as a record', async () => {
    const t = setup({fetchImpl: async () => ({status: 200, ok: true, redirected: true, text: async () => 'Sign in'})});
    t.click(t.link('invoice:i1'));
    await tick();
    assert.equal(t.body.children[0].textContent, 'Could not load');
});

test('a slow earlier response never overwrites a newer one', async () => {
    const waits = [];
    const t = setup({fetchImpl: (u) => new Promise(res => waits.push({u, res}))});
    t.click(t.link('invoice:i1'));
    const inner = t.link('invoice:i2');
    inner.inDialog = true;
    t.click(inner);
    const reply = (w, name) => w.res({status: 200, ok: true,
        text: async () => `<div data-qv-record data-qv-title-text="${name}"></div>`});
    reply(waits[1], 'second');
    await tick();
    reply(waits[0], 'first');
    await tick();
    assert.equal(t.title.textContent, 'second');
});

test('a plain link inside the panel leaves the panel', async () => {
    const t = setup();
    t.click(t.link('invoice:i1'));
    await tick();
    const count = node(['a[href]'], {attrs: {href: '/admin/billing/payments?customer_ref=1'}});
    count.inDialog = true;
    t.click(count);
    assert.ok(!t.dialog.open);
});

test('without the shared dialog the links stay ordinary', () => {
    const win = {document: {getElementById: () => null}};
    assert.equal(qv.mount(win), null);
    const bare = {showModal() {}, getAttribute: () => null};
    assert.equal(qv.mount({document: {getElementById: () => bare}}), null);
});

test('the script writes no application path of its own', () => {
    const source = require('node:fs').readFileSync(require.resolve('../../src/dotmac_ui/static/dotmac-ui/js/quick-view.js'), 'utf8');
    assert.ok(!source.includes('/admin'));
});

test('the content of the panel is handed to htmx and the other parts', async () => {
    const t = setup();
    const processed = [], said = [];
    t.win.htmx = {process: (n) => processed.push(n)};
    t.win.CustomEvent = class { constructor(type, init) { this.type = type; this.detail = init.detail; } };
    t.doc.dispatchEvent = (e) => said.push(e.type);
    t.click(t.link('invoice:i1'));
    await tick();
    assert.deepEqual(processed, [t.body]);
    assert.deepEqual(said, ['dotmac:panel-loaded']);
});

test('an item of a row menu closes the menu, and focus returns to the menu button', async () => {
    const t = setup();
    const item = t.link('advance:i1');
    const button = node(['summary']);
    t.live.add(button);
    const menu = {open: true, removeAttribute(k) { if (k === 'open') this.open = false; },
        querySelector: (sel) => (sel === 'summary' ? button : null)};
    const own = item.closest;
    item.closest = (sel) => (sel === '[data-row-menu]' ? menu : own.call(item, sel));
    t.click(item);
    await tick();
    assert.equal(menu.open, false);
    const close = node(['[data-qv-close]']); close.inDialog = true;
    t.click(close);
    await tick();
    assert.equal(env.focus, button);
});
