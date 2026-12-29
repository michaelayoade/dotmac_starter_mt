const test = require('node:test');
const assert = require('node:assert/strict');
const lr = require('../../src/dotmac_ui/static/dotmac-ui/js/list-refresh.js');

const LOC = {href: 'http://x.test/customers?status=active', pathname: '/customers', search: '?status=active', assign(u) { this.assigned = u; }};

function el(attrs = {}, extra = {}) {
    const a = {...attrs};
    return Object.assign({
        attrs: a, focused: 0, hiddenAttr: 'hidden' in a,
        getAttribute(k) { return k in a ? a[k] : null; },
        setAttribute(k, v) { a[k] = String(v); if (k === 'hidden') this.hiddenAttr = true; },
        removeAttribute(k) { delete a[k]; if (k === 'hidden') this.hiddenAttr = false; },
        hasAttribute(k) { return k in a; },
        focus() { this.focused += 1; },
        closest() { return null; },
    }, extra);
}
function part(name, text) {
    const p = el({'data-list-part': name});
    p.text = text;
    p.replaceWith = (n) => { p.replacedBy = n; };
    return p;
}
function region(parts, extra = {}) {
    const busy = el({hidden: ''}), failed = el({hidden: ''}), announce = el({});
    const r = el({id: 'customers', 'data-delay-ms': '200'}, {
        busy, failed, announce, parts,
        querySelector(sel) {
            if (sel === '[data-list-busy]') return busy;
            if (sel === '[data-list-failed]') return failed;
            if (sel === '[data-list-announce]') return announce;
            if (sel === '[data-list-part]') return parts[0] || null;
            if (sel === '[data-list-empty-text]') return this.emptyText || null;
            return this.found && this.found[sel] || null;
        },
        querySelectorAll(sel) { return sel === '[data-list-part]' ? parts : []; },
        contains() { return true; },
    }, extra);
    return r;
}
function clock() {
    let n = 0; const t = {};
    return {
        set(fn, ms) { n += 1; t[n] = {fn, ms}; return n; }, clear(id) { delete t[id]; },
        pending() { return Object.keys(t).length; },
        fireAll() { Object.keys(t).forEach((k) => { const x = t[k]; delete t[k]; x.fn(); }); },
        delays() { return Object.values(t).map((x) => x.ms); },
    };
}
function world(opts = {}) {
    const old = [part('table', 'old'), part('pages', 'old')];
    const r = region(old);
    const fresh = [part('table', 'new'), part('pages', 'new')];
    const freshRegion = region(fresh);
    const events = [];
    const history = {pushed: [], replaced: []};
    const doc = {
        activeElement: null, title: 'old',
        addEventListener(t, fn) { (opts.heard || {})[t] = fn; }, dispatchEvent(e) { events.push(e); },
    };
    const win = {
        location: LOC, document: doc, addEventListener() {},
        history: {pushState(s, t, u) { history.pushed.push(u); }, replaceState(s, t, u) { history.replaced.push(u); }},
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
        FormData: class { constructor(f) { this.f = f; } entries() { return this.f.entries; } },
    };
    const clk = clock();
    const calls = [];
    const fetchFn = opts.fetchFn || (async (url) => { calls.push(url); return {ok: true, redirected: false, url: 'http://x.test' + url, text: async () => 'html'}; });
    const c = lr.createController({
        win, doc, region: r, fetchFn, timers: clk,
        parse: () => ({querySelector: () => (opts.noRegion ? null : freshRegion), title: 'new title'}),
    });
    return {c, r, old, fresh, freshRegion, events, history, clk, doc, win, calls};
}

test('a link to the same list refreshes in place; others are left to the browser', () => {
    const a = (href, more = {}) => el({href, ...more});
    assert.equal(lr.linkTarget(a('/customers?page=2'), LOC), '/customers?page=2');
    assert.equal(lr.linkTarget(a('/customers/9'), LOC), null);
    assert.equal(lr.linkTarget(a('http://other.test/customers'), LOC), null);
    assert.equal(lr.linkTarget(a('#top'), LOC), null);
    assert.equal(lr.linkTarget(a('/customers', {target: '_blank'}), LOC), null);
    assert.equal(lr.linkTarget(a('/customers', {download: ''}), LOC), null);
    assert.equal(lr.linkTarget(a('/customers', {'data-no-refresh': ''}), LOC), null);
});

test('a GET form becomes its address, empty values dropped; a POST form is left alone', () => {
    const get = el({method: 'get', action: '/customers'});
    assert.equal(lr.formTarget(get, LOC, [['q', 'ann'], ['status', ''], ['seg', 'b']]), '/customers?q=ann&seg=b');
    assert.equal(lr.formTarget(el({method: 'post', action: '/customers'}), LOC, []), null);
    assert.equal(lr.formTarget(el({action: '/other'}), LOC, []), null);
});

