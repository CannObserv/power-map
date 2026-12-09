/* sortable-table.js — client-side sortable headings for a fully rendered table (#895).
 *
 * Design: docs/plans/2026-12-01-person-assignments-sort-filter-design.md.
 * Contract: docs/UI_TABLES.md § Sortable Table Headings. In short:
 *
 *   <p id="S" role="status">…</p>
 *   <table data-sortable data-sort-default="start:asc,end:asc" data-sort-status="S">
 *     <th data-sort-key="start" data-sort-type="text|date|rank">
 *       <button class="th-sort"> label / .th-sort__state / __icon / __priority
 *     <tr data-sort-id="…" data-sort-start="2020-01-01" …>
 *
 * The server renders the default state (admin/macros/sortable.html); this
 * script re-renders the same markup on every change, writes the active state to
 * the table's data-sort-state, and re-applies it whenever the tbody is swapped.
 * The <table> is never swapped, so the state survives create / save / archive.
 *
 * Gestures: click → this column becomes the sole key (the primary key advances
 * asc → desc → default; any other column starts ascending). Shift+click →
 * advance this column in place (new keys append; a key past descending drops).
 * An empty sort restores the default.
 *
 * Values: "" is missing and sorts last in both directions. A date key's
 * "present" sorts after every date. Ties fall through to the default chain,
 * then data-sort-id. Rows without data-sort-id (form row, empty-state and
 * placeholder rows) stay pinned at the top in their existing order.
 *
 * Loaded site-wide from base.html (#237): listeners are document-delegated and
 * tables initialise on DOMContentLoaded and on htmx:load (boosted navigation).
 */
