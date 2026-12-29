// Workspace menu: a toggle opens and closes the page list of one workspace.
// Plain script, no framework. The server decides which workspace starts open
// (data-open and the hidden attribute); this only flips them together, so the
// list, aria-expanded and data-open can never disagree. Listeners sit on the
// document, so a menu swapped in later works without being initialised.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else root.DotmacWorkspaceMenu = api;
    if (typeof document !== 'undefined' && root === window) {
        let store = null;
        try { store = root.localStorage; } catch (error) { store = null; }
        api.mount(root.document, store);
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    function toggle(button, doc) {
        const group = button.closest('[data-nav-group]');
        const list = doc.getElementById(button.getAttribute('aria-controls') || '');
        if (!group || !list) return false;
        const open = button.getAttribute('aria-expanded') !== 'true';
        button.setAttribute('aria-expanded', open ? 'true' : 'false');
        group.setAttribute('data-open', open ? 'true' : 'false');
        list.hidden = !open;
        // One workspace is open at a time: opening this one closes the rest.
        if (open && doc.querySelectorAll) {
            doc.querySelectorAll('[data-nav-toggle][aria-expanded="true"]').forEach(other => {
                if (other === button) return;
                const otherGroup = other.closest('[data-nav-group]');
                const otherList = doc.getElementById(other.getAttribute('aria-controls') || '');
                other.setAttribute('aria-expanded', 'false');
                if (otherGroup) otherGroup.setAttribute('data-open', 'false');
                if (otherList) otherList.hidden = true;
            });
        }
        return open;
    }

    const RAIL_KEY = 'dmui-rail';

    function drawer(button, doc, open) {
        const panel = doc.getElementById(button.getAttribute('aria-controls') || '');
        if (!panel) return false;
        const next = open === undefined ? button.getAttribute('aria-expanded') !== 'true' : open;
        button.setAttribute('aria-expanded', next ? 'true' : 'false');
        panel.setAttribute('data-open', next ? 'true' : 'false');
        return next;
    }

    // The rail (collapsed sidebar) is remembered on this device only.
    function rail(button, doc, storage, collapsed) {
        const shell = button.closest('[data-shell]') || doc.querySelector('[data-shell]');
        if (!shell) return false;
        const next = collapsed === undefined ? shell.getAttribute('data-rail') !== 'collapsed' : collapsed;
        if (next) shell.setAttribute('data-rail', 'collapsed'); else shell.removeAttribute('data-rail');
        button.setAttribute('aria-pressed', next ? 'true' : 'false');
        try { if (storage) storage.setItem(RAIL_KEY, next ? 'collapsed' : 'open'); } catch (error) { /* private mode */ }
        return next;
    }

    function mount(doc, storage) {
        let saved = null;
        try { saved = storage ? storage.getItem(RAIL_KEY) : null; } catch (error) { saved = null; }
        const railButton = doc.querySelector('[data-nav-rail]');
        // No choice made yet: the icon rail is the default at tablet widths (not a phone, which has the drawer).
        const win = doc.defaultView;
        const tablet = !!(win && typeof win.matchMedia === 'function' && win.matchMedia('(min-width: 40rem) and (max-width: 63.999rem)').matches);
        if (railButton && (saved === 'collapsed' || (saved === null && tablet))) rail(railButton, doc, null, true);
        brands(doc);
        doc.addEventListener('click', event => {
            const target = event.target && event.target.closest ? event.target : null;
            if (!target) return;
            const toggler = target.closest('[data-nav-toggle]');
            if (toggler) { toggle(toggler, doc); return; }
            const opener = target.closest('[data-nav-drawer]');
            if (opener) { drawer(opener, doc); return; }
            const railTrigger = target.closest('[data-nav-rail]');
            if (railTrigger) { rail(railTrigger, doc, storage); return; }
            // A link inside an open drawer closes it.
            if (target.closest('#workspace-navigation a[href]')) {
                const button = doc.querySelector('[data-nav-drawer]');
                if (button) drawer(button, doc, false);
            }
        });
        doc.addEventListener('keydown', event => {
            if (event.key !== 'Escape') return;
            const button = doc.querySelector('[data-nav-drawer][aria-expanded="true"]');
            if (button) { drawer(button, doc, false); button.focus(); }
        });
    }

    // A logo drawn under its minimum height (very wide or tiny) gets the name beside it.
    function wireBrand(mark) {
        const name = mark.querySelector('[data-brand-name]');
        const logos = Array.from(mark.querySelectorAll('[data-brand-logo]'));
        if (!name || logos.length === 0) return;
        const min = Number(mark.getAttribute('data-min-height') || 16);
        const check = () => {
            const shown = logos.find((img) => img.getBoundingClientRect().height > 0);
            if (!shown || !shown.complete) return;
            const small = shown.getBoundingClientRect().height < min;
            name.hidden = !small;
            logos.forEach((img) => img.setAttribute('alt', small ? '' : name.textContent.trim()));
            if (small) mark.setAttribute('data-name-beside', ''); else mark.removeAttribute('data-name-beside');
        };
        logos.forEach((img) => { img.addEventListener('load', check); img.addEventListener('error', check); });
        check();
    }

    function brands(doc) {
        if (doc.querySelectorAll) doc.querySelectorAll('[data-brand-mark]').forEach(wireBrand);
    }

    return {toggle, drawer, rail, mount, wireBrand, brands};
}));
