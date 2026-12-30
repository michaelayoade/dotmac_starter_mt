const test = require('node:test');
const assert = require('node:assert/strict');
const settings = require('../../src/dotmac_ui/static/dotmac-ui/js/settings.js');

function el(extra = {}) {
    const listeners = {};
    const attrs = {};
    return Object.assign({
        hidden: true, value: '', listeners, attrs, textContent: '',
        addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
        fire(t) { (listeners[t] || []).forEach((fn) => fn({})); },
        getAttribute(k) { return k in attrs ? attrs[k] : null; },
        setAttribute(k, v) { attrs[k] = String(v); },
        removeAttribute(k) { delete attrs[k]; },
    }, extra);
}
const field = (map, attrs = {}) => Object.assign(el(), {
    querySelector: (sel) => map[sel] || null,
    getAttribute: (k) => (k in attrs ? attrs[k] : null),
});

test('typing a good hex moves the picker; a bad one is flagged', () => {
    const picker = el({value: '#000000'});
    const text = el();
    settings.wireColor(field({'input[type="color"]': picker, '[data-color-text]': text}));
    assert.equal(text.hidden, false);
    text.value = '#AABBCC'; text.fire('input');
    assert.equal(picker.value, '#aabbcc');
    text.value = '#zzz'; text.fire('input');
    assert.equal(text.getAttribute('aria-invalid'), 'true');
    picker.value = '#112233'; picker.fire('input');
    assert.equal(text.value, '#112233');
});

test('an image over the limit is cleared with the markup\'s own message', () => {
    const input = el({files: [{size: 5000}], value: 'x'});
    const message = el();
    settings.wireImage(field({'[data-image-input]': input, '[data-image-error]': message}, {'data-max-bytes': '1000', 'data-too-large': 'M-too large'}));
    input.fire('change');
    assert.equal(message.hidden, false);
    assert.equal(message.textContent, 'M-too large');
    assert.equal(input.value, '');
    input.files = [{size: 10}]; input.fire('change');
    assert.equal(message.hidden, true);
});

test('the choice is one control: typing a label picks it, a stray entry reverts', () => {
    const options = [
        {text: 'Lagos', value: 'lagos', selected: false},
        {text: 'London', value: 'london', selected: true},
        {text: 'Paris', value: 'paris', selected: false},
    ];
    const filter = el();
    const select = el({options, value: 'london'});
    settings.wireChoice(field({'[data-choice-filter]': filter, select}));
    assert.equal(filter.hidden, false);
    assert.equal(select.hidden, true);
    assert.equal(filter.value, 'London');
    filter.value = 'paris'; filter.fire('input');
    assert.equal(select.value, 'paris');
    filter.value = 'zzz'; filter.fire('change');
    assert.equal(filter.value, 'Paris');
});

test('on a phone the group list starts closed, elsewhere it stays open', () => {
    const open = () => { const attrs = {open: ''}; return {attrs, hasAttribute: (k) => k in attrs, removeAttribute: (k) => { delete attrs[k]; }}; };
    const phone = open(); const wide = open();
    assert.equal(settings.wireNav(phone, {matchMedia: () => ({matches: true})}), true);
    assert.equal(phone.hasAttribute('open'), false);
    settings.wireNav(wide, {matchMedia: () => ({matches: false})});
    assert.equal(wide.hasAttribute('open'), true);
});