(function () {
  var HINT = 'Shift-click a heading to add it to the sort.';
  var collator = new Intl.Collator(undefined, { sensitivity: 'base', numeric: true });

  function parseState(attr) {
    if (!attr) return [];
    return attr.split(',').map(function (pair) {
      var parts = pair.split(':');
      return [parts[0], parts[1] === 'desc' ? 'desc' : 'asc'];
    });
  }

  function serializeState(state) {
    return state
      .map(function (kd) {
        return kd[0] + ':' + kd[1];
      })
      .join(',');
  }

  function dirOf(state, key) {
    for (var i = 0; i < state.length; i++) if (state[i][0] === key) return state[i][1];
    return null;
  }

  function advance(dir) {
    return dir === null ? 'asc' : dir === 'asc' ? 'desc' : null;
  }

  function nextState(state, key, shift, defaultState) {
    var next;
    if (!shift) {
      var primary = state.length && state[0][0] === key;
      var dir = primary ? advance(state[0][1]) : 'asc';
      next = dir ? [[key, dir]] : [];
    } else {
      var cur = dirOf(state, key);
      var nd = advance(cur);
      if (cur === null) {
        next = state.concat([[key, 'asc']]);
      } else {
        next = [];
        state.forEach(function (kd) {
          if (kd[0] !== key) next.push(kd);
          else if (nd) next.push([key, nd]);
        });
      }
    }
    return next.length ? next : defaultState.slice();
  }

  function compareValues(a, b, type) {
    if (type === 'rank') return Number(a) - Number(b);
    if (type === 'date') {
      if (a === b) return 0;
      if (a === 'present') return 1;
      if (b === 'present') return -1;
      return a < b ? -1 : 1;
    }
    return collator.compare(a, b);
  }

  /** Compare two rows by keys: [[key, dir, type], …]; missing values last both ways. */
  function compareRows(ra, rb, keys) {
    for (var i = 0; i < keys.length; i++) {
      var key = keys[i][0];
      var attr = 'sort' + key.charAt(0).toUpperCase() + key.slice(1);
      var a = ra.dataset[attr] || '';
      var b = rb.dataset[attr] || '';
      if (a === '' || b === '') {
        if (a === b) continue;
        return a === '' ? 1 : -1;
      }
      var c = compareValues(a, b, keys[i][2]);
      if (c) return keys[i][1] === 'desc' ? -c : c;
    }
    var ia = ra.dataset.sortId;
    var ib = rb.dataset.sortId;
    return ia < ib ? -1 : ia > ib ? 1 : 0;
  }

  function typeOf(table, key) {
    var th = table.querySelector('th[data-sort-key="' + key + '"]');
    return (th && th.dataset.sortType) || 'text';
  }

  function stateOf(table) {
    var attr = table.dataset.sortState;
    return parseState(attr === undefined ? table.dataset.sortDefault : attr);
  }

  function applySort(table) {
    var tbody = table.querySelector(':scope > tbody');
    if (!tbody) return;
    var state = stateOf(table);
    var chain = state.concat(
      parseState(table.dataset.sortDefault).filter(function (kd) {
        return dirOf(state, kd[0]) === null;
      }),
    );
    var keys = chain.map(function (kd) {
      return [kd[0], kd[1], typeOf(table, kd[0])];
    });
    var rows = Array.prototype.filter.call(tbody.children, function (r) {
      return r.tagName === 'TR';
    });
    var pinned = rows.filter(function (r) {
      return !r.dataset.sortId;
    });
    var sorted = rows
      .filter(function (r) {
        return r.dataset.sortId;
      })
      .sort(function (a, b) {
        return compareRows(a, b, keys);
      });
    var want = pinned.concat(sorted);
    var same = want.every(function (r, i) {
      return rows[i] === r;
    });
    if (!same)
      want.forEach(function (r) {
        tbody.appendChild(r);
      });
  }

  function setText(el, text) {
    if (el && el.textContent !== text) el.textContent = text;
  }

  function word(dir) {
    return dir === 'asc' ? 'ascending' : 'descending';
  }

  function renderHeader(table) {
    var state = stateOf(table);
    var multi = state.length > 1;
    var labels = {};
    table.querySelectorAll('th[data-sort-key]').forEach(function (th) {
      var key = th.dataset.sortKey;
      var label = th.querySelector('.th-sort__label');
      labels[key] = label ? label.textContent : key;
      var idx = -1;
      state.forEach(function (kd, i) {
        if (kd[0] === key) idx = i;
      });
      var dir = idx >= 0 ? state[idx][1] : null;
      if (idx === 0) th.setAttribute('aria-sort', word(dir));
      else th.removeAttribute('aria-sort');
      setText(
        th.querySelector('.th-sort__state'),
        idx < 0 ? '' : ', sorted ' + word(dir) + (multi ? ', priority ' + (idx + 1) : ''),
      );
      setText(th.querySelector('.th-sort__icon'), idx < 0 ? '⇅' : dir === 'asc' ? '▲' : '▼');
      setText(th.querySelector('.th-sort__priority'), idx >= 0 && multi ? String(idx + 1) : '');
    });
    var status = document.getElementById(table.dataset.sortStatus || '');
    setText(
      status,
      'Sorted by ' +
        state
          .map(function (kd) {
            return labels[kd[0]] + ' (' + word(kd[1]) + ')';
          })
          .join(', then ') +
        '. ' +
        HINT,
    );
  }

  function init(root) {
    var tables = [];
    if (root.matches && root.matches('table[data-sortable]')) tables.push(root);
    if (root.querySelectorAll) {
      root.querySelectorAll('table[data-sortable]').forEach(function (t) {
        tables.push(t);
      });
    }
    tables.forEach(function (table) {
      if (table.dataset.sortState === undefined) {
        table.dataset.sortState = table.dataset.sortDefault || '';
      }
      applySort(table);
    });
  }

  document.addEventListener('click', function (e) {
    var btn = e.target.closest && e.target.closest('th[data-sort-key] > button.th-sort');
    if (!btn) return;
    var table = btn.closest('table[data-sortable]');
    if (!table) return;
    var key = btn.parentElement.dataset.sortKey;
    var next = nextState(stateOf(table), key, e.shiftKey, parseState(table.dataset.sortDefault));
    table.dataset.sortState = serializeState(next);
    renderHeader(table);
    applySort(table);
  });

  document.addEventListener('htmx:afterSwap', function (e) {
    var target = (e.detail && e.detail.target) || e.target;
    if (!target || target.tagName !== 'TBODY' || !target.isConnected) return;
    var table = target.closest('table[data-sortable]');
    if (table) applySort(table);
  });

  document.addEventListener('htmx:load', function (e) {
    init((e.detail && e.detail.elt) || e.target || document);
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () {
      init(document);
    });
  } else {
    init(document);
  }

  window.PowerMapSortableTable = {
    parseState: parseState,
    serializeState: serializeState,
    nextState: nextState,
  };
})();
