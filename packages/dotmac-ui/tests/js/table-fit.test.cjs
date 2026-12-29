const test = require('node:test');
const assert = require('node:assert/strict');
const fit = require('../../src/dotmac_ui/static/dotmac-ui/js/table-fit.js');

function fake(widths) {
    // widths: scrollWidth for the number of hidden columns (0, 1, 2 ...)
    const hiddenIdx = new Set();
    const cols = [1, 1, 2, 3, 3].map((p) => ({getAttribute: (k) => (k === 'data-priority' && p > 1 ? String(p) : null)}));
    const table = {
        querySelectorAll(sel) {
            if (sel === 'colgroup > col') return cols;
            const i = Number(/nth-child\((\d+)\)/.exec(sel)[1]) - 1;
            return [{setAttribute() { hiddenIdx.add(i); }, removeAttribute() { hiddenIdx.delete(i); }}];
        },
    };
    const wrap = {querySelector: () => table, clientWidth: 100, get scrollWidth() { return widths[hiddenIdx.size]; }};
    return {wrap, hiddenIdx};
}

test('columns give way lowest priority first, only until the table fits', () => {
    const {wrap, hiddenIdx} = fake([140, 120, 100]);
    assert.deepEqual(fit.fit(wrap), [4, 3]);
    assert.deepEqual([...hiddenIdx].sort(), [3, 4]);
});

test('nothing gives way when it all fits', () => {
    const {wrap} = fake([100]);
    assert.deepEqual(fit.fit(wrap), []);
});

test('the name column (priority 1) is never hidden', () => {
    const {wrap} = fake([300, 300, 300, 300]);
    assert.deepEqual(fit.fit(wrap), [4, 3, 2]);
});
