const test = require('node:test');
const assert = require('node:assert/strict');
const renewal = require('../../src/dotmac_ui/static/dotmac-ui/js/sign-in-renewal.js');

// Tabs of one browser: one clock, one storage and one lock, as the app sees them.
function browser() {
    const store = {};
    let tail = Promise.resolve();
    return {
        time: 1000000, asked: [], store,
        answer: () => ({status: 204, life: 900}),
        locks: {request: (name, fn) => { const run = tail.then(fn); tail = run.catch(() => {}); return run; }},
        localStorage: {getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = v; }},
    };
}

function tab(shared, {secondsLeft = 0, locks = true, clockAhead = 0} = {}) {
    const listeners = {};
    const messages = [];
    const doc = {
        cookie: 'other=1; csrf_token=form%2Dtoken',
        addEventListener(type, fn) { listeners[type] = fn; },
        querySelector: () => ({getAttribute: (k) => ({'data-signed-out': 'Signed out', 'data-failed': 'Failed'})[k]}),
        dispatchEvent(event) { messages.push(event.detail); },
    };
    const win = {
        document: doc, localStorage: shared.localStorage,
        navigator: locks ? {locks: shared.locks} : {},
        Date: {now: () => shared.time + clockAhead},
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
        addEventListener(type, fn, capture) { listeners[type] = {fn, capture}; },
        async fetch(url, init) {
            shared.asked.push({url, init});
            await null;
            const {status, life, error} = shared.answer();
            if (error) throw new TypeError('offline');
            const headers = {'Date': new Date(shared.time).toUTCString(),
                'X-Session-Expires-At': life ? String(Math.floor(shared.time / 1000) + life) : null};
            return {status, ok: status >= 200 && status < 300, headers: {get: (k) => headers[k] || null}};
        },
    };
    const made = renewal.createRenewal({win, doc, url: '/renew', cookieName: 'csrf_token', secondsLeft});
    return {...made, listeners, messages, win};
}

function form(self, {method = 'post'} = {}) {
    const f = {sent: [], getAttribute: (k) => (k === 'method' ? method : null)};
    f.requestSubmit = (by) => { const e = event(f, by); self.onSubmit(e); if (!e.defaultPrevented) f.sent.push(by); };
    return f;
}
function event(target, submitter = null) {
    return {target, submitter, defaultPrevented: false, stopped: false,
        preventDefault() { this.defaultPrevented = true; }, stopImmediatePropagation() { this.stopped = true; }};
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));

test('a form is sent at once while the sign-in is good', () => {
    const shared = browser();
    const page = tab(shared, {secondsLeft: 900});
    const f = form(page);
    f.requestSubmit();
    assert.deepEqual([f.sent.length, shared.asked.length], [1, 0]);
});

test('a late form is renewed first, then sent once with the pressed button', async () => {
    const shared = browser();
    const page = tab(shared);
    const f = form(page);
    const button = {getAttribute: () => null};
    const first = event(f, button);
    page.onSubmit(first);
    assert.equal(first.stopped, true, 'no other listener sees the form before it is sent');
    page.onSubmit(event(f, button)); // pressed again while waiting
    assert.equal(f.sent.length, 0);
    await settle();
    assert.deepEqual(f.sent, [button]);
    assert.equal(shared.asked.length, 1);
    const {url, init} = shared.asked[0];
    assert.deepEqual([url, init.method, init.headers['X-CSRF-Token'], init.keepalive], ['/renew', 'POST', 'form-token', true]);
    assert.equal(page.listeners.submit.capture, true);
    f.requestSubmit();
    assert.deepEqual([f.sent.length, shared.asked.length], [2, 1]);
});

test('an ended sign-in sends nothing and says so', async () => {
    for (const [status, text] of [[401, 'Signed out'], [403, 'Signed out'], [500, 'Failed']]) {
        const shared = browser();
        shared.answer = () => ({status});
        const page = tab(shared);
        const f = form(page);
        page.onSubmit(event(f));
        await settle();
        assert.equal(f.sent.length, 0);
        assert.deepEqual(page.messages, [{tone: 'negative', text}]);
        assert.deepEqual(shared.store, {}, 'another tab is not told of a refusal');
    }
    const shared = browser();
    shared.answer = () => ({error: true});
    const page = tab(shared);
    assert.equal(await page.ready(), 'failed');
});

