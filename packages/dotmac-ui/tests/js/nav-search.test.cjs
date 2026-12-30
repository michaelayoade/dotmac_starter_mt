const test = require('node:test');
const assert = require('node:assert/strict');
const {rankNavigation, navigationStem, navigationRender, navigationMount} = require('../../src/dotmac_ui/static/dotmac-ui/js/nav-search.js');

const find = (entries, query) => rankNavigation(entries, query).map(entry => entry.label);

test('singular and plural forms match each other', () => {
    assert.equal(navigationStem('routes'), 'route');
    assert.equal(navigationStem('addresses'), 'address');
    assert.equal(navigationStem('taxes'), 'tax');
    assert.equal(navigationStem('status'), 'status');
    const entries = [{label: 'Vendor routes', group: 'Operations', keywords: []}];
    assert.equal(find(entries, 'route').length, 1);
    assert.equal(find(entries, 'ROUTES').length, 1);
    assert.equal(find([{label: 'Invoices', group: 'Revenue', keywords: []}], 'invoice').length, 1);
});

test('every typed word must match, in any order', () => {
    const entries = [{label: 'Payment arrangements', group: 'Revenue', keywords: ['debt']}];
    assert.equal(find(entries, 'arrangement payment').length, 1);
    assert.equal(find(entries, 'payment cable').length, 0);
    assert.deepEqual(find(entries, '   '), []);
});

test('ranking prefers label start, then label, then keyword, then group', () => {
    const entries = [
        {label: 'Group only', group: 'Invoice desk', keywords: []},
        {label: 'Batch', group: 'X', keywords: ['invoice']},
        {label: 'Unpaid invoices', group: 'X', keywords: []},
        {label: 'Invoices', group: 'X', keywords: []},
        {label: 'Invoice report', group: 'X', keywords: [], searchOnly: true},
    ];
    assert.deepEqual(find(entries, 'invoice'),
        ['Invoices', 'Invoice report', 'Unpaid invoices', 'Batch', 'Group only']);
});

test('shown pages beat search-only pages of the same tier', () => {
    const entries = [
        {label: 'Tax report', group: 'Insights', keywords: [], searchOnly: true},
        {label: 'Tax', group: 'Revenue', keywords: []},
    ];
    assert.deepEqual(find(entries, 'tax'), ['Tax', 'Tax report']);
});


// A small fake DOM: only what the wiring touches.
function el(attrs = {}) {
    const listeners = {};
    return {
        attrs: {...attrs}, children: [], hidden: false, value: '', textContent: '', focused: 0,
        getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
        setAttribute(k, v) { this.attrs[k] = String(v); },
        appendChild(c) { this.children.push(c); return c; },
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        fire(type, event = {}) { (listeners[type] || []).forEach(fn => fn({preventDefault() {}, ...event})); },
        focus() { this.focused += 1; },
        querySelectorAll() { return this.children.filter(c => c.attrs && 'data-nav-result' in c.attrs); },
    };
}

function fakeDoc({withTemplate = true} = {}) {
    const input = el(); const list = el(); const groups = el();
    const link = el({'data-nav-entry': '', 'data-label': 'Tickets', 'data-group': 'Engagement', href: '/tickets'});
    const doc = {
        activeElement: null,
        querySelector(sel) {
            if (sel.includes('data-nav-search')) return input;
            if (sel === '[data-nav-results]') return list;
            if (sel === '[data-nav-groups]') return groups;
            if (sel === '[data-nav-result-template]') return withTemplate ? template : null;
            return null;
        },
        querySelectorAll(sel) { return sel === '[data-nav-entry]' ? [link] : []; },
    };
    const template = {content: {firstElementChild: {cloneNode() {
        const a = el({'data-nav-result': ''});
        const spans = [el(), el()];
        a.querySelectorAll = () => spans;
        const item = {querySelector: () => a, a, spans};
        created.push(item);
        return item;
    }}}};
    return {doc, input, list, groups};
}
const created = [];

test('typing shows ranked matches from the menu and hides the workspace list', () => {
    const {doc, input, list, groups} = fakeDoc();
    navigationMount(doc);
    input.value = 'ticket';
    input.fire('input');
    assert.equal(list.hidden, false);
    assert.equal(groups.hidden, true);
    assert.equal(created.at(-1).a.attrs.href, '/tickets');
    assert.equal(created.at(-1).spans[0].textContent, 'Tickets');
    assert.equal(created.at(-1).spans[1].textContent, 'Engagement');
});

test('clearing the box or pressing Escape brings the workspace list back', () => {
    const {doc, input, list, groups} = fakeDoc();
    navigationMount(doc);
    input.value = 'ticket'; input.fire('input');
    input.value = ''; input.fire('input');
    assert.equal(list.hidden, true);
    assert.equal(groups.hidden, false);
    input.value = 'ticket'; input.fire('input');
    input.fire('keydown', {key: 'Escape'});
    assert.equal(input.value, '');
    assert.equal(groups.hidden, false);
});

test('without the shared search box or results region nothing is wired', () => {
    assert.equal(navigationMount({querySelector: () => null, querySelectorAll: () => []}), null);
});

test('without the row template nothing is drawn and nothing throws', () => {
    const {doc, list} = fakeDoc({withTemplate: false});
    navigationRender(doc, list, [{label: 'x', group: 'y', href: '/x'}]);
    assert.equal(list.children.length, 0);
});

test('the script holds no admin address and no inline markup classes', () => {
    const source = require('node:fs').readFileSync(require.resolve('../../src/dotmac_ui/static/dotmac-ui/js/nav-search.js'), 'utf8');
    assert.ok(!source.includes('/admin'));
    assert.ok(!source.includes('innerHTML'));
});