test('modified clicks are not taken over', () => {
    assert.equal(lr.isPlainClick({button: 0}), true);
    assert.equal(lr.isPlainClick({button: 0, ctrlKey: true}), false);
    assert.equal(lr.isPlainClick({button: 1}), false);
    assert.equal(lr.isPlainClick({button: 0, defaultPrevented: true}), false);
});

test('a good refresh replaces every part, pushes the address, announces and signals', async () => {
    const w = world();
    w.r.emptyText = {textContent: 'No match'};
    await w.c.go('/customers?page=2', 'push');
    assert.equal(w.old[0].replacedBy, w.fresh[0]);
    assert.equal(w.old[1].replacedBy, w.fresh[1]);
    assert.deepEqual(w.history.pushed, ['/customers?page=2']);
    assert.equal(w.doc.title, 'new title');
    assert.equal(w.r.announce.textContent, 'No match');
    assert.equal(w.events[0].type, 'dotmac:list-refreshed');
    assert.equal(w.r.getAttribute('aria-busy'), 'false');
    assert.equal(w.r.failed.hiddenAttr, true);
});

test('typing replaces the history entry; Back changes nothing in history', async () => {
    const w = world();
    await w.c.go('/customers?q=a', 'replace');
    await w.c.go('/customers', 'none');
    assert.deepEqual(w.history.replaced, ['/customers?q=a']);
    assert.deepEqual(w.history.pushed, []);
});

test('the spinner appears only after the delay, and not at all if the answer is quick', async () => {
    const w = world();
    const p = w.c.go('/customers?page=2', 'push');
    assert.deepEqual(w.clk.delays(), [200]);
    assert.equal(w.r.busy.hiddenAttr, true);
    await p;
    assert.equal(w.clk.pending(), 0);
    assert.equal(w.r.busy.hiddenAttr, true, 'never shown');
    let release;
    const slow = world({fetchFn: () => new Promise((res) => { release = () => res({ok: true, redirected: false, url: 'http://x.test/customers', text: async () => '' }); })});
    const q = slow.c.go('/customers?page=3', 'push');
    slow.clk.fireAll();
    assert.equal(slow.r.busy.hiddenAttr, false, 'shown after the delay');
    assert.equal(slow.r.getAttribute('aria-busy'), 'true');
    release(); await q;
    assert.equal(slow.r.busy.hiddenAttr, true);
});

test('a failed fetch keeps the last result, leaves the address, and offers retry', async () => {
    const w = world({fetchFn: async () => { throw new Error('offline'); }});
    await w.c.go('/customers?page=2', 'push');
    assert.equal(w.old[0].replacedBy, undefined);
    assert.deepEqual(w.history.pushed, []);
    assert.equal(w.r.failed.hiddenAttr, false);
    assert.equal(w.r.getAttribute('aria-busy'), 'false');
    const bad = world({fetchFn: async () => ({ok: false, redirected: false, url: '', text: async () => ''})});
    await bad.c.go('/customers?page=2', 'push');
    assert.equal(bad.r.failed.hiddenAttr, false);
});

test('a response missing the region or a part is a failure, nothing is half-swapped', async () => {
    const w = world({noRegion: true});
    await w.c.go('/customers?page=2', 'push');
    assert.equal(w.r.failed.hiddenAttr, false);
    assert.equal(w.old[0].replacedBy, undefined);
    const w2 = world();
    w2.freshRegion.parts.pop();
    await w2.c.go('/customers?page=2', 'push');
    assert.equal(w2.old[0].replacedBy, undefined);
    assert.equal(w2.r.failed.hiddenAttr, false);
});

test('a redirect to another page is followed in full, never swapped in', async () => {
    const w = world({fetchFn: async () => ({ok: true, redirected: true, url: 'http://x.test/login', text: async () => '' })});
    await w.c.go('/customers?page=2', 'push');
    assert.equal(LOC.assigned, '/customers?page=2');
    assert.equal(w.old[0].replacedBy, undefined);
    delete LOC.assigned;
});

test('a newer request wins: the older answer is ignored', async () => {
    const answers = [];
    const w = world({fetchFn: (url) => new Promise((res) => answers.push(() => res({ok: true, redirected: false, url: 'http://x.test' + url, text: async () => ''})))});
    const a = w.c.go('/customers?page=2', 'push');
    const b = w.c.go('/customers?page=3', 'push');
    answers[1](); await b;
    answers[0](); await a;
    assert.deepEqual(w.history.pushed, ['/customers?page=3']);
});

