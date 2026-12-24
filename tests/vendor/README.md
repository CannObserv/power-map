# tests/vendor — SHA-pinned test-only assets

Third-party assets used **only by the test suite** (never served to production,
so not under `src/static/vendor/`). Same SHA-pin discipline: version in the
filename, exact bytes committed, hash recorded here. To upgrade, fetch the new
version, update the row below and the pin in `tests/api/admin/axe.py`, and re-run
the browser tier.

| File | Version | Source | SHA-256 |
|------|---------|--------|---------|
| `axe-core-4.14.1.min.js` | 4.14.1 | npm `axe-core@4.14.1`, `package/axe.min.js` | `29348999450cdf2849a8e70b7912fc2da85a849da39c0d0d5394f51d4a9ed95c` |

## axe-core

Injected into each rendered admin page by the #300 Playwright browser tier
(`tests/api/admin/test_a11y_browser.py`) via `page.add_script_tag(content=...)`,
then `axe.run()` is evaluated in-page. Vendored (not `axe-playwright-python`)
so the axe version is pinned here rather than transitively by a wrapper package.
The browser tier verifies this file's SHA-256 at import time — a corrupted or
silently-swapped copy fails the run loudly.

Fetch it with the skill's script, which checks the npm tarball's sha512 and the
file's sha256 before it writes (#1058):

```bash
bash .claude/skills/ensuring-accessibility/scripts/fetch-axe.sh --dest tests/vendor
```
