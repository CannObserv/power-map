/**
 * Tests for src/static/admin/page-focus.js (#1073): after a boosted page change,
 * focus lands on the new page's h1.
 *
 * Here: which swaps move focus, and to what. Real htmx, the focus ring, Back and
 * a failed link are test_browser_smoke.py's half.
 *
 * Pattern: eval() the IIFE → dispatch htmx:afterSettle → assert activeElement.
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

let addSpy;

beforeEach(() => {
  document.body.innerHTML = `
    <button id="nav-toggle">Menu</button>
    <main id="main-content">
      <h1>People</h1>
      <input id="name">
      <section id="notes"><button id="edit">Edit</button></section>
    </main>`;
  addSpy = vi.spyOn(document, 'addEventListener');
  eval(scriptCode);
});

afterEach(() => {
  for (const [type, fn] of addSpy.mock.calls) {
    document.removeEventListener(type, fn);
  }
  addSpy.mockRestore();
  document.body.innerHTML = '';
});

const $ = (id) => document.getElementById(id);
const h1 = () => document.querySelector('h1');

function settle({ boosted = true, target = document.body, anchor, historyRestore = false } = {}) {
  // A history restore settles with no swap target detail (see htmx swap()).
  const detail = historyRestore ? {} : { boosted, target, pathInfo: { anchor } };
  document.body.dispatchEvent(new CustomEvent('htmx:afterSettle', { detail, bubbles: true }));
}

describe('a boosted page change', () => {
  it('focuses the h1, which stays out of the Tab order', () => {
    settle();
    expect(document.activeElement).toBe(h1());
    expect(h1().getAttribute('tabindex')).toBe('-1');
  });

  it('leaves the scroll position to htmx', () => {
    const focus = vi.spyOn(h1(), 'focus');
    settle();
    expect(focus).toHaveBeenCalledWith({ preventScroll: true });
  });

  it('takes focus from a control htmx restored outside the page content', () => {
    $('nav-toggle').focus();
    settle();
    expect(document.activeElement).toBe(h1());
  });

  it('leaves a field htmx restored inside the page content', () => {
    $('name').focus();
    settle();
    expect(document.activeElement).toBe($('name'));
  });

  it('falls back to the main landmark on a page without an h1', () => {
    h1().remove();
    settle();
    expect(document.activeElement).toBe($('main-content'));
  });
});

describe('a boosted link with a #fragment', () => {
  it("focuses the fragment's target", () => {
    settle({ anchor: 'notes' });
    expect(document.activeElement).toBe($('notes'));
  });

  it('keeps a control it lands on in the Tab order', () => {
    settle({ anchor: 'edit' });
    expect(document.activeElement).toBe($('edit'));
    expect($('edit').hasAttribute('tabindex')).toBe(false);
  });

  it('focuses the h1 when the fragment names nothing', () => {
    settle({ anchor: 'gone' });
    expect(document.activeElement).toBe(h1());
  });
});

describe('a whole-page HX-Location navigation (archive/unarchive)', () => {
  it('focuses the h1 even though the swap was not boosted', () => {
    settle({ boosted: null, target: document.body });
    expect(document.activeElement).toBe(h1());
    expect(h1().getAttribute('tabindex')).toBe('-1');
  });
});

describe('any other swap', () => {
  it.each([
    ['an hx-get region swap', () => ({ boosted: null, target: $('notes') })],
    ['a history restore', () => ({ historyRestore: true })],
    ['a boosted link aimed at a region', () => ({ target: $('notes') })],
  ])('leaves focus alone: %s', (_name, detail) => {
    settle(detail());
    expect(document.activeElement).toBe(document.body);
    expect(h1().hasAttribute('tabindex')).toBe(false);
  });
});
