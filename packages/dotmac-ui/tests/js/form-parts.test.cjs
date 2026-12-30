const test = require('node:test');
const assert = require('node:assert/strict');
const fp = require('../../src/dotmac_ui/static/dotmac-ui/js/form-parts.js');

// A very small DOM: enough tree, attributes, selectors and events for the rows.
class N {
    constructor(tag, attrs = {}) {
        this.tag = tag.toUpperCase(); this.attrs = {...attrs}; this.kids = []; this.parent = null;
        this.listeners = {}; this.focused = 0; this.disabled = false; this.textContent = ''; this.value = '';
    }
    get children() { return this.kids; }
    appendChild(k) { if (k.parent) k.remove(); k.parent = this; this.kids.push(k); return k; }
    insertBefore(k, ref) { if (k.parent) k.remove(); k.parent = this; const i = ref ? this.kids.indexOf(ref) : this.kids.length; this.kids.splice(i < 0 ? this.kids.length : i, 0, k); return k; }
    get nextSibling() { const i = this.parent.kids.indexOf(this); return this.parent.kids[i + 1] || null; }
    remove() { if (this.parent) this.parent.kids.splice(this.parent.kids.indexOf(this), 1); this.parent = null; }
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    removeAttribute(k) { delete this.attrs[k]; }
    hasAttribute(k) { return k in this.attrs; }
    all() { return this.kids.flatMap((k) => [k, ...k.all()]); }
    match(sel) {
        return sel.split(',').map((s) => s.trim()).some((s) => {
            if (s === '*') return true;
            const m = /^\[([\w-]+)\]$/.exec(s);
            if (m) return this.hasAttribute(m[1]);
            return s.toUpperCase() === this.tag;
        });
    }
    querySelectorAll(sel) { return this.all().filter((n) => n.match(sel)); }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    closest(sel) { let n = this; while (n) { if (n.match(sel)) return n; n = n.parent; } return null; }
    contains(o) { let n = o; while (n) { if (n === this) return true; n = n.parent; } return false; }
    addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }
    fire(t, ev = {}) { (this.listeners[t] || []).forEach((fn) => fn(ev)); }
    dispatchEvent(e) { this.dispatched = (this.dispatched || []).concat(e.type); return true; }
    focus() { this.focused += 1; }
    cloneNode() {
        const c = new N(this.tag, this.attrs); c.disabled = this.disabled;
        this.kids.forEach((k) => c.appendChild(k.cloneNode()));
        return c;
    }
    get firstElementChild() { return this.kids[0] || null; }
    get content() { return this; }
}

function rowNode(name, i) {
    const row = new N('li', {'data-repeat-row': ''});
    row.appendChild(new N('input', {name: `${name}-${i}-code`, id: `f-${name}-${i}-code`, 'aria-describedby': `f-${name}-${i}-code-error`}));
    row.appendChild(new N('label', {for: `f-${name}-${i}-code`}));
    ['up', 'down', 'remove'].forEach((b) => row.appendChild(new N('button', {[`data-repeat-${b}`]: '', hidden: ''})));
    return row;
}
function box(n, attrs = {}) {
    const b = new N('div', {'data-repeat': '', 'data-repeat-name': 'lines', 'data-min': '1', 'data-max': '3',
        'data-word-added': 'A', 'data-word-removed': 'R', 'data-word-moved': 'M', ...attrs});
    const list = new N('ol', {'data-repeat-rows': ''}); b.appendChild(list);
    for (let i = 0; i < n; i += 1) list.appendChild(rowNode('lines', i));
    const tpl = new N('template', {'data-repeat-template': ''}); tpl.appendChild(rowNode('lines', '__index__')); b.appendChild(tpl);
    b.appendChild(new N('button', {'data-repeat-add': '', hidden: ''}));
    b.appendChild(new N('p', {'data-repeat-status': ''}));
    return b;
}
const doc = {defaultView: {Event: class { constructor(t) { this.type = t; } }}};
const names = (b) => fp.rowsOf(b).map((r) => r.querySelector('input').getAttribute('name'));

test('renumber rewrites names, ids, labels and described-by, and only the row prefix', () => {
    const row = rowNode('lines', '__index__');
    row.appendChild(new N('input', {name: 'other-7-x'}));
    fp.renumber(row, 'lines', 4);
    const i = row.querySelector('input');
    assert.equal(i.getAttribute('name'), 'lines-4-code');
    assert.equal(i.getAttribute('id'), 'f-lines-4-code');
    assert.equal(i.getAttribute('aria-describedby'), 'f-lines-4-code-error');
    assert.equal(row.querySelector('label').getAttribute('for'), 'f-lines-4-code');
    assert.equal(row.querySelectorAll('input')[1].getAttribute('name'), 'other-7-x');
});

test('mounting shows the controls and disables what cannot act', () => {
    const b = box(1); fp.wireRepeat(b, doc);
    const r = fp.rowsOf(b)[0];
    assert.equal(r.querySelector('[data-repeat-remove]').hasAttribute('hidden'), false);
    assert.equal(r.querySelector('[data-repeat-remove]').disabled, true, 'at the minimum');
    assert.equal(r.querySelector('[data-repeat-up]').disabled, true);
    assert.equal(b.querySelector('[data-repeat-add]').hasAttribute('hidden'), false);
});

