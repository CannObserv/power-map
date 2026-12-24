/**
 * Tests for the showFlash listener in src/static/admin/flash.js: how long a flash
 * stays. An error stays until it's dismissed (#1074), since it may be the only
 * sign that a save failed, and a sticky warning (a refused delete, #1076) until it's
 * dismissed or answered; every other flash leaves after four seconds.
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

const show = (level, body, sticky) =>
  document.dispatchEvent(new CustomEvent('showFlash', { detail: { level, body, sticky } }));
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

  it('keeps a sticky warning, even after the pointer has come and gone', () => {
    show('warning', 'Refused.', true);
    shown()[0].dispatchEvent(new Event('mouseenter'));
    shown()[0].dispatchEvent(new Event('mouseleave'));
    vi.advanceTimersByTime(60000);
    expect(bodies()).toEqual(['Refused.']);
  });

  it('replaces a sticky warning with the same one, so a repeat is announced', () => {
    show('warning', 'Refused.', true);
    const first = shown()[0];
    show('warning', 'Refused.', true);
    expect(bodies()).toEqual(['Refused.']);
    expect(shown()[0]).not.toBe(first);
  });

  it.each(['success', 'warning'])('takes a sticky warning down when a %s follows it', (level) => {
    show('warning', 'Refused.', true);
    show(level, 'Next answer.');
    expect(bodies()).toEqual(['Next answer.']);
  });

  it('keeps a sticky warning beside an error, which answers nothing', () => {
    show('warning', 'Refused.', true);
    show('error', 'Failed.');
    expect(bodies()).toEqual(['Refused.', 'Failed.']);
  });

  it('keeps an error when a sticky warning follows it', () => {
    show('error', 'Failed.');
    show('warning', 'Refused.', true);
    expect(bodies()).toEqual(['Failed.', 'Refused.']);
  });
});
