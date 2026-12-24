/* archived-toggle.js — show/hide a table's archived rows (#897).
 *
 * Design: docs/plans/2026-12-01-person-assignments-sort-filter-design.md.
 * Contract: docs/UI_TABLES.md § Sortable Table Headings (archived rows).
 *
 *   <button data-archived-toggle="<table id>" data-archived-noun="assignment">
 *   <table id="…" class="table--hide-archived">
 *     <tr data-archived> …
 *
 * CSS hides `tr[data-archived]` while the table carries .table--hide-archived,
 * so the state survives every tbody swap without this script. The script owns
 * the class flip on click, and keeps the button in step with it and with the
 * archived count after each tbody swap: "Show archived (N)" / "Hide archived"
 * (Embeddings' wording, #284), an aria-label naming the noun, and `hidden`
 * while N is 0. No aria-pressed: the label already changes with the state.
 *
 * It also adds `archived_hidden` ("1" / "0") to every body-carrying htmx
 * request fired from inside a toggled table (htmx:configRequest), so the
 * archive route can say the row it archived is now hidden. Never to a
 * URL-param request: an inherited hx-vals rode boosted org/role/Open links
 * into the pushed URL (#895 CR 1).
 *
 * Loaded site-wide from base.html (#237); document-delegated and boost-safe.
 */
(function () {
  var HIDE_CLASS = 'table--hide-archived';

  function tableFor(btn) {
    return document.getElementById(btn.dataset.archivedToggle);
  }

  function sync(btn) {
    var table = tableFor(btn);
    if (!table) return;
    var n = table.querySelectorAll('tbody tr[data-archived]').length;
    var hidden = table.classList.contains(HIDE_CLASS);
    var noun = btn.dataset.archivedNoun || 'row';
    var text = hidden ? 'Show archived (' + n + ')' : 'Hide archived';
    // Starts with the visible text (2.5.3, Label in Name).
    var label = text + ' ' + noun + 's';
    if (btn.textContent !== text) btn.textContent = text;
    if (btn.getAttribute('aria-label') !== label) btn.setAttribute('aria-label', label);
    btn.hidden = n === 0;
  }

  function syncAll(root) {
    var scope = root && root.querySelectorAll ? root : document;
    if (scope.matches && scope.matches('[data-archived-toggle]')) sync(scope);
    scope.querySelectorAll('button[data-archived-toggle]').forEach(sync);
  }

  document.addEventListener('click', function (e) {
    var btn = e.target.closest && e.target.closest('button[data-archived-toggle]');
    if (!btn) return;
    var table = tableFor(btn);
    if (!table) return;
    table.classList.toggle(HIDE_CLASS);
    sync(btn);
  });

  document.addEventListener('htmx:afterSwap', function (e) {
    var target = (e.detail && e.detail.target) || e.target;
    if (!target || !target.isConnected || !target.closest) return;
    var table = target.closest('table[id]');
    if (!table) return;
    document.querySelectorAll('button[data-archived-toggle="' + table.id + '"]').forEach(sync);
  });

  document.addEventListener('htmx:configRequest', function (e) {
    var d = e.detail;
    if (!d || d.useUrlParams || !d.formData || !d.elt || !d.elt.closest) return;
    var table = d.elt.closest('table[id]');
    if (!table || !document.querySelector('button[data-archived-toggle="' + table.id + '"]')) {
      return;
    }
    d.formData.set('archived_hidden', table.classList.contains(HIDE_CLASS) ? '1' : '0');
  });

  document.addEventListener('htmx:load', function (e) {
    syncAll((e.detail && e.detail.elt) || e.target);
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () {
      syncAll(document);
    });
  } else {
    syncAll(document);
  }
})();
