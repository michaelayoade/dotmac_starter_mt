// Unsaved-changes guard, opt-in per form (data-unsaved-guard). The browser
// shows its own wording, so none lives here. Nothing is stored.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else {
        root.DotmacUnsavedGuard = api;
        root.document.addEventListener('DOMContentLoaded', () => api.mount(root));
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    const SKIPPED_TYPES = ['hidden', 'password', 'submit', 'button', 'reset', 'image'];

    function counts(field) {
        if (!field || !field.name) return false;
        if (field.disabled || field.hasAttribute('data-unsaved-ignore')) return false;
        return SKIPPED_TYPES.indexOf(String(field.type || '').toLowerCase()) === -1;
    }

    function valueOf(field) {
        const type = String(field.type || '').toLowerCase();
        if (type === 'checkbox' || type === 'radio') return field.checked ? 'on:' + field.value : '';
        if (type === 'file') return field.files && field.files.length ? 'files:' + field.files.length : '';
        if (field.tagName === 'SELECT' && field.multiple) {
            return Array.from(field.options).filter((o) => o.selected).map((o) => o.value).join('\u0001');
        }
        return String(field.value);
    }

    // The form's comparable state: every counted field's name and value, in order.
    function snapshot(form) {
        return Array.from(form.elements).filter(counts).map((f) => f.name + '\u0000' + f.type + '\u0000' + valueOf(f)).join('\u0002');
    }

    // env: {win, doc}. Returns a controller for one form.
    function guard(form, env) {
        const state = {initial: snapshot(form), sending: false, dirty: false};
        const isDirty = () => !state.sending && snapshot(form) !== state.initial;
        const update = () => {
            const now = isDirty();
            if (now !== state.dirty) {
                state.dirty = now;
                env.doc.dispatchEvent(new env.win.CustomEvent('dotmac:unsaved', {detail: {form, dirty: now}}));
            }
        };
        form.addEventListener('input', update);
        form.addEventListener('change', update);
        form.addEventListener('reset', () => { env.win.setTimeout(update, 0); });
        // The form's own save is not leaving. A refused (invalid) submit is not sending.
        form.addEventListener('submit', (event) => {
            if (!event.defaultPrevented) state.sending = true;
            update();
        });
        const onLeave = (event) => {
            if (!isDirty()) return;
            event.preventDefault();
            event.returnValue = '';
            return '';
        };
        env.win.addEventListener('beforeunload', onLeave);
        // Saved in place (the page stays): take the current values as the new baseline.
        const markSaved = () => { state.initial = snapshot(form); state.sending = false; update(); };
        return {isDirty, markSaved, onLeave, state};
    }

    function mount(win) {
        const doc = win.document;
        const guards = Array.from(doc.querySelectorAll('form[data-unsaved-guard]')).map((f) => guard(f, {win, doc}));
        doc.addEventListener('dotmac:saved', () => guards.forEach((g) => g.markSaved()));
        return guards;
    }

    return {mount, guard, snapshot, counts, valueOf};
}));
