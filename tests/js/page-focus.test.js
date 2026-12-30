/**
 * Tests for src/static/admin/page-focus.js (#1073, #1081): when a swap takes the
 * focused control with it, focus moves 300 ms later, and a list's status line is
 * written 300 ms after that.
 *
 * Here: which swaps move focus, to what, and what ends the wait. Real htmx, the
 * focus ring, Back and a failed link are test_browser_smoke.py's half.
 *
 * Pattern: eval() the IIFE → dispatch htmx's events → run the clock → assert.
 */
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

const __dirname = dirname(fileURLToPath(import.meta.url));
const scriptCode = readFileSync(
  resolve(__dirname, '../../src/static/admin/page-focus.js'),
  'utf-8',
);

const WAIT = 300;
const CLICK = { isTrusted: true };

let addSpy;

function start(html) {
  document.body.innerHTML = html;
  addSpy = vi.spyOn(document, 'addEventListener');
  eval(scriptCode);
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  for (const [type, fn, options] of addSpy.mock.calls) {
    document.removeEventListener(type, fn, options);
  }
  addSpy.mockRestore();
  vi.useRealTimers();
  document.body.innerHTML = '';
});

const $ = (id) => document.getElementById(id);
const h1 = () => document.querySelector('h1');
const focused = () => document.activeElement;
const pressKey = (key, repeat = false) =>
  focused().dispatchEvent(new KeyboardEvent('keydown', { key, repeat, bubbles: true }));

function fire(type, detail, on = document.body) {
  const e = new CustomEvent(type, { detail, bubbles: true, cancelable: true });
  on.dispatchEvent(e);
  return e;
}

/** A request htmx is about to send: by a person, unless `by` says otherwise. */
function request(target, by = CLICK) {
  fire('htmx:beforeRequest', { target, requestConfig: { elt: target, triggeringEvent: by } });
}

const PAGE = `
  <button id="nav-toggle">Menu</button>
  <main id="main-content">
    <h1>People</h1>
    <input id="name">
    <section id="notes"><button id="edit">Edit</button></section>
  </main>`;

/** A page change has settled. HX-Location's request is sent from <body>, unboosted: pass
 *  null for that, since undefined would take the default. */
function settle({ boosted = true, target = document.body, elt, anchor } = {}) {
  const requestConfig = { elt: elt || (boosted ? document.createElement('a') : document.body) };
  fire('htmx:afterSettle', { boosted, target, requestConfig, pathInfo: { anchor } });
}

describe('a page change', () => {
  beforeEach(() => start(PAGE));

  it.each([
    ['a boosted link or form', { boosted: true }],
    ['an HX-Location answer: archive, unarchive', { boosted: null }],
  ])('focuses the h1 when the wait is over: %s', (_name, how) => {
    settle(how);
    vi.advanceTimersByTime(WAIT - 1);
    expect(focused()).toBe(document.body);
    vi.advanceTimersByTime(1);
    expect(focused()).toBe(h1());
    expect(h1().getAttribute('tabindex')).toBe('-1'); // out of the Tab order
  });

  it('leaves the scroll position to htmx', () => {
    const focus = vi.spyOn(h1(), 'focus');
    settle();
    vi.advanceTimersByTime(WAIT);
    expect(focus).toHaveBeenCalledWith({ preventScroll: true });
  });

  it('takes focus from a control htmx restored outside the page content', () => {
    $('nav-toggle').focus();
    settle();
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe(h1());
  });

  it('leaves a field htmx restored inside the page content', () => {
    $('name').focus();
    settle();
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe($('name'));
  });

  it('falls back to the main landmark on a page without an h1', () => {
    h1().remove();
    settle();
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe($('main-content'));
  });

  it("focuses the target of the link's #fragment", () => {
    settle({ anchor: 'notes' });
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe($('notes'));
  });

  it('keeps a control the #fragment names in the Tab order', () => {
    settle({ anchor: 'edit' });
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe($('edit'));
    expect($('edit').hasAttribute('tabindex')).toBe(false);
  });

  it('focuses the h1 when the #fragment names nothing', () => {
    settle({ anchor: 'gone' });
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe(h1());
  });
});

