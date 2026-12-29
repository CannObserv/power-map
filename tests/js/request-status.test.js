/**
 * Tests for src/static/admin/request-status.js (#1074): aria-busy while an htmx
 * request runs, and one message when it fails.
 *
 * The script listens on each request's own XHR, so a stand-in needs only a
 * status and the XHR events: `load` | `error` | `abort` | `timeout`, each
 * followed by `loadend`, which is the order a browser fires them in. Real htmx
 * against a real browser is test_browser_smoke.py's half.
 *
 * Pattern: eval() the IIFE → dispatch htmx's lifecycle events → assert.
 */
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

const __dirname = dirname(fileURLToPath(import.meta.url));
const scriptCode = readFileSync(
  resolve(__dirname, '../../src/static/admin/request-status.js'),
  'utf-8',
);

const SAVE_FAILED = "That didn't save. Try again.";
const NO_ANSWER = 'No answer from the server. Check whether it saved before trying again.';
const LOAD_FAILED = "That didn't load. Try again.";

let addSpy;
let flashes;
const onFlash = (e) => flashes.push(e.detail);

beforeEach(() => {
  vi.useFakeTimers();
  document.body.innerHTML = `
    <div id="region">
      <form id="form" data-kind="plain"><button id="save">Save</button></form>
    </div>
    <div id="portal">
      <div id="owner" data-own-errors>
        <input id="search">
        <div id="actions" class="modal__actions"><button id="inner">Go</button></div>
      </div>
    </div>
    <div id="flash-region"></div>`;
  flashes = [];
  addSpy = vi.spyOn(document, 'addEventListener');
  eval(scriptCode);
  document.addEventListener('showFlash', onFlash);
});

afterEach(() => {
  for (const [type, fn] of addSpy.mock.calls) {
    document.removeEventListener(type, fn);
  }
  addSpy.mockRestore();
  vi.useRealTimers();
  document.body.innerHTML = '';
});

const $ = (id) => document.getElementById(id);

function send(elt, { verb = 'post', target = $('region') } = {}) {
  const xhr = new EventTarget();
  xhr.status = 0;
  const detail = { elt, target, xhr, requestConfig: { verb } };
  elt.dispatchEvent(new CustomEvent('htmx:beforeSend', { detail, bubbles: true }));
  return xhr;
}

function finish(xhr, type, status = 0) {
  xhr.status = status;
  xhr.dispatchEvent(new Event(type));
  xhr.dispatchEvent(new Event('loadend'));
}

describe('aria-busy', () => {
  it.each([
    ['a success', 'load', 200],
    ['a 204, which never swaps or settles', 'load', 204],
    ['a 500', 'load', 500],
    ['a dropped connection', 'error', 0],
    ['a timeout', 'timeout', 0],
    ['an abort', 'abort', 0],
  ])('marks the target while the request runs and clears after %s', (_name, type, status) => {
    const xhr = send($('save'));
    expect($('region').getAttribute('aria-busy')).toBe('true');
    finish(xhr, type, status);
    expect($('region').hasAttribute('aria-busy')).toBe(false);
  });

  it('clears the element it marked when the answer retargets elsewhere', () => {
    const elt = $('save');
    const xhr = new EventTarget();
    xhr.status = 200;
    const detail = { elt, target: $('region'), xhr, requestConfig: { verb: 'post' } };
    elt.dispatchEvent(new CustomEvent('htmx:beforeSend', { detail, bubbles: true }));
    detail.target = $('form'); // HX-Retarget rewrites detail.target
    finish(xhr, 'load', 200);
    expect(document.querySelectorAll('[aria-busy]')).toHaveLength(0);
  });

  it('clears a mark restored from a history snapshot taken mid-request', () => {
    $('region').setAttribute('aria-busy', 'true');
    document.body.dispatchEvent(new CustomEvent('htmx:historyRestore', { bubbles: true }));
    expect($('region').hasAttribute('aria-busy')).toBe(false);
  });
});

