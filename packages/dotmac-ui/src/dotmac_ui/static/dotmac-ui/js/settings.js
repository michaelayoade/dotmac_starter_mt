// Settings parts: a typed colour kept in step with the picker, a chosen image
// checked for size before it is sent, and a filter box over a long choice.
// Everything works without this file: the picker posts its own value, the
// server checks the file, and the choice is a plain select. Words come from the
// markup (data attributes); none live here.
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    else {
        root.DotmacSettings = api;
        root.document.addEventListener('DOMContentLoaded', () => api.mount(root.document));
    }
}(typeof window !== 'undefined' ? window : globalThis, function () {
    const HEX = /^#[0-9a-fA-F]{6}$/;

    function wireColor(field) {
        const picker = field.querySelector('input[type="color"]');
        const text = field.querySelector('[data-color-text]');
        if (!picker || !text) return;
        text.hidden = false;
        text.value = picker.value;
        picker.addEventListener('input', () => { text.value = picker.value; });
        text.addEventListener('input', () => {
            if (HEX.test(text.value)) picker.value = text.value.toLowerCase();
            text.setAttribute('aria-invalid', HEX.test(text.value) ? 'false' : 'true');
        });
    }

    // A file over the limit is refused before the upload; the server still decides.
    function wireImage(field) {
        const input = field.querySelector('[data-image-input]');
        const message = field.querySelector('[data-image-error]');
        const max = Number(field.getAttribute('data-max-bytes') || 0);
        if (!input || !message) return;
        const label = field.querySelector('[data-image-name]');
        input.addEventListener('change', () => {
            const file = input.files && input.files[0];
            if (label) label.textContent = file ? file.name : (label.getAttribute('data-none') || '');
            const tooBig = Boolean(file && max > 0 && file.size > max);
            message.hidden = !tooBig;
            message.textContent = tooBig ? (field.getAttribute('data-too-large') || '') : '';
            if (tooBig) { input.value = ''; input.setAttribute('aria-invalid', 'true'); }
            else input.removeAttribute('aria-invalid');
        });
    }

    // One control: type to narrow, pick, done. The select stays the posted field
    // and is only hidden; without script it is the plain select.
    function wireChoice(field) {
        const filter = field.querySelector('[data-choice-filter]');
        const select = field.querySelector('select');
        if (!filter || !select) return;
        const options = Array.from(select.options);
        const current = () => options.find((option) => option.value === select.value);
        const show = () => { const chosen = current(); filter.value = chosen ? chosen.text : ''; };
        const match = () => {
            const typed = filter.value.trim().toLowerCase();
            const found = options.find((option) => option.text.trim().toLowerCase() === typed);
            if (found) { select.value = found.value; filter.removeAttribute('aria-invalid'); }
            return Boolean(found);
        };
        show();
        filter.hidden = false;
        select.hidden = true;
        const label = field.querySelector('label');
        if (label && filter.id) label.setAttribute('for', filter.id);
        filter.addEventListener('input', match);
        filter.addEventListener('change', () => { if (!match()) show(); });
    }

    // Where the jump menu shows (below 48rem) the list of groups starts closed and the
    // summary names the open page; wider, it stays open.
    function wireNav(nav, win) {
        const narrow = !!(win && typeof win.matchMedia === 'function' && win.matchMedia('(max-width: 47.999rem)').matches);
        if (narrow && nav.hasAttribute('open')) nav.removeAttribute('open');
        return narrow;
    }

    function mount(doc) {
        doc.querySelectorAll('[data-settings-nav]').forEach((nav) => wireNav(nav, doc.defaultView));
        doc.querySelectorAll('[data-color-field]').forEach(wireColor);
        doc.querySelectorAll('[data-image-field]').forEach(wireImage);
        doc.querySelectorAll('[data-choice-field]').forEach(wireChoice);
    }

    return {mount, wireColor, wireImage, wireChoice, wireNav};
}));
