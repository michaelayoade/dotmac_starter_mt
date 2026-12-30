const test = require('node:test');
const assert = require('node:assert/strict');
const ug = require('../../src/dotmac_ui/static/dotmac-ui/js/unsaved-guard.js');

function field(name, type, value, extra = {}) {
    const a = extra.attrs || {};
    return Object.assign({name, type, value, tagName: 'INPUT', checked: false,
        hasAttribute: (k) => k in a, disabled: false}, extra);
}
function form(fields) {
    const l = {};
    return {elements: fields, listeners: l,
        addEventListener(t, fn) { (l[t] = l[t] || []).push(fn); },
        fire(t, ev = {}) { (l[t] || []).forEach((fn) => fn(ev)); }};
}
function env() {
    const events = []; const wl = {};
    return {events, wl,
        doc: {dispatchEvent: (e) => events.push(e)},
        win: {addEventListener: (t, fn) => { wl[t] = fn; }, setTimeout: (fn) => fn(),
            CustomEvent: class { constructor(t, i) { this.type = t; this.detail = i.detail; } }}};
}

test('an untouched form does not ask; an edited one does', () => {
    const f = field('name', 'text', 'Ann'); const fm = form([f]); const e = env();
    const g = ug.guard(fm, e);
    const ev = {preventDefault() { this.stopped = true; }};
    g.onLeave(ev);
    assert.equal(ev.stopped, undefined);
    f.value = 'Bob';
    g.onLeave(ev);
    assert.equal(ev.stopped, true);
    assert.equal(ev.returnValue, '');
});

test('putting the value back means nothing to lose', () => {
    const f = field('name', 'text', 'Ann'); const g = ug.guard(form([f]), env());
    f.value = 'x'; assert.equal(g.isDirty(), true);
    f.value = 'Ann'; assert.equal(g.isDirty(), false);
});

test('password, hidden, ignored, disabled and unnamed fields never count', () => {
    const fields = [field('pw', 'password', ''), field('csrf', 'hidden', 't'),
        field('n', 'text', 'a', {attrs: {'data-unsaved-ignore': ''}}),
        field('d', 'text', 'a', {disabled: true}), field('', 'text', 'a')];
    const g = ug.guard(form(fields), env());
    fields[0].value = 'secret'; fields[1].value = 'rotated'; fields[2].value = 'b'; fields[3].value = 'b'; fields[4].value = 'b';
    assert.equal(g.isDirty(), false);
});

test('checkboxes, selects with many values and files count', () => {
    const c = field('c', 'checkbox', 'y'); const f = field('f', 'file', '', {files: []});
    const opts = [{value: 'a', selected: true}, {value: 'b', selected: false}];
    const s = field('s', 'select-multiple', '', {tagName: 'SELECT', multiple: true, options: opts});
    const g = ug.guard(form([c, f, s]), env());
    assert.equal(g.isDirty(), false);
    c.checked = true; assert.equal(g.isDirty(), true); c.checked = false;
    f.files = [{}]; assert.equal(g.isDirty(), true); f.files = [];
    opts[1].selected = true; assert.equal(g.isDirty(), true);
});

test("the form's own save never asks; a refused submit still does", () => {
    const f = field('n', 'text', 'a'); const fm = form([f]); const g = ug.guard(fm, env());
    f.value = 'b';
    fm.fire('submit', {defaultPrevented: true});
    assert.equal(g.isDirty(), true, 'invalid submit: still unsaved');
    fm.fire('submit', {defaultPrevented: false});
    assert.equal(g.isDirty(), false, 'sending');
});

test('saved in place takes the new values as the baseline', () => {
    const f = field('n', 'text', 'a'); const g = ug.guard(form([f]), env());
    f.value = 'b'; assert.equal(g.isDirty(), true);
    g.markSaved(); assert.equal(g.isDirty(), false);
    f.value = 'c'; assert.equal(g.isDirty(), true);
});

test('the document is told when the state changes, once per change', () => {
    const f = field('n', 'text', 'a'); const fm = form([f]); const e = env();
    ug.guard(fm, e);
    f.value = 'b'; fm.fire('input'); fm.fire('input');
    f.value = 'a'; fm.fire('change');
    assert.deepEqual(e.events.map((x) => x.detail.dirty), [true, false]);
    assert.equal(e.events[0].type, 'dotmac:unsaved');
});
