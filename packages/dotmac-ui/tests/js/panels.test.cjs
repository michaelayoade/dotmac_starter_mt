const test = require('node:test');
const assert = require('node:assert/strict');
const panels = require('../../src/dotmac_ui/static/dotmac-ui/js/panels.js');

const panel = (open) => {
    const attrs = open ? {open: ''} : {};
    const summary = {focused: 0, focus() { this.focused += 1; }};
    return {
        summary, attrs,
        hasAttribute: (k) => k in attrs,
        removeAttribute: (k) => { delete attrs[k]; },
        querySelector: () => summary,
        contains(target) { return target === this; },
    };
};
const docOf = (list) => ({querySelectorAll: () => list});

test('opening one panel closes the others', () => {
    const a = panel(true), b = panel(true);
    panels.closeOthers(docOf([a, b]), b);
    assert.equal(a.hasAttribute('open'), false);
    assert.equal(b.hasAttribute('open'), true);
});

test('Escape closes the open panel and returns focus to its button', () => {
    const a = panel(true);
    assert.equal(panels.onEscape(docOf([a]), {key: 'Escape'}), true);
    assert.equal(a.hasAttribute('open'), false);
    assert.equal(a.summary.focused, 1);
    assert.equal(panels.onEscape(docOf([a]), {key: 'Enter'}), false);
});

test('a click outside closes a panel, a click inside keeps it', () => {
    const a = panel(true), b = panel(true);
    panels.onClick(docOf([a, b]), {target: a});
    assert.equal(a.hasAttribute('open'), true);
    assert.equal(b.hasAttribute('open'), false);
});
