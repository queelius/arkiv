"""The one collection rule, ``discover_layout`` (spec section 4)."""

import os
import warnings
from pathlib import Path

import pytest

from arkiv.archive import discover_layout
from arkiv.errors import ArkivWarning


def write(path: Path, text: str = '{"content": "x"}\n') -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def readme(root: Path, frontmatter: str, rel: str = "README.md") -> Path:
    return write(root / rel, f"---\n{frontmatter}\n---\n\nbody\n")


def names(layout):
    return [c.name for c in layout.collections]


def test_contents_file_entries_in_listed_order(tmp_path):
    write(tmp_path / "a.jsonl")
    write(tmp_path / "b.jsonl")
    write(tmp_path / "c.jsonl")
    readme(
        tmp_path,
        "contents:\n- path: c.jsonl\n  description: the c one\n"
        "- path: a.jsonl\n- path: b.jsonl",
    )
    layout = discover_layout(tmp_path)
    assert names(layout) == ["c", "a", "b"]
    first = layout.collections[0]
    assert first.path == "c.jsonl"
    assert first.file == tmp_path / "c.jsonl"
    assert first.container is None
    assert first.listed_description == "the c one"
    assert layout.collections[1].listed_description is None
    assert layout.readme is not None
    assert layout.containers == {}
    assert layout.schemas == {}


def test_listed_description_must_be_a_string(tmp_path):
    write(tmp_path / "a.jsonl")
    readme(tmp_path, "contents:\n- path: a.jsonl\n  description: 5")
    assert discover_layout(tmp_path).collections[0].listed_description is None


def test_unlisted_jsonl_is_not_a_collection_when_contents_present(tmp_path):
    write(tmp_path / "a.jsonl")
    write(tmp_path / "stray.jsonl")
    readme(tmp_path, "contents:\n- path: a.jsonl")
    assert names(discover_layout(tmp_path)) == ["a"]


def test_missing_listed_file_is_ignored(tmp_path):
    write(tmp_path / "a.jsonl")
    readme(tmp_path, "contents:\n- path: gone.jsonl\n- path: a.jsonl")
    assert names(discover_layout(tmp_path)) == ["a"]


def test_no_contents_key_scans_root_jsonl_in_name_order(tmp_path):
    # L6: a README with frontmatter but no contents still imports its JSONL.
    write(tmp_path / "zeta.jsonl")
    write(tmp_path / "alpha.jsonl")
    write(tmp_path / ".hidden.jsonl")
    write(tmp_path / "sub" / "deep.jsonl")
    readme(tmp_path, "name: demo")
    layout = discover_layout(tmp_path)
    assert names(layout) == ["alpha", "zeta"]
    assert [c.path for c in layout.collections] == ["alpha.jsonl", "zeta.jsonl"]
    assert all(c.container is None for c in layout.collections)
    assert layout.readme.frontmatter["name"] == "demo"


def test_no_readme_scans_root_jsonl(tmp_path):
    write(tmp_path / "b.jsonl")
    write(tmp_path / "a.jsonl")
    write(tmp_path / "notes.txt", "hi")
    layout = discover_layout(tmp_path)
    assert layout.readme is None
    assert names(layout) == ["a", "b"]


def test_empty_contents_means_no_collections(tmp_path):
    write(tmp_path / "a.jsonl")
    readme(tmp_path, "contents: []")
    assert discover_layout(tmp_path).collections == []


def test_null_contents_means_no_collections(tmp_path):
    write(tmp_path / "a.jsonl")
    readme(tmp_path, "contents:")
    assert discover_layout(tmp_path).collections == []


def test_non_list_contents_raises(tmp_path):
    readme(tmp_path, "contents: nope")
    with pytest.raises(ValueError, match="contents must be a list"):
        discover_layout(tmp_path)


