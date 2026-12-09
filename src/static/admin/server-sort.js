/* server-sort.js — Shift-click on a server-sorted list's headings (#936).
 *
 * Design: docs/plans/2026-12-05-role-assignments-list-sort-design.md (Q4).
 * Contract: docs/UI_TABLES.md § Sortable Table Headings.
 *
 * A server-sorted heading button (admin/macros/sortable.html, sort_th with
 * `server`) carries the plain-click URL as hx-get and the Shift-click URL as
 * data-sort-shift-url; the server computes both. A heading can't tell the two
 * clicks apart without script, so on a Shift-click this swaps the request path.
 * htmx builds both the request and the pushed URL from detail.path after
 * htmx:configRequest, so the address bar shows the multi-key sort.
 *
 * Loaded site-wide from base.html (#237): one document-delegated listener.
 */
(function () {
  document.addEventListener('htmx:configRequest', function (e) {
    var detail = e.detail || {};
    var elt = detail.elt;
    var trigger = detail.triggeringEvent;
    if (!elt || !elt.dataset || !elt.dataset.sortShiftUrl) return;
    if (trigger && trigger.shiftKey) detail.path = elt.dataset.sortShiftUrl;
  });
})();
