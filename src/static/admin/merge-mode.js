/**
 * merge-mode.js — shared list-merge factory (#250).
 *
 * Extracted from people-merge.js (#249) so the People and Orgs list-merge
 * flows share one implementation instead of forking a near-identical copy per
 * entity. The Roles *list* merge (#251) also consumes it via roles-merge.js,
 * supplying the optional `canMerge` / `groupAttr` config to gate the
 * two-selection enable point on a same-org predicate. `role-merge.js` (the
 * org-detail roles table) uses the older #237 init-per-table lifecycle and is
 * intentionally NOT migrated here.
 *
 * `window.createMergeMode(config)` wires merge mode for one list table:
 *   - toggle button, checkbox selection, sticky "Keep A / Keep B" action bar.
 *
 * Boost-safe by construction (same rationale as #249): the admin shell is
 * `hx-boost="true"`, and hx-boost strips <head> from boosted responses, so a
 * script bound to specific elements at eval time would be an inert no-op when
 * the list is reached by clicking the sidebar. Therefore every consumer:
 *   - resolves element refs lazily (re-getElementById on each use),
 *   - registers listeners once at the document level via delegation, and
 *   - keeps merge-mode state in closure scope, re-applied after swaps.
 *
 * The selection lasts until the merge succeeds, the curator cancels, or they leave
 * the list (#1128). Each refresh of the list pins the selected rows at its top.
 *
 * config:
 *   tableId        table element id (e.g. 'people-table')
 *   btnId          toggle button id
 *   btnWrapId      wrapper span id (carries the disabled cursor/title)
 *   barId          action-bar id
 *   listRegionId   the hx swap region id; a partial swap of it PRESERVES merge
 *                  mode and its selection (#1128)
 *   statusId       the list's status line (#971): says, after a refresh, which rows are
 *                  still selected
 *   rowAttr        per-row id attribute (e.g. 'data-org-id'): counts the rows, and
 *                  finds a pinned row's twin in the results
 *   nounPlural     entity noun for labels (e.g. 'organizations')
 *   buildPreviewUrl (winnerId, loserId, winnerEntry, loserEntry) => GET url of the
 *                  merge-preview modal (#255). The Keep buttons hx-get this into the
 *                  modal portal; the modal form drives the merge POST. The two
 *                  entries carry {id, title, group} so an org-scoped merge (Roles,
 *                  #251) can read the shared org from entry.group.
 *   previewTarget  OPTIONAL hx-target selector for the modal (default
 *                  '#merge-modal-portal').
 *   untitledLabel  fallback row label when data-title is absent ('(unnamed)')
 *   groupAttr      OPTIONAL dataset key (camelCase, e.g. 'orgId' for
 *                  data-org-id) captured per row into entry.group, for use by
 *                  canMerge / buildMergeUrl. Omit when merge isn't group-scoped.
 *   canMerge       OPTIONAL (entryA, entryB) => bool gating the two-selected
 *                  enable point. When it returns false the Keep buttons stay
 *                  disabled and `cannotMergeLabel` is shown. The Roles list
 *                  (#251) uses a == on entry.group (same org). Defaults to
 *                  always-mergeable (People / Orgs).
 *   cannotMergeLabel OPTIONAL bar label shown when canMerge fails.
 */
