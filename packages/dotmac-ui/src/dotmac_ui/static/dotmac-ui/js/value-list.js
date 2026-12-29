// Value list: move buttons that reorder rows and renumber their order boxes.
// Without this file the order boxes are typed numbers and the server sorts.
// The button labels come from the markup's data attributes.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else {
        root.DotmacValueList = api;
        root.document.addEventListener('DOMContentLoaded', () => api.mount(root.document));
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    function renumber(rows) {
        rows.forEach((row, index) => {
            const box = row.querySelector('[data-value-order]');
            if (box) box.value = String(index * 10);
        });
    }

    // Swap a row with its neighbour in the list and renumber every order box.
    function move(list, row, delta) {
        const rows = Array.from(list.querySelectorAll('[data-value-row]'));
        const at = rows.indexOf(row);
        const to = at + delta;
        if (at < 0 || to < 0 || to >= rows.length) return false;
        rows.splice(at, 1);
        rows.splice(to, 0, row);
        rows.forEach((r) => r.parentNode.appendChild(r));
        renumber(rows);
        return true;
    }

    function wire(doc, root) {
        const upLabel = root.getAttribute('data-move-up') || '';
        const downLabel = root.getAttribute('data-move-down') || '';
        root.querySelectorAll('[data-value-row]').forEach((row) => {
            const holder = doc.createElement('span');
            holder.className = 'dmui-value-list__move';
            [['up', upLabel, -1, '\u2191'], ['down', downLabel, 1, '\u2193']].forEach(([kind, label, delta, glyph]) => {
                const button = doc.createElement('button');
                button.type = 'button';
                button.className = 'dmui-value-list__move-button';
                button.setAttribute('aria-label', label);
                button.setAttribute('data-move', kind);
                button.textContent = glyph;
                button.addEventListener('click', () => {
                    if (move(root, row, delta)) button.focus();
                });
                holder.appendChild(button);
            });
            row.appendChild(holder);
        });
    }

    function mount(doc) {
        doc.querySelectorAll('[data-value-list]').forEach((list) => wire(doc, list));
    }

    return {mount, move, renumber, wire};
}));