test('focus inside a replaced part returns to the same control, else to the part', async () => {
    const w = world();
    const next = el({'data-focus-key': 'sort-name'});
    w.r.found = {'[data-focus-key="sort-name"]': next};
    w.doc.activeElement = el({'data-focus-key': 'sort-name'}, {closest: () => w.old[0]});
    await w.c.go('/customers?sort=name', 'push');
    assert.equal(next.focused, 1);
    const w2 = world();
    w2.doc.activeElement = el({}, {closest: () => w2.old[0]});
    await w2.c.go('/customers?page=2', 'push');
    assert.equal(w2.old[0].focused, 1);
    const w3 = world();
    w3.doc.activeElement = el({}, {closest: () => null});
    await w3.c.go('/customers?page=2', 'push');
    assert.equal(w3.old[0].focused, 0, 'the filter form keeps its own focus');
});

test('a delay that is missing or unusable falls back to the default', () => {
    assert.equal(lr.delayOf(el({'data-delay-ms': '0'})), 0);
    assert.equal(lr.delayOf(el({'data-delay-ms': '-5'})), 300);
    assert.equal(lr.delayOf(el({})), 300);
});

test('swapParts needs the same names on both sides', () => {
    const r = region([part('a', 1)]);
    assert.equal(lr.swapParts(r, region([part('b', 1)])), false);
    assert.equal(lr.swapParts(region([]), region([])), false);
});

test('a record changed in the side panel refreshes the list where it stands', async () => {
    const heard = {};
    const w = world({heard});
    heard['dotmac:list-changed']();
    await new Promise((r) => setImmediate(r));
    assert.deepEqual(w.calls, ['/customers?status=active']);
    assert.equal(w.old[0].replacedBy, w.fresh[0]);
    assert.deepEqual([w.history.pushed, w.history.replaced], [[], []]);
});

function field(name, type, value, extra = {}) {
    const f = {name, type, value, checked: false, ...extra};
    f.remove = () => { f.owner.splice(f.owner.indexOf(f), 1); };
    return f;
}
function formRegion(fields) {
    const form = {querySelectorAll: () => fields, prepend: (f) => { f.owner = fields; fields.unshift(f); }};
    fields.forEach((f) => { f.owner = fields; });
    return {querySelector: (sel) => (sel === 'form[data-list-form]' ? form : null), fields};
}

test('the form takes the new page\'s hidden state and field values', () => {
    const q = field('q', 'search', 'ada');
    const box = field('mine', 'checkbox', '1', {checked: true});
    const have = formRegion([field('sort', 'hidden', 'name'), q, box]);
    const want = formRegion([field('sort', 'hidden', 'created'), field('q', 'search', ''), field('mine', 'checkbox', '1')]);
    lr.copyForm(have, want, new Map([[q, 'ada'], [box, true]]));
    assert.deepEqual(have.fields.map((f) => [f.name, f.value]), [['sort', 'created'], ['q', ''], ['mine', '1']]);
    assert.equal(box.checked, false);
});

test('what was typed after the request was sent is kept', () => {
    const q = field('q', 'search', 'adam');
    const have = formRegion([q]);
    lr.copyForm(have, formRegion([field('q', 'search', 'ada')]), new Map([[q, 'ada']]));
    assert.equal(q.value, 'adam');
});

test('a refresh copies the form of the answer', async () => {
    const w = world();
    const q = field('q', 'search', 'old text');
    const mine = formRegion([q]);
    const theirs = formRegion([field('q', 'search', '')]);
    for (const [target, from] of [[w.r, mine], [w.freshRegion, theirs]]) {
        const found = target.querySelector.bind(target);
        target.querySelector = (sel) => (sel === 'form[data-list-form]' ? from.querySelector(sel) : found(sel));
    }
    await w.c.go('/customers', 'none');
    assert.equal(q.value, '');
});

test('while typing, a refresh leaves the field as typed and takes the hidden state', async () => {
    const w = world();
    const q = field('q', 'search', 'credit ');
    const mine = formRegion([field('sort', 'hidden', 'name'), q]);
    const theirs = formRegion([field('sort', 'hidden', 'created'), field('q', 'search', 'credit')]);
    for (const [target, from] of [[w.r, mine], [w.freshRegion, theirs]]) {
        const found = target.querySelector.bind(target);
        target.querySelector = (sel) => (sel === 'form[data-list-form]' ? from.querySelector(sel) : found(sel));
    }
    await w.c.go('/customers?q=credit', 'replace');
    assert.equal(q.value, 'credit ');
    assert.deepEqual(mine.fields.map((f) => f.value), ['created', 'credit ']);
});
