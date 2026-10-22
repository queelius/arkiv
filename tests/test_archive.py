"""Collection-name rules shared by writers (refuse) and readers (warn)."""

import pytest

from arkiv.archive import (
    check_writer_names,
    validate_collection_name,
    warn_reader_names,
)
from arkiv.errors import ArkivWarning


def test_arkiv_warning_is_a_user_warning():
    assert issubclass(ArkivWarning, UserWarning)


def test_validate_collection_name_returns_name():
    assert validate_collection_name("emails") == "emails"


@pytest.mark.parametrize("bad", [None, "", " ", "a/b", "a\\b", ".x", "CON", "lpt3"])
def test_validate_collection_name_refuses(bad):
    with pytest.raises(ValueError):
        validate_collection_name(bad)


@pytest.mark.parametrize("names", ["media", "Media", "site"])
def test_writer_refuses_reserved(names):
    with pytest.raises(ValueError, match=names):
        check_writer_names([names])


def test_writer_refuses_case_collision():
    with pytest.raises(ValueError, match="Email.*email"):
        check_writer_names(["Email", "email"])


def test_writer_refuses_nfc_collision():
    with pytest.raises(ValueError, match="same name"):
        check_writer_names(["café", "café"])


def test_writer_accepts_distinct_names():
    check_writer_names(["emails", "notes", "media_files"])


@pytest.mark.parametrize(
    "names",
    [["media"], ["Media"], ["site"], ["Email", "email"], ["café", "café"]],
)
def test_reader_warns_instead(names):
    with pytest.warns(ArkivWarning):
        warn_reader_names(names)


def test_reader_silent_on_distinct_names(recwarn):
    warn_reader_names(["emails", "notes"])
    assert not recwarn.list
