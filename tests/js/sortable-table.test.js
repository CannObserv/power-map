/**
 * Tests for src/static/admin/sortable-table.js (#895).
 *
 * Design: docs/plans/2026-12-01-person-assignments-sort-filter-design.md.
 * Contract: docs/UI_TABLES.md § Sortable Table Headings.
 *
 * The fixture's <thead> and status line are the server render of the default
 * sort (copied from the Jinja macro's output; test_people_assignments_templates.py
 * pins the server side), so "JS re-renders the default" is checked byte for byte.
 * Listener-cleanup per docs/TESTING.md § Vitest test conventions.
 */
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

const __dirname = dirname(fileURLToPath(import.meta.url));
const scriptCode = readFileSync(
  resolve(__dirname, '../../src/static/admin/sortable-table.js'),
  'utf-8',
);

const TH = (key, type, label, extra, state, icon, prio) =>
  `<th scope="col" data-sort-key="${key}" data-sort-type="${type}"${extra}>` +
  `<button type="button" class="th-sort"><span class="th-sort__label">${label}</span>` +
  `<span class="th-sort__state sr-only">${state}</span>` +
  `<span class="th-sort__icon" aria-hidden="true">${icon}</span>` +
  `<span class="th-sort__priority" aria-hidden="true">${prio}</span></button></th>`;

// Server render of the default state: Status ▲1, Start ▲2, End ▲3 (#994).
const DEFAULT_THEAD =
  '<tr>' +
  TH('org', 'text', 'Organization', '', '', '⇅', '') +
  TH('role', 'text', 'Role', '', '', '⇅', '') +
  TH('start', 'date', 'Start', '', ', sorted ascending, priority 2', '▲', '2') +
  TH('end', 'date', 'End', '', ', sorted ascending, priority 3', '▲', '3') +
  TH(
    'status',
    'rank',
    'Status',
    ' aria-sort="ascending"',
    ', sorted ascending, priority 1',
    '▲',
    '1',
  ) +
  '<th scope="col"><span class="sr-only">Actions</span></th>' +
  '</tr>';
const DEFAULT_STATUS =
  'Sorted by Status (ascending), then Start (ascending), then End (ascending).' +
  ' Shift-click a heading to add it to the sort.';

function row(id, { org = '', role = '', start = '', end = '', status = '1', archived } = {}) {
  return (
    `<tr id="person-assignment-row-${id}" data-sort-id="${id}" data-sort-org="${org}"` +
    ` data-sort-role="${role}" data-sort-start="${start}" data-sort-end="${end}"` +
    ` data-sort-status="${status}"${archived ? ' data-archived' : ''}><td>${id}</td></tr>`
  );
}

function mountTable(rowsHtml) {
  document.body.innerHTML =
    `<p id="st" class="sort-status" role="status">${DEFAULT_STATUS}</p>` +
    '<table id="t" data-sortable data-sort-default="status:asc,start:asc,end:asc" data-sort-status="st">' +
    `<thead>${DEFAULT_THEAD}</thead><tbody>${rowsHtml}</tbody></table>`;
  eval(scriptCode);
}

const ids = () =>
  [...document.querySelectorAll('#t tbody tr')].map(
    (tr) => tr.dataset.sortId || tr.id || tr.getAttribute('data-empty-row') || 'pinned',
  );
const th = (key) => document.querySelector(`#t th[data-sort-key="${key}"]`);
const click = (key, shiftKey = false) =>
  th(key)
    .querySelector('button')
    .dispatchEvent(new MouseEvent('click', { bubbles: true, shiftKey }));
