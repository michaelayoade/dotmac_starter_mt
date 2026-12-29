const test = require('node:test');
const assert = require('node:assert/strict');
const messages = require('../../src/dotmac_ui/static/dotmac-ui/js/messages.js');

function node(attrs = {}, kids = {}) {
    const a = {...attrs};
    const listeners = {};
    const self = {
        attrs: a, listeners, removed: false, focused: 0, children: [],
        getAttribute(k) { return k in a ? a[k] : null; },
        setAttribute(k, v) { a[k] = String(v); },
        addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
        fire(t, ev = {}) { (listeners[t] || []).forEach((fn) => fn(ev)); },
        querySelector(sel) { return kids[sel] || null; },
        remove() { self.removed = true; },
        focus() { self.focused += 1; },
    };
    return self;
}
function clock() {
    let n = 0; const t = {};
    return {
        set(fn, ms) { n += 1; t[n] = {fn, ms}; return n; },
        clear(id) { delete t[id]; },
        pending() { return Object.keys(t).length; },
        last() { const k = Object.keys(t).pop(); return t[k]; },
        run() { Object.keys(t).forEach((k) => { const x = t[k]; delete t[k]; x.fn(); }); },
    };
}

test('errors never leave by themselves; others leave after the declared time', () => {
    const host = node({'data-leave-ms': '4000'});
    assert.equal(messages.leaveDelay('negative', host), null);
    assert.equal(messages.leaveDelay('positive', host), 4000);
    assert.equal(messages.leaveDelay('warning', host), 4000);
    assert.equal(messages.leaveDelay('info', node({'data-leave-ms': 'x'})), null);
    assert.equal(messages.leaveDelay('info', node({})), null);
});

test('a leaving message is removed when its time is up; an error is not armed', () => {
    const host = node({'data-leave-ms': '100'});
    const clk = clock();
    const ok = node({'data-tone': 'positive'});
    const err = node({'data-tone': 'negative'});
    messages.arm(ok, host, clk);
    messages.arm(err, host, clk);
    assert.equal(clk.pending(), 1);
    assert.equal(clk.last().ms, 100);
    clk.run();
    assert.equal(ok.removed, true);
    assert.equal(err.removed, false);
});

test('hover or focus pauses the timer and leaving restarts it', () => {
    const host = node({'data-leave-ms': '100'});
    const clk = clock();
    const ok = node({'data-tone': 'info'});
    messages.arm(ok, host, clk);
    assert.equal(clk.pending(), 1);
    ok.fire('mouseenter');
    assert.equal(clk.pending(), 0);
    ok.fire('mouseleave');
    assert.equal(clk.pending(), 1);
    ok.fire('focusin');
    assert.equal(clk.pending(), 0);
});

test('the dismiss button and Escape remove a message, errors included', () => {
    const host = node({'data-leave-ms': '100'});
    const button = node();
    const err = node({'data-tone': 'negative'}, {'[data-message-dismiss]': button});
    messages.wire(err, host, clock());
    button.fire('click');
    assert.equal(err.removed, true);
    const err2 = node({'data-tone': 'negative'});
    messages.wire(err2, host, clock());
    err2.fire('keydown', {key: 'Escape'});
    assert.equal(err2.removed, true);
});

test('focus moves to a neighbour or the host, never to the page top', () => {
    const host = node();
    const doc = {};
    const msg = node();
    msg.ownerDocument = doc; doc.activeElement = msg;
    msg.contains = (x) => x === msg;
    msg.nextElementSibling = null; msg.previousElementSibling = null;
    messages.dismiss(msg, host);
    assert.equal(msg.removed, true);
    assert.equal(host.focused, 1);
});

test('push adds a message with the right role, once, and drops the oldest leaving one past five', () => {
    const made = [];
    const doc = {createElement(tag) {
        const el = node();
        el.tag = tag; el.className = ''; el.textContent = ''; el.kids = [];
        el.appendChild = (k) => { el.kids.push(k); };
        el.querySelector = (sel) => (sel === '.dmui-message__text' ? el.kids.find((k) => k.className === 'dmui-message__text') || null
            : sel === '[data-message-dismiss]' ? el.kids.find((k) => k.className === 'dmui-message__dismiss') || null : null);
        made.push(el); return el;
    }};
    const items = [];
    const host = node({'data-leave-ms': '100', 'data-dismiss-label': 'D'});
    host.appendChild = (el) => { items.push(el); };
    host.querySelectorAll = () => items.filter((i) => !i.removed);
    const clk = clock();
    const a = messages.push(host, {tone: 'negative', text: ' bad '}, doc, clk);
    assert.equal(a.attrs.role, 'alert');
    assert.equal(a.kids[0].textContent, 'bad');
    assert.equal(messages.push(host, {tone: 'negative', text: 'bad'}, doc, clk), null);
    assert.equal(messages.push(host, {tone: 'info', text: ''}, doc, clk), null);
    const b = messages.push(host, {tone: 'nonsense', text: 'x'}, doc, clk);
    assert.equal(b.attrs['data-tone'], 'info');
    assert.equal(b.attrs.role, 'status');
    for (let i = 0; i < 6; i += 1) messages.push(host, {tone: 'info', text: 'm' + i}, doc, clk);
    assert.equal(a.removed, false, 'an error is never dropped to make room');
    assert.ok(items.filter((i) => !i.removed).length <= 6);
    assert.equal(b.removed, true);
});

test('a refused request says why, from the host\'s own words', () => {
    const host = node({
        'data-expired': 'E', 'data-signed-out': 'S', 'data-forbidden': 'N', 'data-invalid': 'V', 'data-failed': 'F',
    });
    const answer = (status, code) => ({status, getResponseHeader: () => code || null});
    assert.equal(messages.refusal(host, answer(403, 'csrf_failed')), 'E');
    assert.equal(messages.refusal(host, answer(401, 'signed_out')), 'S');
    assert.equal(messages.refusal(host, answer(401, 'unauthorized')), 'N');
    assert.equal(messages.refusal(host, answer(403, 'forbidden')), 'N');
    assert.equal(messages.refusal(host, answer(422, 'validation_error')), 'V');
    assert.equal(messages.refusal(host, answer(500, 'internal_error')), 'F');
    assert.equal(messages.refusal(host, answer(0)), 'F');
    assert.equal(messages.refusal(host, undefined), 'F');
});

test('while a dialog is open its own host holds the messages', () => {
    const host = node(), copy = node();
    host.cloneNode = () => copy;
    const dialog = node();
    dialog.contains = () => false;
    dialog.prepend = (n) => { dialog.children.unshift(n); };
    const doc = {querySelector: () => null};
    assert.equal(messages.hostIn(doc, host), host);
    doc.querySelector = () => dialog;
    assert.equal(messages.hostIn(doc, host), copy);
    assert.deepEqual(dialog.children, [copy]);
});

test('a refusal is brought into view and focused before the outcome', () => {
    const wrong = node(), said = node();
    [wrong, said].forEach((n) => { n.scrollIntoView = () => { n.seen = true; }; });
    const target = {querySelector: (sel) => (sel.startsWith('[aria-invalid') ? target.wrong : said), wrong};
    const after = (verb) => messages.bringIntoView({target, detail: {requestConfig: {verb}}});
    after('get');
    assert.equal(wrong.focused, 0);
    after('post');
    assert.ok(wrong.seen && wrong.focused === 1 && said.focused === 0);
    target.wrong = null;
    after('post');
    assert.equal(said.focused, 1);
});
