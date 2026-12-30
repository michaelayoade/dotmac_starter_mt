// Row selection: the header box ticks every row box of its table, and shows the
// partial state when only some are ticked. Without this script each row box
// still works on its own (the form submits the ticked ids). Listeners sit on
// the document, so rows swapped in later work without being initialised.
(() => {
    const rowsOf = table => Array.from(table.querySelectorAll('input[data-select-row]'));
    const sync = table => {
        const head = table.querySelector('input[data-select-page]');
        if (!head) return;
        const rows = rowsOf(table);
        const ticked = rows.filter(box => box.checked).length;
        head.checked = rows.length > 0 && ticked === rows.length;
        head.indeterminate = ticked > 0 && ticked < rows.length;
    };

    document.addEventListener('change', event => {
        const target = event.target;
        if (!(target instanceof HTMLInputElement)) return;
        const table = target.closest('table');
        if (!table) return;
        if (target.matches('input[data-select-page]')) {
            for (const box of rowsOf(table)) box.checked = target.checked;
            target.indeterminate = false;
        } else if (target.matches('input[data-select-row]')) {
            sync(table);
        }
    });

    for (const table of document.querySelectorAll('table')) sync(table);

    // Keep the current tab in view inside its own scrolling row.
    for (const row of document.querySelectorAll('.dmui-tabs')) {
        const tab = row.querySelector('[aria-current]');
        if (tab) row.scrollLeft = tab.offsetLeft - (row.clientWidth - tab.offsetWidth) / 2;
    }
})();
