/* dotmac-ui table column picker. No framework or host API dependency. */
(function (root) {
  'use strict';

  var DEFAULT_DATA_COLUMNS = 5;
  var KEY_PREFIX = 'dmui.table.v1:';

  function resolveSelection(columns, saved) {
    var available = Array.isArray(columns) ? columns : [];
    if (!available.length) return [];
    var requested = Array.isArray(saved) ? saved : null;
    var selected = [];
    var defaultCount = 0;

    available.forEach(function (column) {
      if (column.locked) {
        selected.push(column.key);
      } else if (requested === null && defaultCount < DEFAULT_DATA_COLUMNS) {
        selected.push(column.key);
        defaultCount += 1;
      } else if (requested !== null && requested.indexOf(column.key) !== -1) {
        selected.push(column.key);
      }
    });
    if (requested !== null && selected.every(function (key) {
      return available.some(function (column) { return column.key === key && column.locked; });
    })) {
      return resolveSelection(available, null);
    }
    return selected;
  }

  function columnsFor(table) {
    var row = table.tHead && table.tHead.rows[0];
    if (!row) return [];
    var seen = Object.create(null);
    return Array.prototype.map.call(row.cells, function (header, index) {
      var label = (header.getAttribute('data-dmui-label') || header.textContent || '').trim();
      var base = header.getAttribute('data-dmui-column') ||
        label.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') ||
        'column-' + (index + 1);
      seen[base] = (seen[base] || 0) + 1;
      return {
        key: seen[base] === 1 ? base : base + '-' + seen[base],
        label: label || 'Actions',
        locked: header.hasAttribute('data-dmui-fixed') ||
          /^(actions?|manage|set)$/i.test(label) || label === ''
      };
    });
  }

  function storageKey(tableId) {
    var scope = document.body.getAttribute('data-dmui-table-scope') || 'browser';
    return KEY_PREFIX + scope + ':' + tableId;
  }

  function readSaved(key) {
    try {
      var value = root.localStorage.getItem(key);
      return value === null ? null : JSON.parse(value);
    } catch (_error) {
      return null;
    }
  }

  function save(key, selection) {
    try { root.localStorage.setItem(key, JSON.stringify(selection)); }
    catch (_error) { /* Storage may be disabled; the current view still works. */ }
  }

  function apply(table, columns, selection) {
    var selected = new Set(selection);
    Array.prototype.forEach.call(table.rows, function (row) {
      if (row.cells.length === columns.length) {
        Array.prototype.forEach.call(row.cells, function (cell, index) {
          cell.hidden = !selected.has(columns[index].key);
        });
      } else if (row.cells.length === 1 &&
        (row.cells[0].colSpan === columns.length ||
          row.cells[0].hasAttribute('data-dmui-full-span'))) {
        row.cells[0].setAttribute('data-dmui-full-span', '');
        row.cells[0].colSpan = selection.length;
      }
    });
    var dataCount = columns.filter(function (column) {
      return !column.locked && selected.has(column.key);
    }).length;
    table.classList.toggle('dmui-table--wide', dataCount > DEFAULT_DATA_COLUMNS);
    table.classList.add('dmui-table');
  }

  function initPicker(picker) {
    if (picker.hasAttribute('data-dmui-ready')) return;
    var tableId = picker.getAttribute('data-dmui-table-picker');
    var tables = document.querySelectorAll('table[data-dmui-table]');
    var table = Array.prototype.find.call(tables, function (candidate) {
      return candidate.getAttribute('data-dmui-table') === tableId;
    });
    if (!table) return;
    var columns = columnsFor(table);
    if (!columns.length) return;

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
    columns.forEach(function (column) {
      var option = document.createElement('label');
      option.className = 'dmui-table-column-picker__option';
      var checkbox = document.createElement('input');
      checkbox.className = 'dmui-table-column-picker__checkbox';
      checkbox.type = 'checkbox';
      checkbox.value = column.key;
      checkbox.checked = selection.indexOf(column.key) !== -1;
      checkbox.disabled = column.locked;
      var name = document.createElement('span');
      name.className = 'dmui-table-column-picker__name';
      name.textContent = column.label;
      option.appendChild(checkbox);
      option.appendChild(name);
      list.appendChild(option);
    });

    function updateBoxes() {
      Array.prototype.forEach.call(list.querySelectorAll('input[type="checkbox"]'), function (box) {
        box.checked = selection.indexOf(box.value) !== -1;
      });
    }

    function saveRemote(ticket) {
      if (!remoteUrl) return;
      root.fetch(remoteUrl, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ visible_columns: selection })
      }).then(function (response) {
        if (!response.ok) throw new Error('Preference save failed');
      }).catch(function () {
        if (ticket === revision) status.textContent = 'Saved on this device; sync failed.';
      });
    }

    picker.addEventListener('change', function (event) {
      var input = event.target;
      if (!input.matches('input[type="checkbox"]')) return;
      var chosen = Array.prototype.filter.call(
        list.querySelectorAll('input[type="checkbox"]'),
        function (box) { return box.checked; }
      ).map(function (box) { return box.value; });
      if (!chosen.some(function (value) {
        return columns.some(function (column) { return column.key === value && !column.locked; });
      })) {
        input.checked = true;
        status.textContent = 'Keep at least one data column visible.';
        return;
      }
      var next = resolveSelection(columns, chosen);
      status.textContent = '';
      selection = next;
      revision += 1;
      apply(table, columns, selection);
      save(key, selection);
      saveRemote(revision);
    });

    picker.querySelector('[data-dmui-table-reset]').addEventListener('click', function () {
      selection = resolveSelection(columns, null);
      revision += 1;
      updateBoxes();
      status.textContent = 'Default columns restored.';
      apply(table, columns, selection);
      save(key, selection);
      saveRemote(revision);
    });

    apply(table, columns, selection);
    picker.setAttribute('data-dmui-ready', '');
    if (remoteUrl) {
      root.fetch(remoteUrl, { credentials: 'same-origin' })
        .then(function (response) {
          if (!response.ok) throw new Error('Preference read failed');
          return response.json();
        })
        .then(function (payload) {
          if (revision !== 0) return;
          if (payload && Array.isArray(payload.visible_columns)) {
            selection = resolveSelection(columns, payload.visible_columns);
            updateBoxes();
            apply(table, columns, selection);
            save(key, selection);
          } else if (Array.isArray(stored)) {
            saveRemote(revision);
          }
        })
        .catch(function () { /* Browser-local choice remains available. */ });
    }
  }

  function initAll() {
    document.querySelectorAll('[data-dmui-table-picker]').forEach(initPicker);
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { resolveSelection: resolveSelection };
  }
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', initAll);
    } else {
      initAll();
    }
    document.addEventListener('htmx:afterSwap', initAll);
  }
})(typeof globalThis !== 'undefined' ? globalThis : this);
