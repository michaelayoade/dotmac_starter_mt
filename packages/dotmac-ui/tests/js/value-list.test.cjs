const test = require('node:test');
const assert = require('node:assert/strict');
const vl = require('../../src/dotmac_ui/static/dotmac-ui/js/value-list.js');

function row(name) {
    const box = {value: '0'};
    const parent = {order: []};
    const r = {name, parentNode: parent, querySelector: () => box, box};
    return r;
}

test('moving a row reorders the list and renumbers the boxes in tens', () => {
    const a = row('a'); const b = row('b'); const c = row('c');
    const parent = {children: [a, b, c], appendChild(x) { this.children = this.children.filter((y) => y !== x).concat(x); }};
    [a, b, c].forEach((r) => { r.parentNode = parent; });
    const list = {querySelectorAll: () => parent.children.slice()};
    assert.equal(vl.move(list, c, -1), true);
    assert.deepEqual(parent.children.map((r) => r.name), ['a', 'c', 'b']);
    assert.deepEqual(parent.children.map((r) => r.box.value), ['0', '10', '20']);
});

test('the first row cannot move up and the last cannot move down', () => {
    const a = row('a'); const b = row('b');
    const parent = {children: [a, b], appendChild() {}};
    [a, b].forEach((r) => { r.parentNode = parent; });
    const list = {querySelectorAll: () => [a, b]};
    assert.equal(vl.move(list, a, -1), false);
    assert.equal(vl.move(list, b, 1), false);
});