const state = () => document.getElementById('t').dataset.sortState;
const status = () => document.getElementById('st').textContent;
const swapTbody = (html) => {
  const tbody = document.querySelector('#t tbody');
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

// ---------------------------------------------------------------------------
// Pure helpers
// ---------------------------------------------------------------------------

describe('state machine', () => {
  const S = () => window.PowerMapSortableTable;
  const DEF = [
    ['status', 'asc'],
    ['start', 'asc'],
    ['end', 'asc'],
  ];

  beforeEach(() => {
    document.body.innerHTML = '';
    eval(scriptCode);
  });

  it('parses and serialises the attribute form', () => {
    expect(S().parseState('start:asc,end:desc')).toEqual([
      ['start', 'asc'],
      ['end', 'desc'],
    ]);
    expect(S().parseState('')).toEqual([]);
    expect(S().serializeState(DEF)).toBe('status:asc,start:asc,end:asc');
  });

  it('click on the primary key advances it and drops the others', () => {
    expect(S().nextState(DEF, 'status', false, DEF)).toEqual([['status', 'desc']]);
  });

  it('click on the primary key past descending restores the default', () => {
    expect(S().nextState([['status', 'desc']], 'status', false, DEF)).toEqual(DEF);
  });

  it('click on a non-primary key makes it the sole key, ascending', () => {
    expect(S().nextState(DEF, 'org', false, DEF)).toEqual([['org', 'asc']]);
    expect(S().nextState(DEF, 'role', false, DEF)).toEqual([['role', 'asc']]);
  });

  it('shift-click appends a new key at the lowest priority', () => {
    expect(S().nextState(DEF, 'role', true, DEF)).toEqual([...DEF, ['role', 'asc']]);
  });

  it('shift-click advances a key in place', () => {
    expect(S().nextState(DEF, 'end', true, DEF)).toEqual([
      ['status', 'asc'],
      ['start', 'asc'],
      ['end', 'desc'],
    ]);
  });

  it('shift-click past descending drops the key', () => {
    const s = [
      ['status', 'asc'],
      ['start', 'asc'],
      ['end', 'desc'],
    ];
    expect(S().nextState(s, 'end', true, DEF)).toEqual([
      ['status', 'asc'],
      ['start', 'asc'],
    ]);
  });

  it('shift-click that empties the sort restores the default', () => {
    expect(S().nextState([['role', 'desc']], 'role', true, DEF)).toEqual(DEF);
  });
});

// The server-sorted list computes the same cycle in Python (#936); both suites
// run tests/fixtures/sort_cycle_cases.json so the two cannot drift.
describe('state machine parity with list_sort.next_state', () => {
  const S = () => window.PowerMapSortableTable;
  const { cases } = JSON.parse(
    readFileSync(resolve(__dirname, '../fixtures/sort_cycle_cases.json'), 'utf-8'),
  );

  beforeEach(() => {
    document.body.innerHTML = '';
    eval(scriptCode);
  });

  it.each(cases.map((c) => [c.name, c]))('%s', (_name, c) => {
    const p = S().parseState;
    expect(S().nextState(p(c.state), c.key, c.shift, p(c.default))).toEqual(p(c.next));
  });
});

// ---------------------------------------------------------------------------
// Ordering
// ---------------------------------------------------------------------------

describe('ordering', () => {
  it('applies the default on load: status, then start, then end, then id', () => {
    mountTable(
      row('d', { start: '2021-01-01', end: '2022-01-01', org: 'A' }) +
        row('arch', { start: '2018-01-01', end: '2018-02-01', status: '2', archived: true }) +
        row('c', { start: '2021-01-01', end: '2022-01-01', org: 'Z' }) +
        row('b', { start: '2021-01-01', end: '2021-06-01' }) +
        row('cur2', { start: '2023-01-01', end: 'present', status: '0' }) +
        row('cur', { start: '2022-01-01', end: 'present', status: '0' }) +
        row('a', { start: '2019-01-01', end: '2030-01-01' }),
    );
    // Current first by start; then Former by start, then end (ties by id, not
    // org: c before d although d's org sorts first); Archived last despite the
    // earliest start.
    expect(ids()).toEqual(['cur', 'cur2', 'a', 'b', 'c', 'd', 'arch']);
    expect(state()).toBe('status:asc,start:asc,end:asc');
  });

  it('puts a missing start last in both directions', () => {
    mountTable(
      row('n', { start: '' }) +
        row('x', { start: '2020-01-01' }) +
        row('y', { start: '2021-01-01' }),
    );
    expect(ids()).toEqual(['x', 'y', 'n']);
    click('start'); // sole, ascending
    expect(ids()).toEqual(['x', 'y', 'n']);
    click('start'); // descending
    expect(ids()).toEqual(['y', 'x', 'n']);
  });

  it('sorts a current end as "present": after dates ascending, first descending; unknown last', () => {
    mountTable(
      row('unk', { end: '' }) +
        row('cur', { end: 'present', status: '0' }) +
        row('old', { end: '2010-01-01' }) +
        row('new', { end: '2020-01-01' }),
    );
    click('end'); // sole, ascending
    expect(ids()).toEqual(['old', 'new', 'cur', 'unk']);
    click('end'); // descending
    expect(ids()).toEqual(['cur', 'new', 'old', 'unk']);
  });

  it('collates organization case- and accent-insensitively, numerals numerically, unnamed last', () => {
    mountTable(
      row('u', { org: '' }) +
        row('z', { org: 'zeta' }) +
        row('a10', { org: 'District 10' }) +
        row('a2', { org: 'District 2' }) +
        row('e', { org: 'Éclair' }),
    );
    click('org');
    expect(ids()).toEqual(['a2', 'a10', 'e', 'z', 'u']);
    click('org');
    expect(ids()).toEqual(['z', 'e', 'a10', 'a2', 'u']);
  });

  it('ranks status Current → Former → Archived', () => {
    mountTable(
      row('arch', { status: '2', archived: true }) +
        row('former', { status: '1' }) +
        row('cur', { status: '0' }),
    );
    expect(ids()).toEqual(['cur', 'former', 'arch']); // the default's primary
    click('status'); // primary → descending
    expect(ids()).toEqual(['arch', 'former', 'cur']);
  });

  it('breaks ties on user keys with the default chain', () => {
    mountTable(
      row('late', { role: 'Clerk', start: '2022-01-01' }) +
        row('early', { role: 'Clerk', start: '2001-01-01' }) +
        row('chair', { role: 'Chair', start: '2030-01-01' }),
    );
    click('role');
    expect(ids()).toEqual(['chair', 'early', 'late']);
  });

  it('multi-sort: shift-click adds a secondary key', () => {
    mountTable(
      row('a', { role: 'Clerk', org: 'B' }) +
        row('b', { role: 'Clerk', org: 'A' }) +
        row('c', { role: 'Chair', org: 'C' }),
    );
    click('role');
    click('org', true);
    click('org', true); // org descending, secondary
    expect(state()).toBe('role:asc,org:desc');
    expect(ids()).toEqual(['c', 'a', 'b']);
  });

  it('keeps rows without sort data pinned at the top', () => {
    mountTable(
      row('y', { start: '2021-01-01' }) +
        '<tr id="person-assignment-row-new"><td>form</td></tr>' +
        row('x', { start: '2020-01-01' }),
    );
    expect(ids()).toEqual(['person-assignment-row-new', 'x', 'y']);
    click('start'); // sole, ascending
    click('start'); // descending
    expect(ids()).toEqual(['person-assignment-row-new', 'y', 'x']);
  });
});

// ---------------------------------------------------------------------------
// Header rendering + ARIA
// ---------------------------------------------------------------------------

describe('header rendering', () => {
  it('leaves the server-rendered default untouched on load', () => {
    mountTable(row('a', { start: '2020-01-01' }));
    expect(document.querySelector('#t thead').innerHTML).toBe(DEFAULT_THEAD);
    expect(status()).toBe(DEFAULT_STATUS);
  });

  it('re-renders the default byte-for-byte after returning to it', () => {
    mountTable(row('a'));
    click('status'); // → status desc
    click('status'); // → default
    expect(document.querySelector('#t thead').innerHTML).toBe(DEFAULT_THEAD);
    expect(status()).toBe(DEFAULT_STATUS);
  });

  it('a single key: aria-sort on it, no priority numbers', () => {
    mountTable(row('a'));
    click('org');
    expect(th('org').getAttribute('aria-sort')).toBe('ascending');
    for (const k of ['start', 'end', 'role', 'status']) {
      expect(th(k).hasAttribute('aria-sort')).toBe(false);
    }
    expect(th('org').querySelector('.th-sort__state').textContent).toBe(', sorted ascending');
    expect(th('org').querySelector('.th-sort__icon').textContent).toBe('▲');
    expect(th('org').querySelector('.th-sort__priority').textContent).toBe('');
    expect(th('start').querySelector('.th-sort__icon').textContent).toBe('⇅');
    expect(th('start').querySelector('.th-sort__state').textContent).toBe('');
    expect(status()).toBe(
      'Sorted by Organization (ascending). Shift-click a heading to add it to the sort.',
    );
  });

  it('descending primary: aria-sort descending and ▼', () => {
    mountTable(row('a'));
    click('status');
    expect(th('status').getAttribute('aria-sort')).toBe('descending');
    expect(th('status').querySelector('.th-sort__icon').textContent).toBe('▼');
  });

  it('multi-key: only the primary carries aria-sort; the rest speak priority via the button', () => {
    mountTable(row('a'));
    click('role');
    click('end', true);
    click('end', true);
    expect(th('role').getAttribute('aria-sort')).toBe('ascending');
    expect(th('end').hasAttribute('aria-sort')).toBe(false);
    expect(th('end').querySelector('button').textContent).toBe(
      'End, sorted descending, priority 2▼2',
    );
    expect(status()).toBe(
      'Sorted by Role (ascending), then End (descending). Shift-click a heading to add it to the sort.',
    );
  });

  it('accessible name starts with the visible label (WCAG 2.5.3)', () => {
    mountTable(row('a'));
    for (const k of ['org', 'role', 'start', 'end', 'status']) {
      const btn = th(k).querySelector('button');
      const label = btn.querySelector('.th-sort__label').textContent;
      const spoken = label + btn.querySelector('.th-sort__state').textContent;
      expect(spoken.startsWith(label)).toBe(true);
    }
  });
});

// ---------------------------------------------------------------------------
// Surviving tbody swaps
// ---------------------------------------------------------------------------

describe('swaps', () => {
  const SERVER_ORDER =
    row('a', { org: 'Alpha', start: '2001-01-01' }) +
    row('b', { org: 'Beta', start: '2002-01-01' }) +
    row('c', { org: 'Gamma', start: '2003-01-01' });

  for (const what of ['create', 'edit-save', 'archive']) {
    it(`re-applies a non-default sort after a ${what} tbody swap`, () => {
      mountTable(SERVER_ORDER);
      click('org');
      click('org'); // org descending
      expect(ids()).toEqual(['c', 'b', 'a']);
      // The server always returns its default order.
      swapTbody(SERVER_ORDER + row('d', { org: 'Delta', start: '2004-01-01' }));
      expect(ids()).toEqual(['c', 'd', 'b', 'a']);
      expect(state()).toBe('org:desc');
      expect(th('org').getAttribute('aria-sort')).toBe('descending');
    });
  }

  it('leaves the order alone on a single-row outerHTML swap', () => {
    mountTable(SERVER_ORDER);
    click('org');
    click('org');
    const old = document.getElementById('person-assignment-row-b');
    const tmp = document.createElement('tbody');
    tmp.innerHTML = row('b', { org: 'Beta', start: '2002-01-01' });
    const fresh = tmp.firstElementChild;
    old.replaceWith(fresh);
    // htmx dispatches afterSwap on the (now detached) old target.
    old.dispatchEvent(
      new CustomEvent('htmx:afterSwap', { bubbles: true, detail: { target: old } }),
    );
    expect(ids()).toEqual(['c', 'b', 'a']);
  });

  it('ignores swaps into other tables', () => {
    mountTable(SERVER_ORDER);
    const other = document.createElement('table');
    other.innerHTML = '<tbody><tr><td>x</td></tr></tbody>';
    document.body.appendChild(other);
    const tbody = other.querySelector('tbody');
    expect(() =>
      tbody.dispatchEvent(
        new CustomEvent('htmx:afterSwap', { bubbles: true, detail: { target: tbody } }),
      ),
    ).not.toThrow();
    expect(ids()).toEqual(['a', 'b', 'c']);
  });

  it('initialises a table brought in by a boosted navigation (htmx:load)', () => {
    document.body.innerHTML = '';
    eval(scriptCode);
    document.body.innerHTML =
      `<p id="st" role="status">${DEFAULT_STATUS}</p>` +
      '<table id="t" data-sortable data-sort-default="status:asc,start:asc,end:asc" data-sort-status="st">' +
      `<thead>${DEFAULT_THEAD}</thead><tbody>` +
      row('y', { start: '2021-01-01' }) +
      row('x', { start: '2020-01-01' }) +
      '</tbody></table>';
    document.body.dispatchEvent(
      new CustomEvent('htmx:load', { bubbles: true, detail: { elt: document.body } }),
    );
    expect(ids()).toEqual(['x', 'y']);
    click('start'); // sole, ascending
    click('start'); // descending
    expect(ids()).toEqual(['y', 'x']);
  });
});