describe('any other swap', () => {
  beforeEach(() => start(PAGE));

  it.each([
    ['an hx-get region swap', () => settle({ boosted: null, target: $('notes'), elt: $('edit') })],
    // Settings → API keys: Generate adds its dialog to <body> (hx-swap="beforeend").
    ['a form that adds to <body>', () => settle({ boosted: null, elt: $('name') })],
    ['a boosted link aimed at a region', () => settle({ target: $('notes') })],
    // htmx gives a history restore neither a target nor a requestConfig.
    ['Back', () => fire('htmx:afterSettle', { elt: document.body })],
  ])('leaves focus alone: %s', (_name, swap) => {
    swap();
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe(document.body);
    expect(h1().hasAttribute('tabindex')).toBe(false);
  });
});

describe('during the wait', () => {
  beforeEach(() => start(PAGE));

  it('a key press moves focus at once, before the key does anything', () => {
    settle();
    vi.advanceTimersByTime(10);
    let heard;
    document.body.addEventListener('keydown', () => (heard = focused()), { once: true });
    pressKey('Tab');
    expect(heard).toBe(h1());
  });

  it("a key still held from before doesn't end it", () => {
    settle();
    pressKey('Enter', true);
    expect(focused()).toBe(document.body);
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe(h1());
  });

  it('a held Tab does: it would go on from the top of the page', () => {
    settle();
    pressKey('Tab', true);
    expect(focused()).toBe(h1());
  });

  it('a key press after it moves nothing', () => {
    settle();
    vi.advanceTimersByTime(WAIT);
    h1().blur();
    pressKey('Tab');
    expect(focused()).toBe(document.body);
  });

  it('a request that replaces the page again cancels it', () => {
    settle();
    request(document.body);
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe(document.body);
    pressKey('Tab');
    expect(focused()).toBe(document.body);
  });

  it("a person's request inside the page cancels it", () => {
    settle();
    request($('notes'));
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe(document.body);
  });

  it.each([
    ['hx-trigger="load"', null],
    ['an event a script sent', { isTrusted: false }],
  ])("the page's own request doesn't cancel it: %s", (_name, by) => {
    settle();
    request($('notes'), by);
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe(h1());
  });

  it('a click that takes focus somewhere keeps it there', () => {
    settle();
    $('edit').focus();
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe($('edit'));
  });

  it('Back leaves nothing to focus', () => {
    settle();
    document.body.innerHTML = PAGE;
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe(document.body);
  });
});

const pager = (page, last) => {
  const pages = Array.from({ length: last }, (_, i) => i + 1).map((p) =>
    p === page
      ? `<span data-pager="${p}" aria-current="page">${p}</span>`
      : `<a href="#" data-pager="${p}">${p}</a>`,
  );
  const prev =
    page > 1 ? '<a href="#" data-pager="prev">Prev</a>' : '<button disabled>Prev</button>';
  const next =
    page < last ? '<a href="#" data-pager="next">Next</a>' : '<button disabled>Next</button>';
  return last > 1 ? prev + pages.join('') + next : '';
};

const control = (key) => $('region').querySelector(`[data-pager="${key}"]`);

/** An answer for the list region is in. htmx swaps no 4xx or 5xx. */
function answer(elt, shouldSwap = true) {
  const detail = { target: $('region'), requestConfig: { elt }, shouldSwap };
  fire('htmx:beforeSwap', detail, $('region'));
}

/** What htmx does with an answer for the list region, up to the settle. */
function swapRegion(elt, page, last, words) {
  answer(elt);
  const fragment = document.createElement('span');
  fragment.innerHTML = words;
  const oob = { target: $('line'), fragment, shouldSwap: true };
  fire('htmx:oobBeforeSwap', oob, $('line'));
  if (oob.shouldSwap) $('line').replaceChildren(...fragment.childNodes);
  $('region').innerHTML = pager(page, last);
}

