/**
 * Tests for the shared merge-preview modal portal script
 * (src/templates/admin/partials/_merge_modal_script.html, #255).
 *
 * The script ships inline in the Orgs/People/Roles modal templates so htmx
 * re-runs it on every portal swap. This suite reads the partial, extracts the
 * inline <script> body (no Jinja in it — it's pure JS), and exercises the
 * portal lifecycle (window.__pmMergeClose, Escape-to-close, and
 * close-on-successful-submit) in jsdom.
 */
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

const __dirname = dirname(fileURLToPath(import.meta.url));
const template = readFileSync(
  resolve(__dirname, '../../src/templates/admin/partials/_merge_modal_script.html'),
  'utf-8',
);
const scriptCode = template.slice(
  template.indexOf('<script>') + '<script>'.length,
  template.indexOf('</script>'),
);

// Global listener cleanup — see docs/TESTING.md § Vitest test conventions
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
  delete window.__pmMergeClose;
  delete document.__pmMergeKey;
  delete document.__pmMergeSavedFocus;
});

function mountModal() {
  document.body.innerHTML = `
    <div id="merge-modal-portal">
      <div class="modal">
        <form id="merge-form">
          <div class="modal__actions">
            <button type="button" id="cancel">Cancel</button>
            <button type="submit" id="exec">Execute merge</button>
          </div>
        </form>
      </div>
    </div>`;
  // The partial's inline script is a self-invoking IIFE; eval runs it, matching
  // the src/static test precedent (person-name-deadname-confirm.test.js).
  eval(scriptCode);
}

describe('merge modal portal script', () => {
  it('exposes window.__pmMergeClose which empties the portal', () => {
    mountModal();
    expect(document.getElementById('merge-form')).not.toBeNull();
    window.__pmMergeClose();
    expect(document.getElementById('merge-modal-portal').innerHTML).toBe('');
  });

  it('closes the portal on Escape', () => {
    mountModal();
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    expect(document.getElementById('merge-modal-portal').innerHTML).toBe('');
  });

  it('closes the portal when the merge POST succeeds', () => {
    mountModal();
    document
      .getElementById('merge-form')
      .dispatchEvent(
        new CustomEvent('htmx:afterRequest', { detail: { successful: true }, bubbles: true }),
      );
    expect(document.getElementById('merge-modal-portal').innerHTML).toBe('');
  });

  it('leaves the portal open when the merge POST fails', () => {
    mountModal();
    document
      .getElementById('merge-form')
      .dispatchEvent(
        new CustomEvent('htmx:afterRequest', { detail: { successful: false }, bubbles: true }),
      );
    expect(document.getElementById('merge-form')).not.toBeNull();
  });
});

describe('merge modal errors (#1074)', () => {
  const alerts = () => document.querySelectorAll('#merge-form [role="alert"].alert--error');
  const fail = (message) =>
    document
      .getElementById('merge-form')
      .dispatchEvent(new CustomEvent('pm:requestFailed', { detail: { message } }));

  it('marks the form so the global handler hands it the failure', () => {
    mountModal();
    expect(document.getElementById('merge-form').hasAttribute('data-own-errors')).toBe(true);
  });

  it('shows the message as text above the actions, and keeps focus', () => {
    mountModal();
    document.getElementById('exec').focus();
    fail("That didn't <b>save</b>.");
    expect(alerts()).toHaveLength(1);
    expect(alerts()[0].textContent).toBe("That didn't <b>save</b>.");
    expect(alerts()[0].nextElementSibling.className).toBe('modal__actions');
    expect(document.activeElement.id).toBe('exec');
  });

  it('replaces the alert on a second failure, so it is announced again', () => {
    mountModal();
    fail('First.');
    const first = alerts()[0];
    fail('First.');
    expect(alerts()).toHaveLength(1);
    expect(alerts()[0]).not.toBe(first);
  });

  it('clears the alert when the next request starts', () => {
    mountModal();
    fail('First.');
    document
      .getElementById('merge-form')
      .dispatchEvent(new CustomEvent('htmx:beforeSend', { bubbles: true }));
    expect(alerts()).toHaveLength(0);
  });
});