test('add appends a numbered row, focuses its first field, announces, and stops at the maximum', () => {
    const b = box(2); fp.wireRepeat(b, doc);
    const row = fp.add(b, doc);
    assert.deepEqual(names(b), ['lines-0-code', 'lines-1-code', 'lines-2-code']);
    assert.equal(row.querySelector('input').focused, 1);
    assert.equal(b.querySelector('[data-repeat-status]').textContent, 'A');
    assert.equal(b.querySelector('[data-repeat-add]').disabled, true);
    assert.equal(fp.add(b, doc), null);
    assert.equal(names(b).length, 3);
    assert.ok(b.dispatched.includes('change'), 'the form is told');
});

test('remove renumbers, keeps focus on a neighbour, announces, and stops at the minimum', () => {
    const b = box(3); fp.wireRepeat(b, doc);
    const rows = fp.rowsOf(b);
    assert.equal(fp.remove(b, rows[1], doc), true);
    assert.deepEqual(names(b), ['lines-0-code', 'lines-1-code']);
    assert.equal(fp.rowsOf(b)[1].querySelector('[data-repeat-remove]').focused, 1);
    assert.equal(b.querySelector('[data-repeat-status]').textContent, 'R');
    fp.remove(b, fp.rowsOf(b)[1], doc);
    assert.equal(fp.remove(b, fp.rowsOf(b)[0], doc), false, 'the last allowed row stays');
    assert.equal(names(b).length, 1);
});

test('move up and down reorder, renumber and keep focus on the moved row', () => {
    const b = box(3); fp.wireRepeat(b, doc);
    const [a, , c] = fp.rowsOf(b);
    assert.equal(fp.move(b, c, -1, doc), true);
    assert.equal(fp.rowsOf(b)[1], c);
    assert.deepEqual(names(b), ['lines-0-code', 'lines-1-code', 'lines-2-code']);
    assert.equal(fp.move(b, fp.rowsOf(b)[0], -1, doc), false);
    assert.equal(fp.move(b, fp.rowsOf(b)[2], 1, doc), false);
    assert.equal(fp.move(b, a, 1, doc), true);
    assert.equal(fp.rowsOf(b)[1], a);
});

test('a click on a disabled or unrelated button does nothing', () => {
    const b = box(1); fp.wireRepeat(b, doc);
    const before = names(b).length;
    b.fire('click', {target: b.querySelector('[data-repeat-remove]')});
    assert.equal(names(b).length, before);
    b.fire('click', {target: b.querySelector('[data-repeat-add]')});
    assert.equal(names(b).length, before + 1);
});

function range(start, end) {
    const g = new N('fieldset', {'data-date-range': '', 'data-invalid-text': 'bad'});
    const mk = (v) => { const i = new N('input'); i.value = v; i.validity = ''; i.setCustomValidity = (m) => { i.validity = m; }; return i; };
    const s = mk(start), e = mk(end); g.appendChild(s); g.appendChild(e);
    return {g, s, e};
}
test('an end before the start is flagged with the declared text; a good range clears it', () => {
    const {g, s, e} = range('2026-12-10', '2026-12-01');
    assert.equal(fp.checkRange(g), false);
    assert.equal(e.validity, 'bad');
    assert.equal(e.getAttribute('aria-invalid'), 'true');
    e.value = '2026-12-20';
    assert.equal(fp.checkRange(g), true);
    assert.equal(e.validity, '');
    assert.equal(e.hasAttribute('aria-invalid'), false);
    assert.equal(e.min, '2026-12-10');
    assert.equal(s.max, '2026-12-20');
});

test('an open end is not an error', () => {
    const {g} = range('2026-12-10', '');
    assert.equal(fp.checkRange(g), true);
});

test('fields show only with the choice they belong to', () => {
    const fields = {year: {checked: false}, month: {checked: true}, starts: {value: 'next'}};
    const form = {elements: {namedItem: (n) => fields[n] || null}};
    const part = (when) => ({hidden: false, closest: () => form, getAttribute: () => when});
    const both = part('year month'), day = part('starts=date'), unknown = part('nothing');
    const root = {querySelectorAll: () => [both, day, unknown]};
    fp.showWhen(root);
    assert.deepEqual([both.hidden, day.hidden, unknown.hidden], [true, true, false]);
    fields.year.checked = true; fields.starts.value = 'date';
    fp.showWhen(root);
    assert.deepEqual([both.hidden, day.hidden], [false, false]);
});

test('every condition of a row is renumbered, and one of several values holds', () => {
    const row = rowNode('lines', '__index__');
    row.appendChild(new N('div', {'data-shown-when': 'lines-__index__-a=x lines-__index__-b=y|z'}));
    fp.renumber(row, 'lines', 2);
    const part = row.querySelectorAll('[data-shown-when]')[0];
    assert.equal(part.getAttribute('data-shown-when'), 'lines-2-a=x lines-2-b=y|z');
    const fields = {'lines-2-a': {value: 'x'}, 'lines-2-b': {value: 'z'}};
    const form = {elements: {namedItem: (n) => fields[n] || null}};
    part.closest = () => form;
    fp.showWhen({querySelectorAll: () => [part]});
    assert.equal(part.hidden, false);
    fields['lines-2-b'].value = 'q';
    fp.showWhen({querySelectorAll: () => [part]});
    assert.equal(part.hidden, true);
});