/** Press a pager control, and take its answer up to htmx:afterSettle. */
function turnTo(key, page, last, words = `Page ${page}.`) {
  const elt = control(key);
  elt.focus();
  request($('region'));
  swapRegion(elt, page, last, words);
  if (!focused()) document.body.focus();
  fire('htmx:afterSettle', { target: $('region'), requestConfig: { elt } }, $('region'));
}

const LIST = `
  <input id="q">
  <span id="line" role="status">Page 1.</span>
  <div id="region">${pager(1, 3)}</div>
  <div id="row"></div>`;

describe("a list's pager", () => {
  beforeEach(() => start(LIST));

  it.each([
    ['next', 2, 3, 'next'],
    ['3', 3, 3, '3'], // the pressed number is now the current page
    ['next', 3, 3, '3'], // the last page: Next is disabled
  ])('press %s, land on page %i of %i: focus goes to %s', (key, page, last, lands) => {
    turnTo(key, page, last);
    vi.advanceTimersByTime(WAIT - 1);
    expect(focused()).toBe(document.body);
    vi.advanceTimersByTime(1);
    expect(focused()).toBe(control(lands));
  });

  it('lands on the current page when Prev reaches the first one', () => {
    turnTo('next', 2, 3);
    turnTo('prev', 1, 3);
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe(control('1'));
  });

  it('keeps the current page out of the Tab order, and a link in it', () => {
    turnTo('3', 3, 3);
    vi.advanceTimersByTime(WAIT);
    expect(control('3').getAttribute('tabindex')).toBe('-1');
    turnTo('prev', 2, 3);
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe(control('prev'));
    expect(control('prev').hasAttribute('tabindex')).toBe(false);
  });

  it('lands on the region when the list shrank to one page', () => {
    turnTo('next', 1, 1);
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe($('region'));
  });

  it("doesn't scroll the list: the pager is stuck to the window's edge", () => {
    turnTo('next', 2, 3);
    const focus = vi.spyOn(control('next'), 'focus');
    vi.advanceTimersByTime(WAIT);
    expect(focus).toHaveBeenCalledWith({ preventScroll: true });
  });

  it('writes the status line 300 ms after focus moves', () => {
    turnTo('next', 2, 3, '<b>Page 2.</b> Sorted.');
    vi.advanceTimersByTime(2 * WAIT - 1);
    expect(focused()).toBe(control('next'));
    expect($('line').textContent).toBe('Page 1.');
    vi.advanceTimersByTime(1);
    expect($('line').innerHTML).toBe('<b>Page 2.</b> Sorted.');
  });

  it('writes it 300 ms after a key press moved focus', () => {
    turnTo('next', 2, 3);
    vi.advanceTimersByTime(100);
    pressKey('Shift');
    expect(focused()).toBe(control('next'));
    vi.advanceTimersByTime(WAIT - 1);
    expect($('line').textContent).toBe('Page 1.');
    vi.advanceTimersByTime(1);
    expect($('line').textContent).toBe('Page 2.');
  });

  it("a key press after focus has moved doesn't put the line off", () => {
    turnTo('next', 2, 3);
    vi.advanceTimersByTime(WAIT + 200);
    pressKey('Tab');
    vi.advanceTimersByTime(100);
    expect($('line').textContent).toBe('Page 2.');
  });

  it("a key press doesn't write a line the next page turn cancelled", () => {
    turnTo('next', 2, 4);
    request($('region'));
    pressKey('Tab');
    vi.advanceTimersByTime(2 * WAIT);
    expect($('line').textContent).toBe('Page 1.');
  });

  it("a request that fails elsewhere doesn't hurry the line", () => {
    turnTo('next', 2, 3);
    fire('htmx:sendError', { target: $('row') });
    expect($('line').textContent).toBe('Page 1.');
  });

  it('leaves focus in a field the person went to, and still writes the line', () => {
    const elt = control('next');
    elt.focus();
    $('q').focus();
    swapRegion(elt, 2, 3, 'Page 2.');
    fire('htmx:afterSettle', { target: $('region'), requestConfig: { elt } }, $('region'));
    vi.advanceTimersByTime(2 * WAIT);
    expect(focused()).toBe($('q'));
    expect($('line').textContent).toBe('Page 2.');
  });

  it('a second page turn cancels the first: its line is never written', () => {
    const said = [];
    turnTo('next', 2, 4);
    vi.advanceTimersByTime(WAIT + 100); // focus has moved, the line hasn't been written
    request($('region'));
    vi.advanceTimersByTime(1000); // a slow answer
    said.push($('line').textContent);
    turnTo('next', 3, 4);
    vi.advanceTimersByTime(WAIT);
    expect(focused()).toBe(control('next'));
    said.push($('line').textContent);
    vi.advanceTimersByTime(WAIT);
    said.push($('line').textContent);
    expect(said).toEqual(['Page 1.', 'Page 1.', 'Page 3.']);
  });

  it("a request elsewhere cancels the focus move, not the line: it's still true", () => {
    turnTo('next', 2, 3);
    request($('row'));
    vi.advanceTimersByTime(2 * WAIT);
    expect(focused()).toBe(document.body);
    expect($('line').textContent).toBe('Page 2.');
  });

  it.each(['htmx:responseError', 'htmx:sendError', 'htmx:timeout'])(
    'writes a cancelled line after all when the new request fails: %s',
    (failure) => {
      turnTo('next', 2, 3);
      request($('region'));
      if (failure === 'htmx:responseError') answer(control('next'), false);
      fire(failure, { target: $('region') });
      expect($('line').textContent).toBe('Page 2.');
    },
  );

  it('keeps a cancelled line back when a newer page turn aborts the one that did it', () => {
    turnTo('next', 2, 4);
    request($('region'));
    fire('htmx:afterRequest', { target: $('region') }); // as htmx reports an abort
    fire('htmx:sendAbort', { target: $('region') });
    request($('region'));
    vi.advanceTimersByTime(2 * WAIT);
    expect($('line').textContent).toBe('Page 1.');
  });

  // Sort was pressed before this page came in. Its button went with the old region, so
  // htmx finds no status line for its answer, and page 2's no longer fits the list.
  it('drops the line when another answer replaces the list first', () => {
    turnTo('next', 2, 3);
    answer(document.createElement('button'));
    $('region').innerHTML = pager(1, 3);
    vi.advanceTimersByTime(2 * WAIT);
    expect($('line').textContent).toBe('Page 1.');
  });

  it('drops it too when that answer comes before the settle, 20 ms after the swap', () => {
    const elt = control('next');
    swapRegion(elt, 2, 3, 'Page 2.');
    answer(document.createElement('button'));
    $('region').innerHTML = pager(1, 3);
    fire('htmx:afterSettle', { target: $('region'), requestConfig: { elt } }, $('region'));
    vi.advanceTimersByTime(2 * WAIT);
    expect($('line').textContent).toBe('Page 1.');
  });

  it("doesn't save the old count with the page for Back", () => {
    $('line').innerHTML = '<span class="sr-only">Showing 1–25.</span> Sorted.';
    turnTo('next', 2, 3);
    request($('region'));
    fire('htmx:beforeHistorySave', {});
    expect($('line').textContent).toBe(' Sorted.');
  });
});

describe('a region swap no pager sent: search, sort, filter', () => {
  beforeEach(() => start(LIST));

  it('has its line written at the swap, and drops one still held', () => {
    turnTo('next', 2, 3);
    $('q').focus();
    request($('region'));
    swapRegion($('q'), 1, 1, 'No matches.');
    expect($('line').textContent).toBe('No matches.');
    fire('htmx:afterSettle', { target: $('region'), requestConfig: { elt: $('q') } });
    fire('htmx:sendError', { target: $('region') });
    vi.advanceTimersByTime(2 * WAIT);
    expect(focused()).toBe($('q'));
    expect($('line').textContent).toBe('No matches.');
  });

  it('leaves another out-of-band swap to htmx', () => {
    const elt = control('next');
    fire('htmx:beforeSwap', { target: $('region'), requestConfig: { elt } });
    const oob = { target: $('row'), fragment: document.createElement('div'), shouldSwap: true };
    fire('htmx:oobBeforeSwap', oob, $('row'));
    expect(oob.shouldSwap).toBe(true);
  });
});
