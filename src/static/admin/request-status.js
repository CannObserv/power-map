/* request-status.js — aria-busy while an htmx request runs, and one message when
 * it fails (#1074). Rules: docs/ACCESSIBILITY.md § HTMX live regions.
 *
 * htmx swaps no 4xx or 5xx, so without this a failed request changes nothing and
 * says nothing. It listens on each request's own XHR rather than on htmx's
 * end-of-request events, because those miss cases:
 *   - htmx:afterSettle never fires on a 204, and after HX-Retarget it names the
 *     new target, not the one marked busy;
 *   - an event sent from a control that has left the page never reaches document;
 *   - a Back that misses the history cache has no event for a dropped connection.
 *
 * The messages are constants: flash.js writes HTML, and the body of a 500 is an
 * error page. A component that shows its own errors carries data-own-errors and
 * gets a pm:requestFailed event ({message}) in place of the flash.
 */
(function () {
  var SAVE_FAILED = "That didn't save. Try again.";
  var LOAD_FAILED = "That didn't load. Try again.";
  // A page's self-loading fragments all fail together in an outage: say it once.
  var BURST_MS = 1000;
  var lastFlashed = {};

  function flash(message) {
    var now = Date.now();
    if (now - (lastFlashed[message] || 0) < BURST_MS) return;
    lastFlashed[message] = now;
    document.dispatchEvent(
      new CustomEvent('showFlash', { detail: { level: 'error', body: message } }),
    );
  }

  function report(elt, message) {
    var owner = elt && elt.closest('[data-own-errors]');
    // A modal closed mid-request can't show anything, so the page says it.
    if (owner && owner.isConnected) {
      owner.dispatchEvent(new CustomEvent('pm:requestFailed', { detail: { message: message } }));
    } else {
      flash(message);
    }
  }

  // `abort` is left out: only htmx aborts (hx-sync), to send a newer request.
  function onFailure(xhr, callback) {
    xhr.addEventListener('load', function () {
      if (xhr.status >= 400) callback();
    });
    xhr.addEventListener('error', callback);
    xhr.addEventListener('timeout', callback);
  }

  document.addEventListener('htmx:beforeSend', function (e) {
    var elt = e.detail.elt;
    var target = e.detail.target; // read now: HX-Retarget rewrites detail.target
    var xhr = e.detail.xhr;
    var message = e.detail.requestConfig.verb === 'get' ? LOAD_FAILED : SAVE_FAILED;

    target.setAttribute('aria-busy', 'true');
    xhr.addEventListener('loadend', function () {
      target.removeAttribute('aria-busy');
    });
    onFailure(xhr, function () {
      report(elt, message);
    });
  });

  // Back, past the history cache: htmx has moved the URL and fetches the page.
  document.addEventListener('htmx:historyCacheMiss', function (e) {
    onFailure(e.detail.xhr, function () {
      flash(LOAD_FAILED);
    });
  });

  // htmx saves its history snapshot while the target is still busy.
  document.addEventListener('htmx:historyRestore', function () {
    document.querySelectorAll('[aria-busy]').forEach(function (el) {
      el.removeAttribute('aria-busy');
    });
  });
})();
