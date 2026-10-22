"""One relative-path validator: ``bundle.safe_relpath`` and its callers."""

from pathlib import PurePosixPath

import pytest

from arkiv.bundle import _check_member_name, safe_relpath


@pytest.mark.parametrize(
    "raw",
    [None, 3, "", "/a", "a\\b", "a\0b", "../a", "a/../b", "a//b", "./a", "a/.", "a/"],
)
def test_safe_relpath_rejects(raw):
    with pytest.raises(ValueError):
        safe_relpath(raw)


@pytest.mark.parametrize("raw", ["a", "media/x.png", "sub/data.jsonl", "é/ü.jsonl"])
def test_safe_relpath_accepts(raw):
    assert safe_relpath(raw) == PurePosixPath(raw)


@pytest.mark.parametrize(
    "name, key",
    [
        ("./README.md", "README.md"),
        ("./", "."),
        ("a//b", "a/b"),
        ("media/x.png", "media/x.png"),
    ],
)
def test_member_names_unchanged(name, key):
    assert _check_member_name(name) == key


@pytest.mark.parametrize("name", ["", "/a", "a\\b", "a\0b", "../a", "a/../b"])
def test_member_names_still_refused(name):
    with pytest.raises(ValueError, match="invalid bundle member name"):
        _check_member_name(name)
