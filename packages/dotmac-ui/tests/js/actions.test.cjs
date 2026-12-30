const test = require('node:test');
const assert = require('node:assert/strict');
const actions = require('../../src/dotmac_ui/static/dotmac-ui/js/actions.js');

function el(attrs = {}, extra = {}) {
    const listeners = {};
    const a = {...attrs};
    return Object.assign({
        listeners, attrs: a, focused: 0, isConnected: true, open: false, children: {},
        getAttribute(k) { return k in a ? a[k] : null; },
        setAttribute(k, v) { a[k] = String(v); },
        removeAttribute(k) { delete a[k]; },
        hasAttribute(k) { return k in a; },
        addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
        focus() { this.focused += 1; },
        querySelector(sel) { return this.children[sel] || null; },
        querySelectorAll() { return []; },
        fire(t, ev = {}) { (listeners[t] || []).forEach((fn) => fn(ev)); },
    }, extra);
}

function dialog() {
    const cancel = el({'data-confirm-cancel': ''});
    const d = el({}, {
        children: {'[data-confirm-cancel]': cancel},
        showModal() { this.modal = true; },
        close() { this.modal = false; this.fire('close'); },
    });
    return {d, cancel};
}

test('opening focuses Cancel; closing returns focus to the opener', () => {
    const {d, cancel} = dialog();
    const opener = el({'data-confirm-open': 'dlg'});
    actions.wireDialog(d);
    actions.openDialog(d, opener);
    assert.equal(d.modal, true);
    assert.equal(cancel.focused, 1);
    cancel.fire('click');
    assert.equal(d.modal, false);
    assert.equal(opener.focused, 1);
});

test('Escape closes a dialog the browser cannot close itself', () => {
    const d = el({}, {children: {'[data-confirm-cancel]': el()}});
    const opener = el();
    actions.wireDialog(d);
    actions.openDialog(d, opener);
    assert.ok(d.hasAttribute('open'));
    d.fire('keydown', {key: 'Escape'});
    assert.ok(!d.hasAttribute('open'));
    assert.equal(opener.focused, 1);
});

test('the opener falls back to its link when there is no dialog', () => {
    const doc = {getElementById: () => null};
    const opener = el({'data-confirm-open': 'missing'});
    actions.wireOpener(opener, doc);
    let prevented = false;
    opener.fire('click', {preventDefault() { prevented = true; }});
    assert.equal(prevented, false);
});

test('a modified click is left to the browser', () => {
    const {d} = dialog();
    const doc = {getElementById: () => d};
    const opener = el({'data-confirm-open': 'dlg'});
    actions.wireOpener(opener, doc);
    let prevented = false;
    opener.fire('click', {ctrlKey: true, preventDefault() { prevented = true; }});
    assert.equal(prevented, false);
    assert.equal(d.modal, undefined);
});

test('the row menu closes on Escape and returns focus to its trigger', () => {
    const summary = el();
    const menu = el({open: ''}, {children: {summary}, contains: () => false});
    const doc = el();
    actions.wireRowMenu(menu, doc);
    menu.fire('keydown', {key: 'Escape'});
    assert.ok(!menu.hasAttribute('open'));
    assert.equal(summary.focused, 1);
});

test('the bulk bar counts ticked rows with its own template', () => {
    const label = el({}, {textContent: 'none'});
    const button = el({}, {disabled: false});
    const bar = el({id: 'bulk', 'data-selected-template': '{count} chosen'}, {
        querySelector(sel) { return sel === '[data-bulk-count]' ? label : null; },
        querySelectorAll() { return [button]; },
    });
    const boxes = [
        el({name: 'ids', form: 'bulk'}, {checked: true}),
        el({name: 'ids', form: 'bulk'}, {checked: true}),
        el({name: 'ids', form: 'other'}, {checked: true}),
    ];
    const doc = el({}, {querySelectorAll: () => boxes});
    actions.wireBulkBar(bar, doc);
    assert.equal(label.textContent, '2 chosen');
    assert.equal(button.disabled, false);
    boxes[0].checked = false; boxes[1].checked = false;
    doc.fire('change', {target: boxes[0]});
    assert.equal(label.textContent, 'none');
    assert.equal(button.disabled, true);
});

test('a form is sent once', () => {
    const button = el();
    const form = el({}, {querySelectorAll: () => [button]});
    actions.wireOnce(form);
    let blocked = 0;
    form.fire('submit', {preventDefault() { blocked += 1; }});
    assert.equal(blocked, 0);
    assert.equal(button.getAttribute('aria-busy'), 'true');
    form.fire('submit', {preventDefault() { blocked += 1; }});
    assert.equal(blocked, 1);
});

test('a bulk button reads the action with the count and noun from the markup', () => {
    const label = el({}, {textContent: 'none'});
    const button = el({'data-label': 'Close'}, {disabled: false, textContent: 'Close accounts'});
    const bar = el({
        id: 'bulk', 'data-selected-template': '{count} chosen', 'data-title-template': '{action} {target}',
        'data-target-template': '{count} {noun}', 'data-noun': 'account', 'data-noun-plural': 'accounts',
    }, {
        querySelector(sel) { return sel === '[data-bulk-count]' ? label : null; },
        querySelectorAll() { return [button]; },
    });
    const boxes = [el({name: 'ids', form: 'bulk'}, {checked: true}), el({name: 'ids', form: 'bulk'}, {checked: true})];
    const doc = el({}, {querySelectorAll: () => boxes});
    actions.wireBulkBar(bar, doc);
    assert.equal(button.textContent, 'Close 2 accounts');
    boxes[1].checked = false; doc.fire('change', {target: boxes[0]});
    assert.equal(button.textContent, 'Close 1 account');
});

test('only the pressed submit button shows as busy', () => {
    const save = el(); const preview = el();
    const form = el({}, {querySelectorAll: () => [save, preview]});
    actions.wireOnce(form);
    form.fire('submit', {submitter: preview, preventDefault() {}});
    assert.equal(preview.getAttribute('aria-busy'), 'true');
    assert.equal(save.getAttribute('aria-busy'), null);
});

test('a form htmx has answered can be sent again', () => {
    const save = el();
    const form = el({}, {querySelectorAll: () => [save]});
    const doc = el();
    actions.mountAndFollow(doc);
    actions.wireOnce(form);
    const stopped = [];
    const send = () => form.fire('submit', {submitter: save, preventDefault() { stopped.push(1); }, stopImmediatePropagation() {}});
    send(); send();
    assert.equal(stopped.length, 1);
    save.setAttribute('aria-busy', 'true');
    doc.fire('htmx:afterRequest', {target: form});
    assert.equal(save.getAttribute('aria-busy'), null);
    send();
    assert.equal(stopped.length, 1);
});

test('sections about to be replaced leave their group, so the new open one stays open', () => {
    const doc = el();
    actions.mountAndFollow(doc);
    const old = el({name: 'series', open: ''});
    const target = {querySelectorAll: () => [old]};
    doc.fire('htmx:beforeSwap', {detail: {shouldSwap: false, target}});
    assert.equal(old.getAttribute('name'), 'series');
    doc.fire('htmx:beforeSwap', {detail: {shouldSwap: true, target}});
    assert.equal(old.getAttribute('name'), null);
});
