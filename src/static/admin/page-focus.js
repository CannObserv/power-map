/* page-focus.js — after a boosted page change, move focus to the new page's h1
 * (#1073). Rules: docs/ACCESSIBILITY.md § Focus after a page change.
 *
 * A boosted link or form replaces the whole <body>, and the control that had
 * focus goes with it. A failed request never swaps, Back carries no `boosted`,
 * and a region swap isn't aimed at <body>, so none of those move focus.
 */
(function () {
  document.addEventListener('htmx:afterSettle', function (e) {
    if (!e.detail.boosted || e.detail.target !== document.body) return;
    var main = document.getElementById('main-content');
    // htmx puts focus back by id: a refused form keeps its field. The sidebar's
    // menu button comes back too, but it's outside the page's content.
    if (!main || main.contains(document.activeElement)) return;

    var anchor = e.detail.pathInfo.anchor;
    var dest = (anchor && document.getElementById(anchor)) || main.querySelector('h1') || main;
    if (dest.tabIndex < 0) dest.setAttribute('tabindex', '-1');
    dest.focus({ preventScroll: true }); // htmx scrolls to the top, or to the anchor
  });
})();
