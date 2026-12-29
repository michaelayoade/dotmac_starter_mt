const test = require('node:test');
const assert = require('node:assert');
const view = require('../../src/dotmac_ui/static/dotmac-ui/js/map-view.js');

const point = (id, lat, extra) => ({ id, label: 'p' + id, lat, lng: 1, tone: 'neutral', ...extra });
const drawn = (features) => new Map(view.entries(features).map((e) => [e.key, e]));

test('only what changed is moved, restyled, added or removed', () => {
    const before = drawn({ points: [point(1, 1), point(2, 2), point(3, 3)] });
    const after = view.entries({ points: [point(1, 1), point(2, 9), point(3, 3, { tone: 'warning' }), point(4, 4)] });
    const diff = view.changes(before, after);
    const keys = (list) => list.map((e) => e.key);
    assert.deepStrictEqual(keys(diff.add), ['points:4']);
    assert.deepStrictEqual(keys(diff.move), ['points:2']);
    assert.deepStrictEqual(keys(diff.restyle), ['points:3']);
    assert.deepStrictEqual(diff.remove, []);
    assert.deepStrictEqual(view.changes(before, []).remove.length, 3);
});

test('a line keeps its gap and positions are text', () => {
    const [line] = view.entries({ lines: [{ id: 1, parts: [[[0, 0], [1, 1]], [[2, 2]]] }] });
    assert.strictEqual(view.latLngs(line).length, 3);
    assert.strictEqual(view.positionText(line, '{count} points'), '3 points');
    const [joined] = view.entries({ lines: [{ id: 1, parts: [[[0, 0], [1, 1], [2, 2]]] }] });
    assert.strictEqual(view.changes(new Map([['lines:1', line]]), [joined]).move.length, 1);
    assert.strictEqual(view.isPosition(91, 0), false);
});

test('sorting by a column, both ways', () => {
    const list = view.entries({ points: [point(10, 1), point(2, 1)] });
    assert.deepStrictEqual(view.sortEntries(list, 'label', false).map((e) => e.item.id), [2, 10]);
    assert.deepStrictEqual(view.sortEntries(list, 'label', true).map((e) => e.item.id), [10, 2]);
});

test('only paths on the app are links', () => {
    assert.strictEqual(view.isLocalPath('/a'), true);
    for (const href of ['//x.test', '/\\x.test', 'javascript:alert(1)', 'https://x.test', '', undefined]) {
        assert.strictEqual(view.isLocalPath(href), false, String(href));
    }
});
