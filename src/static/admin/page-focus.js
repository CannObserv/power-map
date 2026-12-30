/* page-focus.js — when a swap takes the focused control with it, move focus on
 * (#1073, #1081). Rules: docs/ACCESSIBILITY.md § Focus after a swap.
 *
 * Two swaps do that. A page change (a boosted link or form, or an HX-Location answer)
 * replaces the whole <body>: focus goes to the new h1. A list's pager replaces the
 * region it's in: focus goes to the same control in the new region, and the list's
 * status line, which came with the answer, is held until after that.
 *
 * Focus moves 300 ms after the swap, and the line is written 300 ms after focus: moved
 * at the swap, a screen reader read neither. Any key press ends the wait. So does a
 * request, as far as it makes the wait pointless.
 */
(function () {
  var WAIT = 300; // ms, the one length tried
  var timer;
  var swapped = null; // <body> or the list region: what the wait is about
  var dest = null; // where focus goes when the wait ends
  var from = null; // what had focus when it began
  var line = null; // the status line still to be written,
  var words = null; // and the element holding its new content
  var paging = false; // is the swap under way a pager's?

  function pagerKey(elt) {
    return elt && elt.dataset && elt.dataset.pager;
  }

  function writeLine() {
    if (line) line.replaceChildren(...words.childNodes);
    line = null;
  }

  function moveFocus() {
    clearTimeout(timer);
    // Not if Back took the page away, or the person has gone somewhere else since.
    if (dest && dest.isConnected && document.activeElement === from) {
      if (dest.tabIndex < 0) dest.setAttribute('tabindex', '-1');
      // htmx has scrolled a new page; a pager is stuck to the window's edge, and
      // focusing it would scroll the list by .admin-main's scroll-padding.
      dest.focus({ preventScroll: true });
    }
    dest = null;
    timer = setTimeout(writeLine, WAIT);
  }

  function wait(target, to) {
    clearTimeout(timer);
    swapped = target;
    dest = to;
    from = document.activeElement;
    timer = setTimeout(moveFocus, WAIT);
  }

  function pageChanged(detail) {
    var main = document.getElementById('main-content');
    // htmx puts focus back by id: a refused form keeps its field. The sidebar's
    // menu button comes back too, but it's outside the page's content.
    if (!main || main.contains(document.activeElement)) return;
    var anchor = detail.pathInfo.anchor;
    wait(
      document.body,
      (anchor && document.getElementById(anchor)) || main.querySelector('h1') || main,
    );
  }

  function pageTurned(region, key) {
    // Prev and Next are disabled, with no key, on the first and last page.
    var to =
      region.querySelector('[data-pager="' + key + '"]') ||
      region.querySelector('[data-pager][aria-current]') ||
      region;
    wait(region, document.activeElement === document.body ? to : null);
  }

  document.addEventListener('htmx:afterSettle', function (e) {
    var sent = e.detail.requestConfig;
    if (!sent) return; // Back: a history restore moves no focus
    if (e.detail.target !== document.body) {
      if (pagerKey(sent.elt)) pageTurned(e.detail.target, pagerKey(sent.elt));
      return;
    }
    // htmx sends an HX-Location request from <body>. A form can also aim at <body>, to
    // add a dialog to it, and that isn't a page change.
    if (e.detail.boosted || sent.elt === document.body) pageChanged(e.detail);
  });

  // Capture: Tab then goes on from the new place, not from the top of the page. A repeat
  // is the key that sent the request, still held, unless it's Tab.
  document.addEventListener(
    'keydown',
    function (e) {
      if (dest && (!e.repeat || e.key === 'Tab')) moveFocus();
    },
    true,
  );

  document.addEventListener('htmx:beforeRequest', function (e) {
    var by = e.detail.requestConfig.triggeringEvent;
    if (e.detail.target.contains(swapped)) {
      clearTimeout(timer); // the line too: its count is on the way out
    } else if (!by || !by.isTrusted) {
      return; // the page's own: a badge or panel that loads itself
    }
    dest = null;
  });

  document.addEventListener('htmx:beforeSwap', function (e) {
    paging = !!pagerKey(e.detail.requestConfig.elt);
    if (!e.detail.shouldSwap) return;
    // A held line is about the rows on their way out. An answer whose control has left
    // the page brings no other: htmx finds no status line for it.
    if (e.detail.target.contains(swapped)) line = null;
    // Now, not at the settle: the next answer can come between the two.
    if (paging) swapped = e.detail.target;
  });

  document.addEventListener('htmx:oobBeforeSwap', function (e) {
    if (!paging || e.detail.target.getAttribute('role') !== 'status') return;
    line = e.detail.target;
    words = e.detail.fragment;
    e.detail.shouldSwap = false;
  });

  // The request that cancelled the line failed, so what it said is still true. Not on
  // htmx:afterRequest: that also reports one hx-sync aborted to send a newer one.
  ['htmx:responseError', 'htmx:sendError', 'htmx:timeout'].forEach(function (failure) {
    document.addEventListener(failure, function (e) {
      if (e.detail.target.contains(swapped)) writeLine();
    });
  });

  // Back would restore this page with the count of the one before it.
  document.addEventListener('htmx:beforeHistorySave', function () {
    if (line) (line.querySelector('.sr-only') || line).replaceChildren();
  });
})();
