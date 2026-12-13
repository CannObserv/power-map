"""Run a pre-commit hook's command unless the commit is docs-only (#893).

Four ``always_run`` test hooks (``pytest-vendored``, ``bats-vendored``,
``vitest``, ``bats``) read no doc, so a commit that stages only docs skips them.
"Docs-only" is the router's (``scripts/commit_tests.py``): its staged-set reader
(the index the hook sees, deletions and both sides of a rename) and its
``is_doc`` (``docs/**`` or ``*.md``). Nothing staged, a manual ``pre-commit run``
or CI's ``--all-files``, runs the command.

``always_run`` stays: a ``files:`` filter would miss a deletion-only commit,
which pre-commit's own staged list drops (#752). Every other commit runs the
command unchanged, and its exit code is the hook's.

Usage (the hook's entry): uv run python -m scripts.docs_only_gate <command…>
"""

import os
import sys

from scripts.commit_tests import docs_only, staged_paths


def main(command: list[str]) -> int:
    """Skip ``command`` on a docs-only commit; otherwise become it."""
    if not command:
        print("usage: python -m scripts.docs_only_gate <command…>", file=sys.stderr)
        return 2
    staged = staged_paths()
    if docs_only(staged):
        print(f"docs_only_gate: {len(staged)} staged doc(s), docs-only; skipping {command[0]}")
        return 0
    sys.stdout.flush()
    os.execvp(command[0], command)
    return 1  # unreachable: execvp replaces the process


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
