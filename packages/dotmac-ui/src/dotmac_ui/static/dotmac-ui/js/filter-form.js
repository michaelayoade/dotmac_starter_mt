// Submits a filter form when a control changes. The attributes sit on the form
// (data-submit-on-change, data-submit-on-typeahead). Listeners are on the
// document, so forms swapped in by HTMX work without being initialised.
(() => {
    const CHANGING = 'select, input[type=date], input[type=checkbox]';

    document.addEventListener('change', event => {
        const form = event.target.closest?.('form[data-submit-on-change]');
        if (form && event.target.matches(CHANGING)) form.requestSubmit();
    });

    for (const name of ['typeahead:selected', 'typeahead:cleared']) {
        document.addEventListener(name, event => {
            const form = event.target.closest?.('form[data-submit-on-typeahead]');
            if (form) form.requestSubmit();
        });
    }
})();
