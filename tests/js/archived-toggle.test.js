/**
 * Tests for src/static/admin/archived-toggle.js (#897).
 *
 * A `button[data-archived-toggle="<table id>"]` shows or hides that table's
 * `tr[data-archived]` rows by flipping `.table--hide-archived` on the table
 * (CSS does the hiding, so it survives tbody swaps with no script). The script
 * keeps the button's label, aria-label and visibility in step with the archived
 * count, and mirrors the state into the table's inherited hx-vals
 * (`archived_hidden`), which the archive route reads for its flash.
 *
 * The fixture's initial markup is the server render (hidden by default), so
 * the strings here match test_people_assignments_templates.py.
 * Listener-cleanup per docs/TESTING.md § Vitest test conventions.
 */
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

const __dirname = dirname(fileURLToPath(import.meta.url));
const scriptCode = readFileSync(
  resolve(__dirname, '../../src/static/admin/archived-toggle.js'),
  'utf-8',
);

const row = (id, archived) =>
  `<tr data-sort-id="${id}"${archived ? ' data-archived' : ''}><td>${id}</td></tr>`;

function mount(rowsHtml, n) {
  document.body.innerHTML =
    '<button type="button" class="btn btn--sm btn--secondary" data-archived-toggle="t"' +
    ` data-archived-noun="assignment" aria-controls="t" aria-label="Show ${n} archived assignment(s)"` +
    `${n ? '' : ' hidden'}>Show archived (${n})</button>` +
    `<table id="t" class="data-table table--hide-archived" hx-vals='{"archived_hidden": "1"}'>` +
    `<tbody>${rowsHtml}</tbody></table>`;
  eval(scriptCode);
}

const btn = () => document.querySelector('[data-archived-toggle]');
const table = () => document.getElementById('t');
const hidden = () => table().classList.contains('table--hide-archived');
const hxVals = () => JSON.parse(table().getAttribute('hx-vals'));
const swapTbody = (html) => {
  const tbody = table().querySelector('tbody');
  tbody.innerHTML = html;
  tbody.dispatchEvent(
    new CustomEvent('htmx:afterSwap', { bubbles: true, detail: { target: tbody } }),
  );
};

let addSpy;

beforeEach(() => {
  addSpy = vi.spyOn(document, 'addEventListener');
});

afterEach(() => {
  for (const [type, fn] of addSpy.mock.calls) {
    document.removeEventListener(type, fn);
  }
  addSpy.mockRestore();
  document.body.innerHTML = '';
});

describe('archived-toggle', () => {
  it('leaves the server-rendered hidden state untouched on load', () => {
    mount(row('a') + row('b', true) + row('c', true), 2);
    expect(hidden()).toBe(true);
    expect(btn().textContent).toBe('Show archived (2)');
    expect(btn().getAttribute('aria-label')).toBe('Show 2 archived assignment(s)');
    expect(btn().hidden).toBe(false);
    expect(hxVals()).toEqual({ archived_hidden: '1' });
  });

  it('click shows archived rows, then hides them again', () => {
    mount(row('a') + row('b', true), 1);
    btn().click();
    expect(hidden()).toBe(false);
    expect(btn().textContent).toBe('Hide archived');
    expect(btn().getAttribute('aria-label')).toBe('Hide archived assignments');
    expect(hxVals()).toEqual({ archived_hidden: '0' });
    btn().click();
    expect(hidden()).toBe(true);
    expect(btn().textContent).toBe('Show archived (1)');
    expect(hxVals()).toEqual({ archived_hidden: '1' });
  });

  it('has no aria-pressed (its label already states the action)', () => {
    mount(row('b', true), 1);
    btn().click();
    expect(btn().hasAttribute('aria-pressed')).toBe(false);
  });

  it('an archive swap while hidden bumps the count', () => {
    mount(row('a') + row('b') + row('c', true), 1);
    swapTbody(row('a') + row('b', true) + row('c', true));
    expect(hidden()).toBe(true);
    expect(btn().textContent).toBe('Show archived (2)');
    expect(btn().getAttribute('aria-label')).toBe('Show 2 archived assignment(s)');
  });

  it('reveals the control when the first archive makes N >= 1', () => {
    mount(row('a') + row('b'), 0);
    expect(btn().hidden).toBe(true);
    swapTbody(row('a') + row('b', true));
    expect(btn().hidden).toBe(false);
    expect(btn().textContent).toBe('Show archived (1)');
  });

  it('keeps the shown state across a tbody swap', () => {
    mount(row('a') + row('b', true), 1);
    btn().click();
    swapTbody(row('a') + row('b', true) + row('d'));
    expect(hidden()).toBe(false);
    expect(btn().textContent).toBe('Hide archived');
    expect(hxVals()).toEqual({ archived_hidden: '0' });
  });

  it('preserves other hx-vals keys on the table', () => {
    mount(row('b', true), 1);
    table().setAttribute('hx-vals', '{"archived_hidden": "1", "other": "x"}');
    btn().click();
    expect(hxVals()).toEqual({ archived_hidden: '0', other: 'x' });
  });

  it('ignores swaps into unrelated tables', () => {
    mount(row('b', true), 1);
    const other = document.createElement('table');
    other.innerHTML = '<tbody></tbody>';
    document.body.appendChild(other);
    const tbody = other.querySelector('tbody');
    tbody.dispatchEvent(
      new CustomEvent('htmx:afterSwap', { bubbles: true, detail: { target: tbody } }),
    );
    expect(btn().textContent).toBe('Show archived (1)');
  });

  it('syncs a toggle brought in by a boosted navigation (htmx:load)', () => {
    document.body.innerHTML = '';
    eval(scriptCode);
    document.body.innerHTML =
      '<button type="button" data-archived-toggle="t" data-archived-noun="assignment" hidden>Show archived (0)</button>' +
      `<table id="t" class="table--hide-archived" hx-vals='{"archived_hidden": "1"}'><tbody>${row('b', true)}</tbody></table>`;
    document.body.dispatchEvent(
      new CustomEvent('htmx:load', { bubbles: true, detail: { elt: document.body } }),
    );
    expect(btn().hidden).toBe(false);
    expect(btn().textContent).toBe('Show archived (1)');
  });
});