(function () {
  function createMergeMode(config) {
    var tableId = config.tableId;
    var btnId = config.btnId;
    var btnWrapId = config.btnWrapId;
    var barId = config.barId;
    var listRegionId = config.listRegionId;
    var statusId = config.statusId;
    var rowAttr = config.rowAttr;
    var nounPlural = config.nounPlural;
    var buildPreviewUrl = config.buildPreviewUrl;
    var previewTarget = config.previewTarget || '#merge-modal-portal';
    var untitled = config.untitledLabel || '(unnamed)';
    var groupAttr = config.groupAttr; // dataset key, e.g. 'orgId'; optional
    var canMerge = config.canMerge; // (a, b) => bool; optional
    var cannotMergeLabel = config.cannotMergeLabel;

    var listRegionSelector = '#' + listRegionId;
    var rowSelector = 'tbody tr[' + rowAttr + ']';

    // Lazy resolvers — never cache; every target lives inside the
    // boost-swappable <body> / list region.
    function getMergeBtn() {
      return document.getElementById(btnId);
    }
    function getMergeBtnWrap() {
      return document.getElementById(btnWrapId);
    }
    function getTable() {
      return document.getElementById(tableId);
    }
    function getMergeBar() {
      return document.getElementById(barId);
    }

    // Closure-scope state — persists across region swaps.
    var inMergeMode = false;
    var checked = []; // ordered list of {id, title, row, group?}; row is a copy to pin

    function setMergeColVisibility(visible) {
      var t = getTable();
      if (!t) return;
      t.querySelectorAll('.merge-col').forEach(function (col) {
        col.style.display = visible ? '' : 'none';
      });
    }

    function setPaginationVisibility(visible) {
      // No-op if pagination is absent (short lists hide it server-side).
      document.querySelectorAll('.pagination--sticky').forEach(function (el) {
        el.style.display = visible ? '' : 'none';
      });
    }

    // Name the pinned rows in the list's status line, or take them out of it. In the
    // swap's own task, so a screen reader hears the count and this as one message (#1128).
    function setStatusNote(entries) {
      var line = document.getElementById(statusId);
      if (!line) return;
      line.querySelectorAll('.merge-status').forEach(function (note) {
        note.remove();
      });
      if (entries.length === 0) return;
      var titles = entries.map(function (c) {
        return '"' + c.title + '"';
      });
      var note = document.createElement('span');
      note.className = 'merge-status';
      note.textContent = ' Still selected to merge: ' + titles.join(' and ') + '.';
      line.appendChild(note);
    }

    function unpinRows() {
      setStatusNote([]);
      var t = getTable();
      if (!t) return;
      t.querySelectorAll('.merge-pinned').forEach(function (body) {
        body.remove();
      });
      t.querySelectorAll(rowSelector + '[hidden]').forEach(function (row) {
        row.hidden = false;
      });
    }

    // Put the selected rows in their own <tbody> above the results (#1128). A result
    // that is also pinned is hidden, not removed, so unpinRows can bring it back.
    function pinSelectedRows() {
      unpinRows();
      var t = getTable();
      if (!t || checked.length === 0) return;

      var ids = checked.map(function (c) {
        return c.id;
      });
      t.querySelectorAll(rowSelector).forEach(function (row) {
        if (ids.indexOf(row.getAttribute(rowAttr)) !== -1) row.hidden = true;
      });

      var heading = document.createElement('th');
      heading.scope = 'rowgroup';
      heading.colSpan = t.querySelectorAll('thead th').length;
      heading.textContent = 'Selected to merge';
      var headingRow = document.createElement('tr');
      headingRow.appendChild(heading);
      var body = document.createElement('tbody');
      body.className = 'merge-pinned';
      body.appendChild(headingRow);
      checked.forEach(function (c) {
        body.appendChild(c.row.cloneNode(true));
      });
      t.insertBefore(body, t.querySelector('tbody'));
      setStatusNote(checked);
      // The copies' links need the shell's hx-boost.
      if (typeof htmx !== 'undefined') htmx.process(body);
    }

    // Re-apply the current merge-mode state to whatever list is mounted. Safe
    // no-op when this list isn't on the page (other admin pages).
    function applyMergeModeState() {
      var t = getTable();
      if (!t) return;
      var btn = getMergeBtn();
      if (inMergeMode) {
        t.dataset.mergeMode = 'true';
        if (btn) {
          btn.textContent = 'Cancel merge';
          btn.classList.remove('btn--secondary');
          btn.classList.add('btn--ghost');
        }
        setMergeColVisibility(true);
        setPaginationVisibility(false);
      } else {
        unpinRows();
        delete t.dataset.mergeMode;
        if (btn) {
          btn.textContent = 'Merge';
          btn.classList.remove('btn--ghost');
          btn.classList.add('btn--secondary');
        }
        setMergeColVisibility(false);
        setPaginationVisibility(true);
      }
      updateBar();
      updateCheckboxes();
      syncMergeBtn();
    }

    function enterMergeMode() {
      inMergeMode = true;
      checked = [];
      applyMergeModeState();
    }

    function exitMergeMode() {
      inMergeMode = false;
      checked = [];
      applyMergeModeState();
    }

    function toggleMergeMode() {
      if (inMergeMode) {
        exitMergeMode();
      } else {
        enterMergeMode();
      }
    }

    function updateCheckboxes() {
      var t = getTable();
      if (!t) return;
      var cbs = t.querySelectorAll('input[name="merge-select"]');
      var checkedIds = checked.map(function (c) {
        return c.id;
      });
      var atMax = checked.length >= 2;
      cbs.forEach(function (cb) {
        var isChecked = checkedIds.indexOf(cb.value) !== -1;
        cb.checked = isChecked;
        cb.disabled = atMax && !isChecked;
      });
    }

    function updateBar() {
      var bar = getMergeBar();
      if (!bar) return;
      if (!inMergeMode) {
        bar.style.display = 'none';
        return;
      }

      bar.style.display = 'flex';

      var label = bar.querySelector('.merge-bar__label');
      var btnA = bar.querySelector('.merge-bar__keep-a');
      var btnB = bar.querySelector('.merge-bar__keep-b');

      if (checked.length === 0) {
        if (label) label.textContent = 'Select 2 ' + nounPlural + ' to merge:';
        disableKeepBtn(btnA);
        disableKeepBtn(btnB);
        return;
      }

      if (checked.length === 1) {
        var a = checked[0];
        if (label) label.textContent = 'Select 1 more:';
        disableKeepBtn(btnA);
        disableKeepBtn(btnB);
        // The already-picked side shows what's selected rather than the bare '—'.
        if (btnA) btnA.textContent = 'Selected: "' + a.title + '"';
        return;
      }

      // Two selected.
      var rowA = checked[0];
      var rowB = checked[1];

      // Same-org predicate (#251): role merge is org-scoped, so an org-mismatched
      // pair can't be merged. Show the hint and leave both Keep buttons disabled
      // (no hx-post wired) rather than letting a doomed POST 409 server-side.
      if (canMerge && !canMerge(rowA, rowB)) {
        if (label) label.textContent = cannotMergeLabel || 'These cannot be merged.';
        disableKeepBtn(btnA);
        disableKeepBtn(btnB);
        return;
      }

      if (label) label.textContent = 'Merge ' + nounPlural + ':';

      // #255: open the rich preview/confirm modal instead of a bare hx-confirm +
      // direct POST. The Keep button GETs the entity's merge-preview into the
      // shared modal portal; the modal form drives the actual merge POST (and,
      // for the list flow, swaps this list region back in on success).
      if (btnA) {
        btnA.textContent = 'Keep "' + rowA.title + '"';
        btnA.disabled = false;
        btnA.setAttribute('hx-get', buildPreviewUrl(rowA.id, rowB.id, rowA, rowB));
        btnA.setAttribute('hx-target', previewTarget);
        btnA.setAttribute('hx-swap', 'innerHTML');
      }
      if (btnB) {
        btnB.textContent = 'Keep "' + rowB.title + '"';
        btnB.disabled = false;
        btnB.setAttribute('hx-get', buildPreviewUrl(rowB.id, rowA.id, rowB, rowA));
        btnB.setAttribute('hx-target', previewTarget);
        btnB.setAttribute('hx-swap', 'innerHTML');
      }

      if (typeof htmx !== 'undefined') {
        if (btnA) htmx.process(btnA);
        if (btnB) htmx.process(btnB);
      }
    }

    // Reset a Keep button to its inert disabled state (used by the 0/1-selection
    // branches and the canMerge-blocked two-selection branch).
    function disableKeepBtn(btn) {
      if (!btn) return;
      btn.textContent = '—';
      btn.disabled = true;
      btn.removeAttribute('hx-get');
      btn.removeAttribute('hx-post');
      btn.removeAttribute('hx-confirm');
    }

    function onCheckboxChange(e) {
      var cb = e.target;
      if (!cb || !cb.matches) return;
      // Document-level delegation — match only checkboxes inside this table.
      if (!cb.matches('#' + tableId + ' input[name="merge-select"]')) return;

      var rowId = cb.value;
      var row = cb.closest('tr');
      var title = row.dataset.title || untitled;

      if (cb.checked) {
        var entry = { id: rowId, title: title, row: row.cloneNode(true) };
        // group key for an org-scoped merge (#251); undefined when groupAttr unset.
        if (groupAttr) entry.group = row.dataset[groupAttr];
        checked.push(entry);
      } else {
        checked = checked.filter(function (c) {
          return c.id !== rowId;
        });
      }

      updateCheckboxes();
      updateBar();
    }

    function syncMergeBtn() {
      var btn = getMergeBtn();
      if (!btn) return;
      var t = getTable();
      var rows = t ? t.querySelectorAll(rowSelector) : [];
      // In merge mode the button cancels, whatever a search returned (#1128).
      var enabled = inMergeMode || rows.length >= 2;
      btn.disabled = !enabled;
      var wrap = getMergeBtnWrap();
      if (wrap) {
        wrap.style.cursor = enabled ? '' : 'not-allowed';
        if (enabled) {
          wrap.removeAttribute('title');
        } else {
          wrap.title = 'At least 2 ' + nounPlural + ' required to merge';
        }
      }
    }

    // A new copy of the list: a region swap (search / filter / page size / post-merge
    // refresh), or the whole page again ("Show all"). Both keep mode and selection.
    function onListRefresh() {
      if (inMergeMode) pinSelectedRows();
      applyMergeModeState();
    }

    function inListRegion(el) {
      return !!el && (el.id === listRegionId || !!(el.closest && el.closest(listRegionSelector)));
    }

    // ── Document-level listeners — registered once, survive every swap ────────

    // Toggle button: delegated (the button element is replaced on each boosted
    // nav, so a direct binding would go stale).
    document.addEventListener('click', function (e) {
      if (e.target && e.target.closest && e.target.closest('#' + btnId)) {
        toggleMergeMode();
      }
    });

    document.addEventListener('change', onCheckboxChange);

    document.addEventListener('showFlash', function (e) {
      // An error (#1074) or a refusal (#1128) changed nothing: keep the selection.
      var level = e.detail && e.detail.level;
      if (level === 'error' || level === 'warning') return;
      if (inMergeMode) exitMergeMode();
    });

    // htmx:afterSwap bubbles to document; listen there so test cleanup (which
    // spies on document.addEventListener) can drain it between tests.
    document.addEventListener('htmx:afterSwap', function (e) {
      // Left the list: merge mode ends, so coming back starts clean. Not at htmx:load,
      // which is about 20 ms later: a Back before it kept the selection (#1128).
      if (!getMergeBtn()) {
        inMergeMode = false;
        checked = [];
      } else if (inListRegion(e.target)) {
        onListRefresh();
      }
    });

    // htmx's settle step puts the server's attributes back on each element whose id
    // was already on the page, which hides the bar that afterSwap showed (#1128).
    document.addEventListener('htmx:afterSettle', function (e) {
      if (inListRegion(e.target)) applyMergeModeState();
    });

    // Boosted full-page arrival: hx-boost swaps <body> and htmx fires htmx:load on the
    // new content (the proven #237 boost signal). Only a full page carries the
    // page-header merge button in its loaded subtree; a region swap does not.
    document.addEventListener('htmx:load', function (e) {
      var el = (e.detail && e.detail.elt) || e.target;
      if (!el) return;
      if (el.id === btnId || (el.querySelector && el.querySelector('#' + btnId))) {
        onListRefresh();
      }
    });

    // First full page load (direct URL / hard refresh): reconcile visual state
    // to the list already in the DOM, independent of htmx:load timing. No-op
    // off this list.
    applyMergeModeState();
  }

  window.createMergeMode = createMergeMode;
})();
