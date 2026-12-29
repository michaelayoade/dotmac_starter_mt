// Action parts: the confirmation dialog, the row menu, the bulk bar and one
// send per form. Everything works without this file: a confirm opener is a
// link to the confirmation page, a row menu is a <details>, and the bulk bar
// is a form. Words are read from the markup; none live here.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else {
        root.DotmacActions = api;
        root.document.addEventListener('DOMContentLoaded', () => api.mountAndFollow(root.document));
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    // Open a confirmation. Focus starts on Cancel and returns to the opener.
    function openDialog(dialog, opener) {
        dialog._opener = opener || null;
        if (typeof dialog.showModal === 'function') dialog.showModal();
        else dialog.setAttribute('open', '');
        const cancel = dialog.querySelector('[data-confirm-cancel]');
        if (cancel && typeof cancel.focus === 'function') cancel.focus();
    }

    function closeDialog(dialog) {
        if (typeof dialog.close === 'function') dialog.close();
        else dialog.removeAttribute('open');
        restoreFocus(dialog);
    }

    function restoreFocus(dialog) {
        const opener = dialog._opener;
        dialog._opener = null;
        if (opener && opener.isConnected !== false && typeof opener.focus === 'function') opener.focus();
    }

    // Wiring runs again after a list part is swapped in place: an element that is
    // already wired is left alone, a new one is wired exactly as after a full load.
    function once(element, name) {
        const key = '_dmuiWired_' + name;
        if (element[key]) return false;
        element[key] = true;
        return true;
    }

    function wireDialog(dialog) {
        if (!once(dialog, 'dialog')) return;
        const cancel = dialog.querySelector('[data-confirm-cancel]');
        if (cancel) cancel.addEventListener('click', () => closeDialog(dialog));
        // Escape: the browser closes a modal dialog itself; fire the same way when it cannot.
        dialog.addEventListener('keydown', (event) => {
            if (event.key === 'Escape' && typeof dialog.showModal !== 'function') closeDialog(dialog);
        });
        // A close by any route (Escape, Cancel, submit) returns focus.
        dialog.addEventListener('close', () => restoreFocus(dialog));
    }

    function wireOpener(opener, doc) {
        if (!once(opener, 'opener')) return;
        opener.addEventListener('click', (event) => {
            if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
            const dialog = doc.getElementById(opener.getAttribute('data-confirm-open'));
            if (!dialog) return; // no dialog on the page: the link goes to the confirmation page
            event.preventDefault();
            const menu = typeof opener.closest === 'function' ? opener.closest('[data-row-menu]') : null;
            if (menu) menu.removeAttribute('open');
            openDialog(dialog, menu ? menu.querySelector('summary') || opener : opener);
        });
    }

    function wireRowMenu(menu, doc) {
        if (!once(menu, 'menu')) return;
        const summary = menu.querySelector('summary');
        menu.addEventListener('keydown', (event) => {
            if (event.key === 'Escape' && menu.hasAttribute('open')) {
                menu.removeAttribute('open');
                if (summary && typeof summary.focus === 'function') summary.focus();
            }
        });
        const outside = (event) => {
            if (menu.isConnected === false) { doc.removeEventListener('click', outside); return; }
            if (menu.hasAttribute('open') && !menu.contains(event.target)) menu.removeAttribute('open');
        };
        doc.addEventListener('click', outside);
    }

    function selectedCount(doc, formId) {
        return Array.from(doc.querySelectorAll('input[name="ids"]'))
            .filter((box) => box.getAttribute('form') === formId && box.checked).length;
    }

    // The bar is shown only while rows are ticked; the count text comes from the
    // markup's template, with {count} replaced.
    function wireBulkBar(bar, doc) {
        if (!once(bar, 'bulk')) return;
        const template = bar.getAttribute('data-selected-template') || '';
        const label = bar.querySelector('[data-bulk-count]');
        const initial = label ? label.textContent : '';
        const sync = () => {
            const n = selectedCount(doc, bar.getAttribute('id'));
            if (label) label.textContent = n > 0 ? template.replace('{count}', String(n)) : initial;
            const noun = n === 1 ? bar.getAttribute('data-noun') : bar.getAttribute('data-noun-plural');
            const titleTemplate = bar.getAttribute('data-title-template');
            const targetTemplate = bar.getAttribute('data-target-template');
            bar.querySelectorAll('[data-bulk-action]').forEach((button) => {
                button.disabled = n === 0;
                if (n > 0 && noun && titleTemplate && targetTemplate) {
                    const target = targetTemplate.replace('{count}', String(n)).replace('{noun}', noun);
                    button.textContent = titleTemplate.replace('{action}', button.getAttribute('data-label') || '').replace('{target}', target);
                }
            });
            bar.hidden = n === 0;
            return n;
        };
        doc.addEventListener('change', (event) => {
            const target = event.target;
            if (target && target.getAttribute && target.getAttribute('name') === 'ids') sync();
        });
        sync();
    }

    // One send per form: only the button that was pressed shows as busy (a form may have a
    // second submit, such as a preview); the form cannot go twice.
    function wireOnce(form) {
        if (!once(form, 'once')) return;
        form.addEventListener('submit', (event) => {
            if (form.getAttribute('data-sent') === 'true') { event.preventDefault(); return; }
            form.setAttribute('data-sent', 'true');
            const pressed = event && event.submitter ? [event.submitter] : Array.from(form.querySelectorAll('button[type="submit"]'));
            pressed.forEach((button) => { button.setAttribute('aria-busy', 'true'); });
        });
    }

    function mount(doc) {
        doc.querySelectorAll('[data-confirm-dialog]').forEach(wireDialog);
        doc.querySelectorAll('[data-confirm-open]').forEach((o) => wireOpener(o, doc));
        doc.querySelectorAll('[data-row-menu]').forEach((m) => wireRowMenu(m, doc));
        doc.querySelectorAll('[data-bulk-bar]').forEach((b) => wireBulkBar(b, doc));
        doc.querySelectorAll('[data-once], [data-confirm-form]').forEach(wireOnce);
    }

    function mountAndFollow(doc) {
        mount(doc);
        // A list part swapped in place, or the side panel, carries new menus, dialogs and openers.
        ['dotmac:list-refreshed', 'dotmac:panel-loaded', 'htmx:afterSettle'].forEach((name) =>
            doc.addEventListener(name, () => mount(doc)));
        // New content goes in before the old goes out. Of a group the browser keeps one section
        // open, the old one: its sections leave the group first.
        doc.addEventListener('htmx:beforeSwap', (event) => {
            const {shouldSwap, target} = event.detail || {};
            if (!shouldSwap || !target || !target.querySelectorAll) return;
            target.querySelectorAll('details[name]').forEach((section) => section.removeAttribute('name'));
        });
        // Sent by htmx and answered on the same page: a refused form can be sent again.
        doc.addEventListener('htmx:afterRequest', (event) => {
            const form = event.target;
            if (!form || !form.hasAttribute || !form.hasAttribute('data-sent')) return;
            form.removeAttribute('data-sent');
            form.querySelectorAll('[aria-busy="true"]').forEach((button) => button.removeAttribute('aria-busy'));
        });
    }

    return {mount, mountAndFollow, openDialog, closeDialog, wireDialog, wireOpener, wireRowMenu, wireBulkBar, wireOnce, selectedCount};
}));
