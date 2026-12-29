const test = require('node:test');
const assert = require('node:assert/strict');
const menu = require('../../src/dotmac_ui/static/dotmac-ui/js/workspace-menu.js');

function node(attrs = {}, extra = {}) {
    return Object.assign({
        attrs: {...attrs}, hidden: false, focused: 0,
        getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
        setAttribute(k, v) { this.attrs[k] = String(v); },
        removeAttribute(k) { delete this.attrs[k]; },
        focus() { this.focused += 1; },
    }, extra);
}

test('toggle opens and closes one workspace and keeps list, aria and data-open together', () => {
    const group = node({'data-open': 'false'});
    const list = node({id: 'dmui-nav-a'}, {hidden: true});
    const button = node({'aria-expanded': 'false', 'aria-controls': 'dmui-nav-a'}, {closest: () => group});
    const doc = {getElementById: id => (id === 'dmui-nav-a' ? list : null)};
    assert.equal(menu.toggle(button, doc), true);
    assert.equal(list.hidden, false);
    assert.equal(button.getAttribute('aria-expanded'), 'true');
    assert.equal(group.getAttribute('data-open'), 'true');
    assert.equal(menu.toggle(button, doc), false);
    assert.equal(list.hidden, true);
    assert.equal(group.getAttribute('data-open'), 'false');
});

test('a toggle whose list is missing does nothing', () => {
    const button = node({'aria-expanded': 'false', 'aria-controls': 'nope'}, {closest: () => node()});
    assert.equal(menu.toggle(button, {getElementById: () => null}), false);
    assert.equal(button.getAttribute('aria-expanded'), 'false');
});

test('the drawer opens, closes and reports state on the button and the panel', () => {
    const panel = node({id: 'workspace-navigation'});
    const button = node({'aria-expanded': 'false', 'aria-controls': 'workspace-navigation'});
    const doc = {getElementById: () => panel};
    assert.equal(menu.drawer(button, doc), true);
    assert.equal(panel.getAttribute('data-open'), 'true');
    assert.equal(button.getAttribute('aria-expanded'), 'true');
    assert.equal(menu.drawer(button, doc, false), false);
    assert.equal(panel.getAttribute('data-open'), 'false');
});

test('the rail collapses the shell and is remembered on this device only', () => {
    const shell = node();
    const button = node({'aria-pressed': 'false'}, {closest: () => shell});
    const store = {data: {}, setItem(k, v) { this.data[k] = v; }, getItem(k) { return this.data[k] ?? null; }};
    const doc = {querySelector: () => shell};
    assert.equal(menu.rail(button, doc, store), true);
    assert.equal(shell.getAttribute('data-rail'), 'collapsed');
    assert.equal(button.getAttribute('aria-pressed'), 'true');
    assert.equal(store.data['dmui-rail'], 'collapsed');
    assert.equal(menu.rail(button, doc, store), false);
    assert.equal(shell.getAttribute('data-rail'), null);
});

test('a storage that throws never breaks the rail', () => {
    const shell = node();
    const button = node({}, {closest: () => shell});
    const store = {setItem() { throw new Error('private mode'); }};
    assert.equal(menu.rail(button, {querySelector: () => shell}, store), true);
});

test('the script holds no admin address', () => {
    const source = require('node:fs').readFileSync(require.resolve('../../src/dotmac_ui/static/dotmac-ui/js/workspace-menu.js'), 'utf8');
    assert.ok(!source.includes('/admin'));
});