def test_container_with_readme(tmp_path):
    write(tmp_path / "top.jsonl")
    write(tmp_path / "sub" / "one.jsonl")
    write(tmp_path / "sub" / "two.jsonl")
    write(tmp_path / "sub" / "unlisted.jsonl")
    readme(
        tmp_path / "sub",
        "contents:\n- path: two.jsonl\n  description: second\n- path: one.jsonl",
        rel="README.md",
    )
    write(tmp_path / "sub" / "schema.yaml", "one:\n  description: first\n")
    write(tmp_path / "schema.yaml", "top:\n  description: root one\n")
    readme(tmp_path, "contents:\n- path: top.jsonl\n- path: sub/\n- path: late.jsonl")
    write(tmp_path / "late.jsonl")
    layout = discover_layout(tmp_path)
    # Containers expand in place at the container entry's position.
    assert names(layout) == ["top", "two", "one", "late"]
    two = layout.collections[1]
    assert (two.container, two.path) == ("sub", "sub/two.jsonl")
    assert two.file == tmp_path / "sub" / "two.jsonl"
    assert two.listed_description == "second"
    assert layout.collections[0].container is None
    assert set(layout.containers) == {"sub"}
    assert layout.containers["sub"] is not None
    assert layout.containers["sub"].body.strip() == "body"
    assert set(layout.schemas) == {None, "sub"}
    assert layout.schemas[None]["top"].description == "root one"
    assert layout.schemas["sub"]["one"].description == "first"


def test_container_without_readme_falls_back(tmp_path):
    write(tmp_path / "sub" / "b.jsonl")
    write(tmp_path / "sub" / "a.jsonl")
    write(tmp_path / "sub" / "deeper" / "x.jsonl")
    readme(tmp_path, "contents:\n- path: sub/")
    layout = discover_layout(tmp_path)
    assert "sub" in layout.containers
    assert layout.containers["sub"] is None
    assert names(layout) == ["a", "b"]
    assert [c.path for c in layout.collections] == ["sub/a.jsonl", "sub/b.jsonl"]
    assert all(c.container == "sub" for c in layout.collections)
    assert all(c.listed_description is None for c in layout.collections)


def test_file_entry_in_subdirectory_has_no_container(tmp_path):
    write(tmp_path / "sub" / "x.jsonl")
    readme(tmp_path, "contents:\n- path: sub/x.jsonl")
    layout = discover_layout(tmp_path)
    assert layout.containers == {}
    only = layout.collections[0]
    assert (only.name, only.path, only.container) == ("x", "sub/x.jsonl", None)


def test_directory_entry_in_container_warns_not_imported(tmp_path):
    write(tmp_path / "sub" / "one.jsonl")
    write(tmp_path / "sub" / "inner" / "deep.jsonl")
    readme(tmp_path / "sub", "contents:\n- path: one.jsonl\n- path: inner/")
    readme(tmp_path, "contents:\n- path: sub/")
    with pytest.warns(ArkivWarning, match="inner"):
        layout = discover_layout(tmp_path)
    assert names(layout) == ["one"]
    assert "sub/inner" not in layout.containers


