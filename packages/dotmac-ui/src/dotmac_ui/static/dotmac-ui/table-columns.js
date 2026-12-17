/* dotmac-ui table column picker. The host owns the approved field catalog. */
(function (root) {
  'use strict';

  var DEFAULT_COLUMNS = 5;
  var KEY_PREFIX = 'dmui.table.v1:';
  var FIELD_KEY = /^[a-z0-9][a-z0-9_-]{0,119}$/;

  function business(columns) {
    return columns.filter(function (column) { return !column.kind; });
  }

  function resolveSelection(columns, saved) {
    var available = business(Array.isArray(columns) ? columns : []);
    if (!available.length) return [];
    if (Array.isArray(saved)) {
      var keys = available.map(function (column) { return column.key; });
      var chosen = saved.filter(function (key, index) {
        return keys.indexOf(key) !== -1 && saved.indexOf(key) === index;
      });
      if (chosen.length) return chosen;
    }
    var defaults = available.filter(function (column) { return column.defaultVisible; })
      .slice(0, DEFAULT_COLUMNS).map(function (column) { return column.key; });
    available.forEach(function (column) {
      if (defaults.length < DEFAULT_COLUMNS && defaults.indexOf(column.key) === -1) {
        defaults.push(column.key);
      }
    });
    return defaults;
  }

  function displayKeys(columns, selection) {
    return columns.filter(function (column) { return column.kind === 'selection'; })
      .map(function (column) { return column.key; })
      .concat(selection)
      .concat(columns.filter(function (column) { return column.kind === 'actions'; })
        .map(function (column) { return column.key; }));
  }

  function catalogFor(picker, table) {
    var columns;
    try { columns = JSON.parse(picker.getAttribute('data-dmui-columns')); }
    catch (_error) { return null; }
    if (!Array.isArray(columns) || !columns.length) return null;
    var seen = Object.create(null);
    var headers = table.tHead && table.tHead.rows[0] && table.tHead.rows[0].cells;
    if (!headers || headers.length !== columns.length) return null;
    for (var i = 0; i < columns.length; i += 1) {
      var column = columns[i];
      if (!column || typeof column.key !== 'string' || !FIELD_KEY.test(column.key) ||
        typeof column.label !== 'string' || !column.label || seen[column.key] ||
        (column.kind && column.kind !== 'selection' && column.kind !== 'actions') ||
        headers[i].getAttribute('data-dmui-column') !== column.key) return null;
      seen[column.key] = true;
    }
    for (var j = 0; j < table.rows.length; j += 1) {
      var row = table.rows[j];
      if (row.cells.length !== columns.length &&
        !(row.cells.length === 1 && ((columns.length > 1 && row.cells[0].colSpan === columns.length) ||
          row.cells[0].hasAttribute('data-dmui-full-span')))) return null;
    }
    return columns;
  }

  function storageKey(tableId) {
    var scope = document.body.getAttribute('data-dmui-table-scope') || 'browser';
    return KEY_PREFIX + scope + ':' + tableId;
  }

  function readSaved(key) {
    try {
      var value = root.localStorage.getItem(key);
      return value === null ? null : JSON.parse(value);
    } catch (_error) { return null; }
  }

  function save(key, selection) {
    try { root.localStorage.setItem(key, JSON.stringify(selection)); }
    catch (_error) { /* Storage may be disabled; the current view still works. */ }
  }

  function apply(table, columns, selection) {
    var visible = displayKeys(columns, selection);
    var selected = new Set(visible);
    Array.prototype.forEach.call(table.rows, function (row) {
      if (row.cells.length === 1 &&
        (row.cells[0].hasAttribute('data-dmui-full-span') ||
          (columns.length > 1 && row.cells[0].colSpan === columns.length))) {
        row.cells[0].setAttribute('data-dmui-full-span', '');
        row.cells[0].colSpan = visible.length;
        return;
      }
      if (!row._dmuiCells) {
        row._dmuiCells = Object.create(null);
        columns.forEach(function (column, index) {
          row._dmuiCells[column.key] = row.cells[index];
        });
      }
      columns.forEach(function (column) {
        row._dmuiCells[column.key].hidden = !selected.has(column.key);
      });
      visible.forEach(function (key) { row.appendChild(row._dmuiCells[key]); });
      columns.forEach(function (column) {
        if (!selected.has(column.key)) row.appendChild(row._dmuiCells[column.key]);
      });
    });
    table.classList.toggle('dmui-table--wide', selection.length > DEFAULT_COLUMNS);
    table.classList.add('dmui-table');
  }

  function initPicker(picker) {
    var tableId = picker.getAttribute('data-dmui-table-picker');
    var table = Array.prototype.find.call(document.querySelectorAll('table[data-dmui-table]'),
      function (candidate) { return candidate.getAttribute('data-dmui-table') === tableId; });
    if (!table) return;
    if (picker._dmuiTable === table) {
      apply(table, picker._dmuiColumns, picker._dmuiSelection);
      return;
    }
    var columns = catalogFor(picker, table);
    if (!columns || !business(columns).length) return;
    if (picker.hasAttribute('data-dmui-ready')) {
      var fresh = picker.cloneNode(true);
      fresh.removeAttribute('data-dmui-ready');
      fresh.querySelector('[data-dmui-table-picker-list]').textContent = '';
      fresh.querySelector('[data-dmui-table-status]').textContent = '';
      picker.parentNode.replaceChild(fresh, picker);
      picker = fresh;
    }

    var scroller = table.parentElement;
    if (!scroller.classList.contains('dmui-table-scroll')) {
      scroller = document.createElement('div');
      scroller.className = 'dmui-table-scroll';
      table.parentNode.insertBefore(scroller, table);
      scroller.appendChild(table);
    }

    var key = storageKey(tableId);
    var stored = readSaved(key);
    var selection = resolveSelection(columns, stored);
    var revision = 0;
    var prefix = document.body.getAttribute('data-dmui-table-preferences-prefix') || '';
    var remoteUrl = prefix.charAt(0) === '/' && prefix.charAt(1) !== '/' &&
      prefix.indexOf('://') === -1 ? prefix + encodeURIComponent(tableId) : '';
    var list = picker.querySelector('[data-dmui-table-picker-list]');
    var status = picker.querySelector('[data-dmui-table-status]');
    var writeQueue = Promise.resolve();

    function saveRemote(ticket) {
      if (!remoteUrl) return;
      var snapshot = selection.slice();
      writeQueue = writeQueue.then(function () {
        return root.fetch(remoteUrl, {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ visible_columns: snapshot })
        });
      }).then(function (response) {
        if (!response.ok) throw new Error('Preference save failed');
      }).catch(function () {
        if (ticket === revision) status.textContent = 'Saved on this device; sync failed.';
      });
    }

    function persist() {
      revision += 1;
      picker._dmuiSelection = selection.slice();
      apply(table, columns, selection);
      save(key, selection);
      saveRemote(revision);
    }

    function renderOptions() {
      var fields = business(columns);
      var order = selection.concat(fields.map(function (column) { return column.key; })
        .filter(function (field) { return selection.indexOf(field) === -1; }));
      var oldOrder = Array.prototype.map.call(list.children, function (item) {
        return item.getAttribute('data-dmui-field');
      });
      if (oldOrder.length === order.length) order = oldOrder;
      list.textContent = '';
      order.forEach(function (field, index) {
        var column = fields.filter(function (item) { return item.key === field; })[0];
        var option = document.createElement('div');
        option.className = 'dmui-table-column-picker__option';
        option.setAttribute('data-dmui-field', field);
        var label = document.createElement('label');
        var checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.value = field;
        checkbox.checked = selection.indexOf(field) !== -1;
        checkbox.className = 'dmui-table-column-picker__checkbox';
        var name = document.createElement('span');
        name.className = 'dmui-table-column-picker__name';
        name.textContent = column.label;
        label.appendChild(checkbox);
        label.appendChild(name);
        option.appendChild(label);
        ['up', 'down'].forEach(function (direction) {
          var button = document.createElement('button');
          button.type = 'button';
          button.className = 'dmui-table-column-picker__move';
          button.setAttribute('data-dmui-move', direction);
          button.setAttribute('aria-label', 'Move ' + column.label + ' ' + direction);
          button.textContent = direction === 'up' ? '↑' : '↓';
          button.disabled = direction === 'up' ? index === 0 : index === order.length - 1;
          option.appendChild(button);
        });
        list.appendChild(option);
      });
    }

    function selectedInList() {
      return Array.prototype.filter.call(list.querySelectorAll('input[type="checkbox"]'),
        function (box) { return box.checked; })
        .map(function (box) { return box.value; });
    }

    picker.addEventListener('change', function (event) {
      if (!event.target.matches('input[type="checkbox"]')) return;
      var chosen = selectedInList();
      if (!chosen.length) {
        event.target.checked = true;
        status.textContent = 'Keep at least one field visible.';
        return;
      }
      selection = resolveSelection(columns, chosen);
      status.textContent = '';
      persist();
      renderOptions();
    });

    picker.addEventListener('click', function (event) {
      var button = event.target.closest('[data-dmui-move]');
      if (!button || !list.contains(button)) return;
      var option = button.parentElement;
      var sibling = button.getAttribute('data-dmui-move') === 'up' ?
        option.previousElementSibling : option.nextElementSibling;
      if (!sibling) return;
      if (button.getAttribute('data-dmui-move') === 'up') list.insertBefore(option, sibling);
      else list.insertBefore(sibling, option);
      selection = resolveSelection(columns, selectedInList());
      persist();
      renderOptions();
      var moved = Array.prototype.find.call(list.querySelectorAll('[data-dmui-field]'),
        function (item) { return item.getAttribute('data-dmui-field') === option.getAttribute('data-dmui-field'); });
      if (moved) {
        var focusTarget = moved.querySelector('[data-dmui-move="' + button.getAttribute('data-dmui-move') + '"]');
        if (focusTarget.disabled) focusTarget = moved.querySelector('input[type="checkbox"]');
        focusTarget.focus();
      }
      status.textContent = 'Field order updated.';
    });

    picker.querySelector('[data-dmui-table-reset]').addEventListener('click', function () {
      selection = resolveSelection(columns, null);
      list.textContent = '';
      renderOptions();
      status.textContent = 'Default fields restored.';
      persist();
    });

    renderOptions();
    apply(table, columns, selection);
    picker._dmuiTable = table;
    picker._dmuiColumns = columns;
    picker._dmuiSelection = selection.slice();
    picker.setAttribute('data-dmui-ready', '');
    if (remoteUrl) {
      root.fetch(remoteUrl, { credentials: 'same-origin' })
        .then(function (response) {
          if (!response.ok) throw new Error('Preference read failed');
          return response.json();
        }).then(function (payload) {
          if (revision !== 0) return;
          if (payload && Array.isArray(payload.visible_columns)) {
            selection = resolveSelection(columns, payload.visible_columns);
            picker._dmuiSelection = selection.slice();
            list.textContent = '';
            renderOptions();
            apply(table, columns, selection);
            save(key, selection);
          } else if (Array.isArray(stored)) saveRemote(revision);
        }).catch(function () { /* Browser-local choice remains available. */ });
    }
  }

  function initAll() {
    document.querySelectorAll('[data-dmui-table-picker]').forEach(initPicker);
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { resolveSelection: resolveSelection, displayKeys: displayKeys, apply: apply };
  }
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initAll);
    else initAll();
    document.addEventListener('htmx:afterSwap', initAll);
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);
