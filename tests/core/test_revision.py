"""The build a process runs: ``REVISION`` beside the installed source (#1028)."""

from pathlib import Path

import pytest

from src.core import revision


def test_a_release_reports_its_revision(tmp_path: Path):
    (tmp_path / "REVISION").write_text("a85243ca224a\n")
    assert revision.read_revision(tmp_path) == "a85243ca224a"


def test_a_checkout_reports_dev(tmp_path: Path):
    assert revision.read_revision(tmp_path) == revision.DEV


@pytest.mark.parametrize("body", ["", "\n", "not a sha", "../etc", "ABCDEF123456"])
def test_a_revision_that_names_no_commit_reads_dev(tmp_path: Path, body: str):
    """The core writes a sha12 last; anything else is no build id to publish."""
    (tmp_path / "REVISION").write_text(body)
    assert revision.read_revision(tmp_path) == revision.DEV


def test_an_unreadable_revision_reads_dev(tmp_path: Path):
    (tmp_path / "REVISION").mkdir()
    assert revision.read_revision(tmp_path) == revision.DEV


def test_the_root_is_the_tree_the_source_is_in():
    """Beside the source, never the cwd: a hand run may start anywhere."""
    assert (revision.ROOT / "src" / "core" / "revision.py").is_file()


def test_this_checkout_is_dev():
    assert revision.REVISION == revision.DEV
