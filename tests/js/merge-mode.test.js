/**
 * Tests for src/static/admin/merge-mode.js: the selection across list refreshes (#1128).
 *
 * Runs against the three real consumers (orgs-merge.js, people-merge.js,
 * roles-merge.js), because the contract is the same on every list: the selection
 * lasts until the merge succeeds, the curator cancels, or they leave the list, and
 * a refresh pins the selected rows at the top of the table.
 *
 * Per-list labels and preview URLs live in those lists' own suites.
 */
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

const __dirname = dirname(fileURLToPath(import.meta.url));
const read = (name) => readFileSync(resolve(__dirname, `../../src/static/admin/${name}`), 'utf-8');

eval(read('merge-mode.js')); // no-eval disabled for test files in eslint.config.js

const LISTS = [
  {
    name: 'orgs',
    script: read('orgs-merge.js'),
    prefix: 'orgs',
    table: 'orgs-table',
    row: (id) => `data-org-id="${id}"`,
  },
  {
    name: 'people',
    script: read('people-merge.js'),
    prefix: 'people',
    table: 'people-table',
    row: (id) => `data-person-id="${id}"`,
  },
  {
    name: 'roles',
    script: read('roles-merge.js'),
    prefix: 'roles-list',
    table: 'roles-list-table',
    row: (id) => `data-role-id="${id}" data-org-id="shared-org"`,
  },
];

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