test('typing does not ask again after an ended sign-in, pressing Save does', async () => {
    const shared = browser();
    shared.answer = () => ({status: 401});
    const page = tab(shared);
    const typed = () => {
        const e = event({}); e.detail = {issued: 0, issueRequest() { this.issued += 1; }};
        page.onRequest(e);
        return e;
    };
    for (let i = 0; i < 3; i += 1) {
        assert.equal(typed().defaultPrevented, true);
        await settle();
    }
    assert.deepEqual([shared.asked.length, page.messages.length], [1, 1]);
    // Signed in again in another tab: the form goes through, and so does typing.
    shared.answer = () => ({status: 204, life: 900});
    const f = form(page);
    page.onSubmit(event(f));
    await settle();
    assert.deepEqual([f.sent.length, shared.asked.length], [1, 2]);
    assert.equal(typed().defaultPrevented, false);
});

test('tabs renew one after the other and the second uses the first result', async () => {
    const shared = browser();
    const one = tab(shared);
    const two = tab(shared);
    assert.deepEqual(await Promise.all([one.ready(), two.ready(), one.ready()]), ['renewed', 'renewed', 'renewed']);
    assert.equal(shared.asked.length, 1);
    shared.time += 10 * 60 * 1000;
    const later = tab(shared); // its own time ran out, the browser's sign-in did not
    await later.ready();
    assert.equal(shared.asked.length, 1);
    shared.time += 10 * 60 * 1000;
    await two.ready();
    assert.equal(shared.asked.length, 2);
});

test('a renewal by the app itself counts while it is fresh, and it can read ours', async () => {
    const shared = browser();
    shared.store[renewal.RESULT] = JSON.stringify({completedAt: shared.time - 500, status: 204, expiresAt: 0});
    assert.equal(await tab(shared).ready(), 'renewed');
    assert.equal(shared.asked.length, 0);
    shared.time += 5000;
    await tab(shared).ready();
    assert.equal(shared.asked.length, 1);
    const ours = JSON.parse(shared.store[renewal.RESULT]);
    assert.deepEqual([ours.status, ours.completedAt, ours.expiresAt > 0, ours.redirectTo, ours.terminal, ours.reload],
        [204, shared.time, true, null, false, false]);
});

test('a wrong clock in the browser changes nothing', async () => {
    const shared = browser();
    const page = tab(shared, {clockAhead: 3 * 3600 * 1000});
    await page.ready();
    assert.equal(page.due(), false);
    shared.time += 15 * 60 * 1000;
    assert.equal(page.due(), true);
});

test('without browser locks one page still renews once', async () => {
    const shared = browser();
    const page = tab(shared, {locks: false});
    await Promise.all([page.ready(), page.ready()]);
    assert.equal(shared.asked.length, 1);
});

test('a request of htmx waits for the renewal and keeps its own question', async () => {
    const shared = browser();
    const page = tab(shared);
    const issued = [];
    const ask = () => Object.assign(event({}), {detail: {issueRequest: (skip) => issued.push(skip)}});
    const first = ask();
    page.onRequest(first);
    assert.equal(first.defaultPrevented, true);
    await settle();
    assert.deepEqual(issued, [false]);
    const second = ask();
    page.onRequest(second);
    assert.equal(second.defaultPrevented, false);
    const handled = Object.assign(ask(), {defaultPrevented: true});
    shared.time += 3600 * 1000;
    page.onRequest(handled);
    await settle();
    assert.equal(shared.asked.length, 1);
});

test('a search form and a page without an address are left alone', () => {
    const shared = browser();
    const page = tab(shared);
    const f = form(page, {method: 'get'});
    f.requestSubmit();
    assert.equal(f.sent.length, 1);
    assert.equal(renewal.mount({}, {getAttribute: () => null}), null);
});