describe('failure message', () => {
  it.each(['post', 'put', 'patch', 'delete'])('says a failed %s did not save', (verb) => {
    finish(send($('save'), { verb }), 'load', 500);
    expect(flashes).toEqual([{ level: 'error', body: SAVE_FAILED }]);
  });

  it.each(['error', 'timeout'])('says a write that got no answer (%s) may have saved', (type) => {
    finish(send($('save')), type);
    expect(flashes).toEqual([{ level: 'error', body: NO_ANSWER }]);
  });

  it.each([
    ['a 404', 'load', 404],
    ['a 500', 'load', 500],
    ['a dropped connection', 'error', 0],
    ['a timeout', 'timeout', 0],
  ])('says a GET that got %s did not load', (_name, type, status) => {
    finish(send($('save'), { verb: 'get' }), type, status);
    expect(flashes).toEqual([{ level: 'error', body: LOAD_FAILED }]);
  });

  it.each([200, 204, 286])('says nothing on a %i', (status) => {
    finish(send($('save')), 'load', status);
    expect(flashes).toEqual([]);
  });

  it('says nothing when htmx aborts a request itself', () => {
    finish(send($('save')), 'abort');
    expect(flashes).toEqual([]);
  });

  it('still reports when the sending control has left the page', () => {
    const xhr = send($('save'));
    $('region').innerHTML = '';
    finish(xhr, 'error');
    expect(flashes).toHaveLength(1);
  });

  it('reports a Back that the history cache misses and the server fails', () => {
    const xhr = new EventTarget();
    document.body.dispatchEvent(
      new CustomEvent('htmx:historyCacheMiss', { detail: { xhr }, bubbles: true }),
    );
    finish(xhr, 'load', 500);
    expect(flashes).toEqual([{ level: 'error', body: LOAD_FAILED }]);
  });
});

describe('a burst of failures', () => {
  it('collapses identical messages, then reports the next one', () => {
    for (let i = 0; i < 5; i += 1) finish(send($('save'), { verb: 'get' }), 'error');
    expect(flashes).toHaveLength(1);
    vi.advanceTimersByTime(1001);
    finish(send($('save'), { verb: 'get' }), 'error');
    expect(flashes).toHaveLength(2);
  });

  it('never drops a failed save behind a failed load', () => {
    finish(send($('save'), { verb: 'get' }), 'error');
    finish(send($('save')), 'load', 500);
    expect(flashes.map((f) => f.body)).toEqual([LOAD_FAILED, SAVE_FAILED]);
  });
});

describe('clearing a stale error', () => {
  const addFlash = (level, body) => {
    const el = document.createElement('div');
    el.className = `flash flash--${level}`;
    el.innerHTML = `<div class="flash__body">${body}</div>`;
    $('flash-region').append(el);
  };
  const bodies = () => [...$('flash-region').children].map((el) => el.textContent);

  it('removes only its own error once the same control succeeds', () => {
    finish(send($('save')), 'load', 500);
    addFlash('error', SAVE_FAILED);
    addFlash('error', 'Could not copy vector.');
    addFlash('success', 'Saved.');
    finish(send($('save')), 'load', 200);
    expect(bodies()).toEqual(['Could not copy vector.', 'Saved.']);
  });

  it('keeps the error when some other control succeeds', () => {
    finish(send($('save')), 'load', 500);
    addFlash('error', SAVE_FAILED);
    finish(send($('inner'), { verb: 'get' }), 'load', 200);
    expect(bodies()).toEqual([SAVE_FAILED]);
  });
});

describe('data-own-errors (#1074, #1077)', () => {
  const alerts = () => [...document.querySelectorAll('#owner [role="alert"].alert--error')];

  it('shows the message above the actions, as text, instead of flashing', () => {
    $('inner').focus();
    finish(send($('inner')), 'load', 500);
    expect(alerts().map((a) => a.textContent)).toEqual([SAVE_FAILED]);
    expect(alerts()[0].nextElementSibling).toBe($('actions'));
    expect(document.activeElement).toBe($('inner'));
    expect(flashes).toEqual([]);
  });

  it('picks the message as a flash would', () => {
    finish(send($('inner')), 'error');
    expect(alerts().map((a) => a.textContent)).toEqual([NO_ANSWER]);
    finish(send($('search'), { verb: 'get' }), 'load', 500);
    expect(alerts().map((a) => a.textContent)).toEqual([LOAD_FAILED]);
  });

  it('makes a new alert for a second failure, so it is announced again', () => {
    const [one, two] = [send($('inner')), send($('inner'))];
    finish(one, 'load', 500);
    const first = alerts()[0];
    finish(two, 'load', 500);
    expect(alerts()).toHaveLength(1);
    expect(alerts()[0]).not.toBe(first);
  });

  it('clears the alert when any control in the dialog sends again', () => {
    finish(send($('inner')), 'load', 500);
    send($('search'), { verb: 'get' });
    expect(alerts()).toEqual([]);
  });

  it('keeps the alert when a control outside the dialog sends', () => {
    finish(send($('inner')), 'load', 500);
    send($('save'));
    expect(alerts()).toHaveLength(1);
  });

  it('flashes when the dialog closed before the answer came', () => {
    const xhr = send($('inner'));
    $('portal').innerHTML = '';
    finish(xhr, 'load', 500);
    expect(flashes).toEqual([{ level: 'error', body: SAVE_FAILED }]);
  });

  it('flashes when the marked element has no actions to put the alert above', () => {
    const xhr = send($('inner'));
    $('actions').replaceWith($('inner'));
    finish(xhr, 'load', 500);
    expect(flashes).toEqual([{ level: 'error', body: SAVE_FAILED }]);
  });
});
