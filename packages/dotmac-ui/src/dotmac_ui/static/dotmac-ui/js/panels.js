// One panel open at a time: the Filters and Columns panels and a row menu are
// <details> marked data-panel (a row menu: data-row-menu). Opening one closes the
// others; Escape and a click outside close the open one, and Escape returns focus
// to its button. Without this file every panel is a plain <details> that opens and
// closes by itself.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else {
        root.DotmacPanels = api;
        root.document.addEventListener('DOMContentLoaded', () => api.mount(root.document));
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    const PANELS = 'details[data-panel], details[data-row-menu]';

    function openPanels(doc) {
        return Array.from(doc.querySelectorAll(PANELS)).filter((panel) => panel.hasAttribute('open'));
    }

    function closeOthers(doc, keep) {
        openPanels(doc).forEach((panel) => { if (panel !== keep) panel.removeAttribute('open'); });
    }

    function onEscape(doc, event) {
        if (event.key !== 'Escape') return false;
        const open = openPanels(doc);
        if (open.length === 0) return false;
        open.forEach((panel) => panel.removeAttribute('open'));
        const summary = open[0].querySelector('summary');
        if (summary && typeof summary.focus === 'function') summary.focus();
        return true;
    }

    function onClick(doc, event) {
        openPanels(doc).forEach((panel) => { if (!panel.contains(event.target)) panel.removeAttribute('open'); });
    }

    function mount(doc) {
        doc.addEventListener('toggle', (event) => {
            const panel = event.target;
            if (panel && typeof panel.matches === 'function' && panel.matches(PANELS) && panel.hasAttribute('open')) closeOthers(doc, panel);
        }, true);
        doc.addEventListener('keydown', (event) => { onEscape(doc, event); });
        doc.addEventListener('click', (event) => { onClick(doc, event); });
    }

    return {mount, closeOthers, onEscape, onClick, openPanels};
}));