def test_non_jsonl_entry_ignored_silently(tmp_path):
    write(tmp_path / "a.jsonl")
    write(tmp_path / "notes.pdf", "pdf")
    write(tmp_path / "sub" / "b.jsonl")
    write(tmp_path / "sub" / "extra.pdf", "pdf")
    readme(tmp_path / "sub", "contents:\n- path: b.jsonl\n- path: extra.pdf")
    readme(
        tmp_path,
        "contents:\n- path: notes.pdf\n- path: schema.yaml\n- path: a.jsonl\n"
        "- path: sub/\n- path: missing.pdf\n- path: ''\n- path: .\n- path: ./",
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        layout = discover_layout(tmp_path)
    assert names(layout) == ["a", "b"]


def test_jsonl_gz_entry_not_a_collection(tmp_path):
    write(tmp_path / "a.jsonl")
    write(tmp_path / "old.jsonl.gz", "gz")
    readme(tmp_path, "contents:\n- path: old.jsonl.gz\n- path: a.jsonl")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert names(discover_layout(tmp_path)) == ["a"]


def test_same_collection_twice_raises(tmp_path):
    # C10, both forms: the same file listed twice (0.4.1 tolerated this) ...
    write(tmp_path / "a.jsonl")
    readme(tmp_path, "contents:\n- path: a.jsonl\n- path: ./a.jsonl")
    with pytest.raises(ValueError, match="collision"):
        discover_layout(tmp_path)


def test_two_files_with_the_same_stem_raise(tmp_path):
    # ... and two different files with one stem.
    write(tmp_path / "a.jsonl")
    write(tmp_path / "sub" / "a.jsonl")
    readme(tmp_path, "contents:\n- path: a.jsonl\n- path: sub/a.jsonl")
    with pytest.raises(ValueError) as exc:
        discover_layout(tmp_path)
    msg = str(exc.value)
    assert "collision" in msg and "a.jsonl" in msg and "sub/a.jsonl" in msg


def test_container_and_root_collection_with_same_stem_raise(tmp_path):
    write(tmp_path / "data.jsonl")
    write(tmp_path / "data" / "data.jsonl")
    readme(tmp_path / "data", "contents:\n- path: data.jsonl")
    readme(tmp_path, "contents:\n- path: data.jsonl\n- path: data/")
    with pytest.raises(ValueError, match="collision"):
        discover_layout(tmp_path)


def test_container_listed_twice_raises(tmp_path):
    write(tmp_path / "sub" / "a.jsonl")
    readme(tmp_path, "contents:\n- path: sub/\n- path: sub")
    with pytest.raises(ValueError, match="collision"):
        discover_layout(tmp_path)


def test_reserved_name_imports_with_warning(tmp_path):
    write(tmp_path / "media.jsonl")
    readme(tmp_path, "contents:\n- path: media.jsonl")
    with pytest.warns(ArkivWarning, match="reserved"):
        layout = discover_layout(tmp_path)
    assert names(layout) == ["media"]


def test_case_colliding_names_import_with_warning(tmp_path):
    write(tmp_path / "Data.jsonl")
    write(tmp_path / "other" / "data.jsonl")
    readme(tmp_path, "contents:\n- path: Data.jsonl\n- path: other/data.jsonl")
    with pytest.warns(ArkivWarning, match="same name"):
        layout = discover_layout(tmp_path)
    assert names(layout) == ["Data", "data"]


def test_unknown_arkiv_format_warns(tmp_path):
    write(tmp_path / "a.jsonl")
    readme(tmp_path, 'arkiv_format: "9"\ncontents:\n- path: a.jsonl')
    with pytest.warns(ArkivWarning, match="arkiv_format"):
        layout = discover_layout(tmp_path)
    assert names(layout) == ["a"]


@pytest.mark.parametrize("fmt", ['"0.2"', '"0.3"', "0.2", ""])
def test_known_or_missing_arkiv_format_is_silent(tmp_path, fmt):
    write(tmp_path / "a.jsonl")
    line = f"arkiv_format: {fmt}\n" if fmt else ""
    readme(tmp_path, f"{line}contents:\n- path: a.jsonl")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        discover_layout(tmp_path)


@pytest.mark.parametrize("entry", ["../x.jsonl", "/etc/passwd.jsonl", "a/../b.jsonl"])
def test_unsafe_contents_path_raises(tmp_path, entry):
    archive = tmp_path / "archive"
    write(tmp_path / "x.jsonl")
    readme(archive, f"contents:\n- path: {entry}")
    with pytest.raises(ValueError, match="unsafe contents path"):
        discover_layout(archive)


def test_symlink_leaving_the_archive_raises(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    outside = write(tmp_path / "outside.jsonl")
    try:
        os.symlink(outside, archive / "link.jsonl")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    readme(archive, "contents:\n- path: link.jsonl")
    with pytest.raises(ValueError, match="unsafe contents path"):
        discover_layout(archive)


def test_unsafe_path_in_container_readme_raises(tmp_path):
    archive = tmp_path / "archive"
    write(tmp_path / "x.jsonl")
    write(archive / "sub" / "a.jsonl")
    readme(archive / "sub", "contents:\n- path: ../../x.jsonl")
    readme(archive, "contents:\n- path: sub/")
    with pytest.raises(ValueError, match="unsafe contents path"):
        discover_layout(archive)


def test_readme_and_schema_symlinks_leaving_the_archive_raise(tmp_path):
    archive = tmp_path / "archive"
    archive.mkdir()
    outside = write(tmp_path / "outside.yaml", "a:\n  description: leak\n")
    try:
        os.symlink(outside, archive / "schema.yaml")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    readme(archive, "contents: []")
    with pytest.raises(ValueError, match="unsafe archive file path"):
        discover_layout(archive)


def test_readme_that_is_not_a_file_is_ignored(tmp_path):
    write(tmp_path / "a.jsonl")
    (tmp_path / "README.md").mkdir()
    layout = discover_layout(tmp_path)
    assert layout.readme is None
    assert names(layout) == ["a"]


def test_explicit_readme_argument(tmp_path):
    write(tmp_path / "a.jsonl")
    write(tmp_path / "b.jsonl")
    readme(tmp_path, "contents:\n- path: a.jsonl", rel="other.md")
    layout = discover_layout(tmp_path, tmp_path / "other.md")
    assert names(layout) == ["a"]
    assert layout.readme.frontmatter["contents"] == [{"path": "a.jsonl"}]


def test_invalid_frontmatter_raises(tmp_path):
    write(tmp_path / "README.md", "---\n: : [\n---\n")
    with pytest.raises(ValueError):
        discover_layout(tmp_path)


def test_invalid_collection_name_raises(tmp_path):
    write(tmp_path / "con.jsonl")
    readme(tmp_path, "contents:\n- path: con.jsonl")
    with pytest.raises(ValueError, match="OS-reserved"):
        discover_layout(tmp_path)


def test_container_readme_without_contents_scans_in_name_order(tmp_path):
    write(tmp_path / "sub" / "zed.jsonl")
    write(tmp_path / "sub" / "abe.jsonl")
    readme(tmp_path / "sub", "name: just a name")
    readme(tmp_path, "contents:\n- path: sub/")
    layout = discover_layout(tmp_path)
    assert names(layout) == ["abe", "zed"]
    assert all(c.container == "sub" for c in layout.collections)
    assert layout.containers["sub"].frontmatter["name"] == "just a name"


@pytest.mark.parametrize("empty", ["contents: []", "contents:"])
def test_container_readme_with_empty_contents_imports_none(tmp_path, empty):
    write(tmp_path / "sub" / "a.jsonl")
    readme(tmp_path / "sub", empty)
    readme(tmp_path, "contents:\n- path: sub/")
    layout = discover_layout(tmp_path)
    assert layout.collections == []
    assert "sub" in layout.containers and layout.containers["sub"] is not None


def test_readmeless_container_without_jsonl_is_empty_and_silent(tmp_path):
    write(tmp_path / "sub" / "notes.txt", "hi")
    readme(tmp_path, "contents:\n- path: sub/")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        layout = discover_layout(tmp_path)
    assert layout.collections == []
    assert layout.containers == {"sub": None}


def test_container_description_is_the_root_entry_naming_the_container(tmp_path):
    write(tmp_path / "top.jsonl")
    write(tmp_path / "sub" / "a.jsonl")
    write(tmp_path / "bare" / "b.jsonl")
    readme(tmp_path / "sub", "contents:\n- path: a.jsonl\n  description: the a file")
    readme(
        tmp_path,
        "contents:\n- path: top.jsonl\n  description: top\n"
        "- path: sub/\n  description: the sub dir\n"
        "- path: bare/\n  description: the bare dir",
    )
    top, a, b = discover_layout(tmp_path).collections
    assert (top.listed_description, top.container_description) == ("top", None)
    assert (a.listed_description, a.container_description) == (
        "the a file",
        "the sub dir",
    )
    assert (b.listed_description, b.container_description) == (None, "the bare dir")
