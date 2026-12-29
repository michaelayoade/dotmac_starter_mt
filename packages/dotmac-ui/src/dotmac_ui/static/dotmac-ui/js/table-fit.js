// A table shows every column that fits. Columns declare a priority in the colgroup
// (data-priority 2 or 3; 1 always stays). When the table is wider than its card the
// lowest-priority columns give way one at a time, only until it fits; they return when
// there is room. Without this file the table scrolls inside its card.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else {
        root.DotmacTableFit = api;
        root.document.addEventListener('DOMContentLoaded', () => api.mount(root.document));
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    function setHidden(table, index, on) {
        table.querySelectorAll('tr > :nth-child(' + (index + 1) + ')').forEach((cell) => {
            if (on) cell.setAttribute('data-fit-hidden', ''); else cell.removeAttribute('data-fit-hidden');
        });
    }

    // Columns that may give way, lowest priority first (3 before 2, later before earlier).
    function giveWayOrder(table) {
        const cols = Array.from(table.querySelectorAll('colgroup > col'));
        return cols
            .map((col, index) => ({index, priority: Number(col.getAttribute('data-priority') || 1)}))
            .filter((entry) => entry.priority > 1)
            .sort((a, b) => b.priority - a.priority || b.index - a.index);
    }

    function fit(wrap) {
        const table = wrap.querySelector('table');
        if (!table) return [];
        const order = giveWayOrder(table);
        order.forEach((entry) => setHidden(table, entry.index, false));
        const hidden = [];
        for (const entry of order) {
            if (wrap.scrollWidth <= wrap.clientWidth + 1) break;
            setHidden(table, entry.index, true);
            hidden.push(entry.index);
        }
        return hidden;
    }

    function wire(wrap, win) {
        fit(wrap);
        if (typeof win.ResizeObserver === 'function') {
            let width = wrap.clientWidth;
            new win.ResizeObserver(() => { if (wrap.clientWidth !== width) { width = wrap.clientWidth; fit(wrap); } }).observe(wrap);
        }
    }

    function mount(doc) {
        const win = doc.defaultView || globalThis;
        doc.querySelectorAll('.dmui-table-wrap').forEach((wrap) => wire(wrap, win));
        doc.addEventListener('dotmac:list-refreshed', () => doc.querySelectorAll('.dmui-table-wrap').forEach((wrap) => wire(wrap, win)));
    }

    return {mount, fit, giveWayOrder, setHidden};
}));