describe.each(LISTS)('$name list: selection across refreshes', (list) => {
  const btnId = `${list.prefix}-merge-btn`;
  const barId = `${list.prefix}-merge-bar`;
  const regionId = `${list.name}-list-region`;
  const statusId = `${list.name}-list-status`;
  const countText = (ids) => `Showing ${ids.length}.`;

  const byId = (id) => document.getElementById(id);
  const btn = () => byId(btnId);
  const bar = () => byId(barId);
  // A hidden bar keeps its last label, so it reads as no label at all.
  const label = () =>
    bar().style.display === 'flex' ? bar().querySelector('.merge-bar__label').textContent : null;
  const status = () => byId(statusId).textContent;
  const pinned = () => document.querySelector(`#${list.table} tbody.merge-pinned`);
  const pinnedIds = () =>
    pinned() ? [...pinned().querySelectorAll('input')].map((cb) => cb.value) : [];
  const box = (id) =>
    [...document.querySelectorAll(`#${list.table} input[value="${id}"]`)].find(
      (cb) => !cb.closest('tr').hidden,
    );
  const shownIds = () =>
    [...document.querySelectorAll(`#${list.table} input[name="merge-select"]`)]
      .filter((cb) => !cb.closest('tr').hidden)
      .map((cb) => cb.value);

  // The server always renders the bar and the column hidden.
  const regionMarkup = (ids) => `
    <table id="${list.table}">
      <thead><tr><th class="merge-col" style="display:none">Select</th><th>Name</th><th>Status</th></tr></thead>
      <tbody>${
        ids
          .map(
            (id) => `<tr data-title="Row ${id}" ${list.row(id)}>
              <td class="merge-col" style="display:none"><input type="checkbox" name="merge-select" value="${id}"></td>
              <td>Row ${id}</td><td>Active</td></tr>`,
          )
          .join('') || '<tr data-empty-row><td colspan="3">No results</td></tr>'
      }</tbody>
    </table>
    <div class="pagination--sticky">pages</div>
    <div id="${barId}" style="display:none">
      <span class="merge-bar__label"></span>
      <button class="merge-bar__keep-a" type="button"></button>
      <button class="merge-bar__keep-b" type="button"></button>
    </div>`;

  const pageMarkup = (ids) => `
    <span id="${btnId}-wrap"><button id="${btnId}" type="button">Merge</button></span>
    <span id="${statusId}" role="status">${countText(ids)}</span>
    <div id="${regionId}">${regionMarkup(ids)}</div>`;

  const fire = (target, type, detail) =>
    target.dispatchEvent(new CustomEvent(type, { bubbles: true, detail }));

  // htmx writes the status line out of band, swaps the region, then its settle step puts the server's attributes back on
  // every element whose id was already on the page.
  function refresh(ids) {
    const region = byId(regionId);
    byId(statusId).innerHTML = countText(ids);
    region.innerHTML = regionMarkup(ids);
    fire(region, 'htmx:afterSwap');
    bar().setAttribute('style', 'display:none');
    byId(list.table).removeAttribute('data-merge-mode');
    fire(region, 'htmx:afterSettle');
  }

  // htmx announces a new page twice: at the swap, and about 20 ms later with htmx:load.
  function navigate(markup) {
    document.body.innerHTML = markup;
    fire(document.body, 'htmx:afterSwap');
    fire(document.body, 'htmx:load');
  }

  function toggle(id) {
    box(id).click();
  }

  beforeEach(() => {
    document.body.innerHTML = pageMarkup(['a', 'b', 'c']);
    eval(list.script);
    btn().click();
  });

  it('keeps the merge bar visible after the settle step', () => {
    refresh(['x', 'y']);
    expect(bar().style.display).toBe('flex');
  });

  it('keeps the selection when a refresh drops the selected row', () => {
    toggle('a');
    refresh(['x', 'y']);
    expect(label()).toBe('Select 1 more:');
  });

  it('pins the selected row above the results, ticked and with its column shown', () => {
    toggle('a');
    refresh(['x', 'y']);
    expect(shownIds()).toEqual(['a', 'x', 'y']);
    expect(pinnedIds()).toEqual(['a']);
    expect(box('a').checked).toBe(true);
    expect(box('a').closest('.merge-col').style.display).toBe('');
  });

  it('labels the pinned rows with a heading that spans the table', () => {
    toggle('a');
    refresh(['x']);
    const heading = pinned().querySelector('th');
    expect(heading.textContent).toBe('Selected to merge');
    expect(heading.scope).toBe('rowgroup');
    expect(heading.colSpan).toBe(3);
  });

  it('pins nothing when nothing is selected', () => {
    refresh(['x', 'y']);
    expect(pinned()).toBeNull();
  });

  it('leaves a row where it is when it is ticked', () => {
    toggle('b');
    expect(shownIds()).toEqual(['a', 'b', 'c']);
    expect(pinned()).toBeNull();
  });

  it('lists a selected row once when the results contain it too', () => {
    toggle('a');
    refresh(['a', 'b']);
    expect(shownIds()).toEqual(['a', 'b']);
    expect(pinnedIds()).toEqual(['a']);
  });

  it('offers both Keep buttons for a pair picked across two searches', () => {
    toggle('a');
    refresh(['x']);
    toggle('x');
    const keepA = bar().querySelector('.merge-bar__keep-a');
    const keepB = bar().querySelector('.merge-bar__keep-b');
    expect(keepA.disabled).toBe(false);
    expect(keepA.textContent).toBe('Keep "Row a"');
    expect(keepB.disabled).toBe(false);
    expect(keepB.textContent).toBe('Keep "Row x"');
  });

  it('keeps both rows pinned, in the order picked, through later refreshes', () => {
    toggle('a');
    refresh(['x']);
    toggle('x');
    refresh(['y']);
    refresh(['z']);
    expect(pinnedIds()).toEqual(['a', 'x']);
    expect(box('z').disabled).toBe(true);
  });

  it('deselects a pinned row in place, and drops it at the next refresh', () => {
    toggle('a');
    refresh(['x']);
    toggle('a');
    expect(label()).toMatch(/^Select 2 /);
    expect(shownIds()).toEqual(['a', 'x']);
    refresh(['x']);
    expect(shownIds()).toEqual(['x']);
  });

  it('selects an unticked pinned row again', () => {
    toggle('a');
    refresh(['x']);
    toggle('a');
    toggle('a');
    expect(label()).toBe('Select 1 more:');
    refresh(['y']);
    expect(pinnedIds()).toEqual(['a']);
  });

  it.each([[[]], [['x']]])('can still cancel when a search returns %j', (ids) => {
    refresh(ids);
    expect(btn().disabled).toBe(false);
    btn().click();
    expect(bar().style.display).toBe('none');
  });

  it('cancelling unpins the rows and shows the results again', () => {
    toggle('a');
    refresh(['a', 'b']);
    btn().click();
    expect(pinned()).toBeNull();
    expect(shownIds()).toEqual(['a', 'b']);
    expect(box('a').checked).toBe(false);
  });

  it('a pinned row does not count as a second result once merge mode ends', () => {
    toggle('a');
    refresh(['x']);
    btn().click();
    expect(btn().disabled).toBe(true);
  });

  it.each(['warning', 'error'])('keeps the selection on a refused merge (%s flash)', (level) => {
    toggle('a');
    fire(document, 'showFlash', { level });
    expect(label()).toBe('Select 1 more:');
  });

  it('ends merge mode and unpins when the merge succeeds', () => {
    toggle('a');
    refresh(['x']);
    fire(document, 'showFlash', { level: 'success' });
    refresh(['a', 'b']);
    expect(pinned()).toBeNull();
    expect(bar().style.display).toBe('none');
    expect(btn().textContent).toBe('Merge');
  });

  it('keeps the selection when the same list loads as a whole page ("Show all")', () => {
    toggle('a');
    navigate(pageMarkup(['x', 'y']));
    expect(btn().textContent).toBe('Cancel merge');
    expect(pinnedIds()).toEqual(['a']);
    expect(label()).toBe('Select 1 more:');
  });

  it('drops the selection when the curator leaves the list', () => {
    toggle('a');
    navigate('<h1>Another page</h1>');
    navigate(pageMarkup(['x', 'y']));
    expect(btn().textContent).toBe('Merge');
    expect(pinned()).toBeNull();
    expect(bar().style.display).toBe('none');
  });

  it('drops the selection when Back comes before the next page has settled', () => {
    toggle('a');
    document.body.innerHTML = '<h1>Another page</h1>';
    fire(document.body, 'htmx:afterSwap'); // and Back, before its htmx:load
    navigate(pageMarkup(['x', 'y']));
    expect(btn().textContent).toBe('Merge');
    expect(pinned()).toBeNull();
  });

  it('says after the count which row is still selected', () => {
    toggle('a');
    expect(status()).toBe('Showing 3.');
    refresh(['x']);
    expect(status()).toBe('Showing 1. Still selected to merge: "Row a".');
  });

  it('names both selected rows, once each, through later refreshes', () => {
    toggle('a');
    refresh(['x']);
    toggle('x');
    refresh(['y', 'z']);
    refresh([]);
    expect(status()).toBe('Showing 0. Still selected to merge: "Row a" and "Row x".');
  });

  it('says nothing about a selection when nothing is selected', () => {
    refresh(['x']);
    expect(status()).toBe('Showing 1.');
  });

  it('takes the selection out of the status line on Cancel', () => {
    toggle('a');
    refresh(['x']);
    btn().click();
    expect(status()).toBe('Showing 1.');
  });

  it('says it once on a page that came with it ("Show all", then Back)', () => {
    toggle('a');
    refresh(['x']);
    navigate(document.body.innerHTML);
    expect(status()).toBe('Showing 1. Still selected to merge: "Row a".');
  });

  it('clears pinned rows from a page that Back restored', () => {
    toggle('a');
    refresh(['a', 'b']);
    const snapshot = document.body.innerHTML;
    navigate('<h1>Another page</h1>');
    navigate(snapshot);
    expect(pinned()).toBeNull();
    expect(status()).toBe('Showing 2.');
    expect(shownIds()).toEqual(['a', 'b']);
  });
});
