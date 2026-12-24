/**
 * Tests for the showFlash listener in src/static/admin/flash.js: how long a flash
 * stays. An error stays until it's dismissed (#1074), since it may be the only
 * sign that a save failed; every other level leaves after four seconds.
 */
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

const __dirname = dirname(fileURLToPath(import.meta.url));
const scriptCode = readFileSync(resolve(__dirname, '../../src/static/admin/flash.js'), 'utf-8');

let addSpy;

beforeEach(() => {
  vi.useFakeTimers();
  document.body.innerHTML = '<div id="flash-region"></div>';
  addSpy = vi.spyOn(document, 'addEventListener');
  eval(scriptCode);
});

afterEach(() => {
  for (const [type, fn] of addSpy.mock.calls) {
    document.removeEventListener(type, fn);
  }
  addSpy.mockRestore();
  vi.useRealTimers();
  document.body.innerHTML = '';
});

const show = (level, body) =>
  document.dispatchEvent(new CustomEvent('showFlash', { detail: { level, body } }));
const shown = () => [...document.querySelectorAll('.flash')];
const bodies = () => shown().map((el) => el.querySelector('.flash__body').textContent);

describe('flash lifetime', () => {
  it.each(['success', 'warning'])('dismisses a %s after four seconds', (level) => {
    show(level, 'Done.');
    vi.advanceTimersByTime(4001);
    expect(shown()).toHaveLength(0);
  });

  it('keeps an error, even after the pointer has come and gone', () => {
    show('error', 'Failed.');
    shown()[0].dispatchEvent(new Event('mouseenter'));
    shown()[0].dispatchEvent(new Event('mouseleave'));
    vi.advanceTimersByTime(60000);
    expect(bodies()).toEqual(['Failed.']);
  });

  it('replaces the same error with a new element, so a repeat is announced', () => {
    show('error', 'Failed.');
    const first = shown()[0];
    show('error', 'Failed.');
    expect(bodies()).toEqual(['Failed.']);
    expect(shown()[0]).not.toBe(first);
  });

  it('keeps two different errors', () => {
    show('error', 'Save failed.');
    show('error', 'Load failed.');
    expect(bodies()).toEqual(['Save failed.', 'Load failed.']);
  });
});
