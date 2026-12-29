const test = require('node:test');
const assert = require('node:assert');
const playback = require('../../src/dotmac_ui/static/dotmac-ui/js/map-playback.js');

const positions = [[0, 0, 0], [10, 0, 10], [100, 0, 20, 160], [170, 0, 30]];
const parts = [[0, 1], [2, 3]];

test('the marker moves between fixes, waits at a repeated one and vanishes in a gap', () => {
    assert.deepStrictEqual(playback.at(positions, parts, 5).position, [0, 5]);
    assert.strictEqual(playback.at(positions, parts, 50).position, null);
    assert.deepStrictEqual(playback.at(positions, parts, 130).position, [0, 20]);
    assert.deepStrictEqual(playback.at(positions, parts, 165).position, [0, 25]);
    assert.deepStrictEqual(playback.at(positions, parts, 999).position, [0, 30]);
});

test('each part is its own line', () => {
    assert.deepStrictEqual(playback.lines(positions, parts).map((l) => l.length), [2, 2]);
});
