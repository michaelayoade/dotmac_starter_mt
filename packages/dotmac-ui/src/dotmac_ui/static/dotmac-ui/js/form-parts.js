// Repeatable rows (add, remove, reorder, renumber) and date ranges (ordered
// ends), and fields shown only with the choice they belong to. Everything works without this file: rows are plain rows and the server
// checks the range. Words are read from the markup; none live here.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else {
        root.DotmacFormParts = api;
        root.document.addEventListener('DOMContentLoaded', () => api.mount(root.document));
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    const ATTRS = ['name', 'id', 'for', 'aria-describedby', 'data-shown-when'];

    function escapeRe(text) { return String(text).replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }

    // Rewrite "<name>-<n>-" (also after "f-") to the row's current index.
    function renumber(row, prefix, index) {
        const re = new RegExp('(^| |\\bf-)' + escapeRe(prefix) + '-(\\d+|__index__)-', 'g');
        row.querySelectorAll('*').forEach((node) => {
            ATTRS.forEach((attr) => {
                const value = node.getAttribute(attr);
                if (value === null) return;
                const next = value.replace(re, (m, lead) => lead + prefix + '-' + index + '-');
                if (next !== value) node.setAttribute(attr, next);
            });
        });
    }

    function limits(box) {
        const min = Number(box.getAttribute('data-min')) || 0;
        const max = Number(box.getAttribute('data-max')) || 0;
        return {min, max};
    }

    function rowsOf(box) { return Array.from(box.querySelector('[data-repeat-rows]').querySelectorAll('[data-repeat-row]')); }

    function say(box, key) {
        const status = box.querySelector('[data-repeat-status]');
        if (status) status.textContent = box.getAttribute('data-word-' + key) || '';
    }

    function reveal(row) {
        row.querySelectorAll('[data-repeat-up], [data-repeat-down], [data-repeat-remove]').forEach((b) => b.removeAttribute('hidden'));
    }

    // Names stay contiguous; buttons that cannot act are disabled; move buttons are hidden with one row.
    function sync(box) {
        const {min, max} = limits(box);
        const rows = rowsOf(box);
        const prefix = box.getAttribute('data-repeat-name');
        rows.forEach((row, i) => {
            renumber(row, prefix, i);
            const up = row.querySelector('[data-repeat-up]');
            const down = row.querySelector('[data-repeat-down]');
            const remove = row.querySelector('[data-repeat-remove]');
            if (up) { up.disabled = i === 0; up.hidden = rows.length <= 1; }
            if (down) { down.disabled = i === rows.length - 1; down.hidden = rows.length <= 1; }
            if (remove) remove.disabled = rows.length <= min;
        });
        const add = box.querySelector('[data-repeat-add]');
        if (add) add.disabled = max > 0 && rows.length >= max;
    }

    // A change here is a change to the form: tell it (the unsaved guard listens).
    function announceChange(box, doc) {
        const Ev = (doc.defaultView || globalThis).Event;
        box.dispatchEvent(new Ev('change', {bubbles: true}));
    }

    function firstField(row) {
        return row.querySelector('input, select, textarea');
    }

    function add(box, doc) {
        const {max} = limits(box);
        const list = box.querySelector('[data-repeat-rows]');
        if (max > 0 && rowsOf(box).length >= max) return null;
        const template = box.querySelector('[data-repeat-template]');
        if (!template) return null;
        const row = template.content.firstElementChild.cloneNode(true);
        list.appendChild(row);
        reveal(row);
        sync(box);
        showWhen(row);
        const field = firstField(row);
        if (field) field.focus();
        say(box, 'added');
        announceChange(box, doc);
        return row;
    }

    function remove(box, row, doc) {
        const {min} = limits(box);
        const rows = rowsOf(box);
        if (rows.length <= min) return false;
        const at = rows.indexOf(row);
        const neighbour = rows[at + 1] || rows[at - 1] || null;
        row.remove();
        sync(box);
        const target = neighbour && neighbour.querySelector('[data-repeat-remove]');
        (target || box.querySelector('[data-repeat-add]')).focus();
        say(box, 'removed');
        announceChange(box, doc);
        return true;
    }

    function move(box, row, step, doc) {
        const rows = rowsOf(box);
        const at = rows.indexOf(row);
        const to = at + step;
        if (to < 0 || to >= rows.length) return false;
        const list = box.querySelector('[data-repeat-rows]');
        if (step < 0) list.insertBefore(row, rows[to]);
        else list.insertBefore(row, rows[to].nextSibling);
        sync(box);
        const kind = step < 0 ? '[data-repeat-up]' : '[data-repeat-down]';
        const button = row.querySelector(kind);
        if (button && !button.disabled) button.focus();
        say(box, 'moved');
        announceChange(box, doc);
        return true;
    }

    function wireRepeat(box, doc) {
        box.querySelectorAll('[data-repeat-row]').forEach(reveal);
        const addButton = box.querySelector('[data-repeat-add]');
        if (addButton) addButton.removeAttribute('hidden');
        sync(box);
        box.addEventListener('click', (event) => {
            const target = event.target && typeof event.target.closest === 'function' ? event.target : null;
            if (!target) return;
            const button = target.closest('button');
            if (!button || !box.contains(button) || button.disabled) return;
            const row = button.closest('[data-repeat-row]');
            if (button.hasAttribute('data-repeat-add')) add(box, doc);
            else if (row && button.hasAttribute('data-repeat-remove')) remove(box, row, doc);
            else if (row && button.hasAttribute('data-repeat-up')) move(box, row, -1, doc);
            else if (row && button.hasAttribute('data-repeat-down')) move(box, row, 1, doc);
        });
    }

    // ISO dates compare as text. An end before the start is flagged, never silently swapped.
    function checkRange(group) {
        const inputs = group.querySelectorAll('input');
        const start = inputs[0];
        const end = inputs[1];
        if (!start || !end) return true;
        end.min = start.value || '';
        start.max = end.value || '';
        const bad = !!(start.value && end.value && start.value > end.value);
        end.setCustomValidity(bad ? (group.getAttribute('data-invalid-text') || ' ') : '');
        if (bad) end.setAttribute('aria-invalid', 'true'); else end.removeAttribute('aria-invalid');
        return !bad;
    }

    function wireRange(group) {
        group.addEventListener('change', () => checkRange(group));
        checkRange(group);
    }

    // "name" means its box is ticked, "name=value" that its choice has that value,
    // "name=one|two" that it has one of them.
    function holds(form, condition) {
        const [name, value] = condition.split('=');
        const field = form.elements.namedItem(name);
        if (!field) return true;
        return value === undefined ? field.checked === true : value.split('|').includes(field.value);
    }

    // Fields that belong to a choice show only with it.
    function showWhen(root) {
        root.querySelectorAll('[data-shown-when]').forEach((part) => {
            const form = part.closest('form');
            if (!form) return;
            part.hidden = !part.getAttribute('data-shown-when').split(' ').every((c) => holds(form, c));
        });
        markNeeded(root);
    }

    // A box marked as needed while its tests hold. The mark only: the server decides.
    function markNeeded(root) {
        root.querySelectorAll('[data-needed-when]').forEach((part) => {
            const form = part.closest('form');
            if (!form) return;
            const tests = part.getAttribute('data-needed-when').split(' ').filter(Boolean);
            const on = tests.every((c) => holds(form, c));
            const mark = part.querySelector('[data-needed-mark]');
            if (mark) mark.hidden = !on;
            const box = part.querySelector('input, select, textarea');
            if (box) {
                if (on) box.setAttribute('aria-required', 'true'); else box.removeAttribute('aria-required');
            }
        });
    }

    function mount(doc) {
        doc.querySelectorAll('[data-repeat]').forEach((b) => wireRepeat(b, doc));
        doc.querySelectorAll('[data-date-range]').forEach(wireRange);
        showWhen(doc);
        doc.addEventListener('change', (event) => {
            const form = event.target && event.target.form;
            if (form) showWhen(form);
        });
        ['dotmac:panel-loaded', 'htmx:afterSettle'].forEach((name) =>
            doc.addEventListener(name, () => showWhen(doc)));
    }

    return {mount, renumber, sync, add, remove, move, checkRange, wireRepeat, wireRange, rowsOf, limits, holds, showWhen};
}));
