/**
 * Tests for src/static/admin/server-sort.js (#936).
 *
 * Design: docs/plans/2026-12-05-role-assignments-list-sort-design.md (Q4).
 * A server-sorted heading's hx-get is the plain-click URL; on a Shift-click the
 * script swaps the request path for data-sort-shift-url. htmx builds the request
 * and the pushed URL from detail.path after htmx:configRequest.
 * Listener-cleanup per docs/TESTING.md § Vitest test conventions.
 */
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

const __dirname = dirname(fileURLToPath(import.meta.url));
const scriptCode = readFileSync(
  resolve(__dirname, '../../src/static/admin/server-sort.js'),
  'utf-8',
);

const PLAIN = '/admin/role-assignments/?sort=start:asc';
const SHIFT = '/admin/role-assignments/?sort=status:asc,person:asc,start:asc';

function configRequest(elt, triggeringEvent) {
  const detail = { elt, path: elt.getAttribute('hx-get'), triggeringEvent };
  elt.dispatchEvent(new CustomEvent('htmx:configRequest', { bubbles: true, detail }));
  return detail.path;
}

let addSpy;

beforeEach(() => {
  addSpy = vi.spyOn(document, 'addEventListener');
  document.body.innerHTML =
    `<button id="h" type="button" class="th-sort" hx-get="${PLAIN}"` +
    ` data-sort-shift-url="${SHIFT}">Start</button>` +
    `<button id="other" type="button" hx-get="/elsewhere/">Other</button>`;
  eval(scriptCode);
});

afterEach(() => {
  for (const [type, fn] of addSpy.mock.calls) {
    document.removeEventListener(type, fn);
  }
  addSpy.mockRestore();
  document.body.innerHTML = '';
});

describe('server-sort heading requests', () => {
  const h = () => document.getElementById('h');

  it('a Shift-click requests the Shift-click URL', () => {
    expect(configRequest(h(), new MouseEvent('click', { shiftKey: true }))).toBe(SHIFT);
  });

  it('a plain click keeps the plain-click URL', () => {
    expect(configRequest(h(), new MouseEvent('click'))).toBe(PLAIN);
  });

  it('a request without a triggering event keeps its URL', () => {
    expect(configRequest(h(), undefined)).toBe(PLAIN);
  });

  it('leaves elements without data-sort-shift-url alone', () => {
    const other = document.getElementById('other');
    expect(configRequest(other, new MouseEvent('click', { shiftKey: true }))).toBe('/elsewhere/');
  });
});
