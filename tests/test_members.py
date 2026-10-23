"""The shared member builder and re-export pruning (spec sections 1, 2)."""

from pathlib import Path

import pytest
import yaml

from arkiv import __version__
from arkiv.archive import (
    ArchiveSpec,
    CollectionSpec,
    StalePaths,
    build_members,
    merge_contents,
    planned_deletions,
    stale_paths,
    write_directory,
)
from arkiv.readme import Readme, split_frontmatter
from arkiv.record import Record
from arkiv.schema import SchemaEntry


def recs(*contents):
    return [Record(content=c) for c in contents]


def member_text(members, name):
    data = members[name]
    if isinstance(data, Path):
        data = data.read_bytes()
    return data.decode("utf-8")


def frontmatter(members, name="README.md"):
    fm, _ = split_frontmatter(member_text(members, name))
    return yaml.safe_load(fm)


def body(members, name="README.md"):
    return split_frontmatter(member_text(members, name))[1]


def schema(members, name="schema.yaml"):
    return yaml.safe_load(member_text(members, name))


def build(tmp_path, **kw):
    kw.setdefault("frontmatter", {"name": "t"})
    kw.setdefault("body", "")
    stage = tmp_path / "stage"
    stage.mkdir(exist_ok=True)
    return build_members(ArchiveSpec(**kw), stage)


def test_jsonl_streamed_and_schema_in_one_pass(tmp_path):
    calls = []

    def gen():
        for i in range(3):
            calls.append(i)
            yield Record(content=f"r{i}", metadata={"k": "v"})

    built = build(tmp_path, collections=[CollectionSpec("a", "a.jsonl", gen())])
    assert calls == [0, 1, 2]
    jsonl = built.members["a.jsonl"]
    assert isinstance(jsonl, Path)
    assert jsonl.parent == tmp_path / "stage"
    assert jsonl.read_text(encoding="utf-8").splitlines() == [
        Record(content=f"r{i}", metadata={"k": "v"}).to_json() for i in range(3)
    ]
    assert built.record_counts == {"a": 3}
    assert built.schemas["a"].metadata_keys["k"].count == 3


def test_root_and_container_readmes_and_schemas(tmp_path):
    built = build(
        tmp_path,
        collections=[
            CollectionSpec("a", "a.jsonl", recs("x"), description="the a"),
            CollectionSpec("b", "sub/b.jsonl", recs("y", "z"), description="the b"),
        ],
        containers={"sub": Readme({"name": "sub", "description": "a dir"}, "")},
    )
    m = built.members
    assert {"README.md", "schema.yaml", "sub/README.md", "sub/schema.yaml"} <= set(m)
    assert isinstance(m["sub/b.jsonl"], Path)
    assert frontmatter(m)["contents"] == [
        {"path": "a.jsonl", "description": "the a"},
        {"path": "sub/", "description": "a dir"},
    ]
    assert frontmatter(m, "sub/README.md")["contents"] == [
        {"path": "b.jsonl", "description": "the b"}
    ]
    assert list(schema(m)) == ["a", "b"]
    assert list(schema(m, "sub/schema.yaml")) == ["b"]
    assert schema(m, "sub/schema.yaml")["b"]["record_count"] == 2
    assert "## Collections" in body(m)
    assert "## Metadata Keys" in body(m, "sub/README.md")


def test_readmeless_container_keeps_entry_and_writes_no_readme(tmp_path):
    built = build(
        tmp_path,
        collections=[CollectionSpec("b", "sub/b.jsonl", recs("y"))],
        containers={"sub": None},
    )
    assert "sub/README.md" not in built.members
    assert "sub/schema.yaml" not in built.members
    assert frontmatter(built.members)["contents"] == [{"path": "sub/"}]
    assert list(schema(built.members)) == ["b"]


def test_container_body_holds_one_block_per_collection(tmp_path):
    built = build(
        tmp_path,
        collections=[
            CollectionSpec("b", "sub/b.jsonl", recs("y")),
            CollectionSpec("c", "sub/c.jsonl", recs("z")),
        ],
        containers={"sub": Readme({"name": "sub"}, "Prose.\n")},
    )
    text = body(built.members, "sub/README.md")
    assert text.startswith("Prose.\n")
    assert text.count("<!-- arkiv:schema:begin -->") == 1
    assert text.index("## Metadata Keys: b") < text.index("## Metadata Keys: c")


def test_merge_contents_preserves_entries():
    tmpl = [
        {"path": "notes.pdf", "description": "user notes"},
        {"path": "a.jsonl", "description": "old", "extra": 1},
        {"path": "gone.jsonl"},
        {"path": "sub/", "description": "root text"},
        "a bare string",
    ]
    colls = [{"path": "a.jsonl"}, {"path": "new.jsonl", "description": "n"}]
    conts = [{"path": "sub/", "description": "d"}]
    out = merge_contents(tmpl, colls, conts, forced=False, dirs_are_containers=True)
    assert out[0] == {"path": "notes.pdf", "description": "user notes"}
    assert out[1] == {"path": "a.jsonl", "extra": 1}
    assert {"path": "gone.jsonl"} not in out
    # A kept container entry is the user's: verbatim, its description too.
    assert out[2] == {"path": "sub/", "description": "root text"}
    assert out[3] == "a bare string"
    assert out[4:] == [{"path": "new.jsonl", "description": "n"}]
    forced = merge_contents(tmpl, colls, [], forced=True, dirs_are_containers=True)
    assert forced == [tmpl[0], "a bare string"] + colls


def test_merge_contents_without_template_lists_in_order():
    colls = [{"path": "a.jsonl"}, {"path": "b.jsonl"}]
    out = merge_contents(
        None, colls, [{"path": "s/"}], forced=False, dirs_are_containers=True
    )
    assert out == colls + [{"path": "s/"}]


def test_merge_contents_keeps_slashless_container_in_place():
    out = merge_contents(
        [{"path": "sub", "x": 1}, {"path": "a.jsonl"}],
        [{"path": "a.jsonl"}],
        [{"path": "sub/", "description": "from the container README"}],
        forced=False,
        dirs_are_containers=True,
    )
    assert out == [{"path": "sub", "x": 1}, {"path": "a.jsonl"}]


def test_merge_contents_root_drops_gone_container():
    tmpl = [{"path": "old/"}, {"path": "a.jsonl"}, {"path": "plain"}]
    out = merge_contents(
        tmpl, [{"path": "a.jsonl"}], [], forced=False, dirs_are_containers=True
    )
    # "plain" names no container and has no slash: not recognizably a dir.
    assert out == [{"path": "a.jsonl"}, {"path": "plain"}]


@pytest.mark.parametrize("forced", [False, True])
def test_merge_contents_container_readme_keeps_dir_entries(forced):
    tmpl = [{"path": "deep/", "description": "d"}, {"path": "b.jsonl"}]
    out = merge_contents(
        tmpl, [{"path": "b.jsonl"}], [], forced=forced, dirs_are_containers=False
    )
    assert out[0] == {"path": "deep/", "description": "d"}
    assert out[1:] == [{"path": "b.jsonl"}]


def test_merge_contents_forced_root_drops_listed_containers():
    tmpl = [{"path": "sub"}, {"path": "keep.pdf"}]
    out = merge_contents(
        tmpl, [], [{"path": "sub/"}], forced=True, dirs_are_containers=True
    )
    assert out == [{"path": "keep.pdf"}, {"path": "sub/"}]


def test_container_readme_keeps_deeper_dir_entry(tmp_path):
    built = build(
        tmp_path,
        collections=[CollectionSpec("b", "sub/b.jsonl", recs("y"))],
        containers={
            "sub": Readme({"contents": [{"path": "deep/"}, {"path": "b.jsonl"}]}, "")
        },
    )
    contents = frontmatter(built.members, "sub/README.md")["contents"]
    assert contents == [{"path": "deep/"}, {"path": "b.jsonl"}]


def test_template_contents_round_through_build(tmp_path):
    built = build(
        tmp_path,
        collections=[CollectionSpec("a", "a.jsonl", recs("x"))],
        contents=[{"path": "notes.pdf"}, {"path": "a.jsonl", "description": "x"}],
        frontmatter={"name": "t", "contents": "ignored"},
    )
    assert frontmatter(built.members)["contents"] == [
        {"path": "notes.pdf"},
        {"path": "a.jsonl"},
    ]


def test_container_frontmatter_drops_record_count(tmp_path):
    built = build(
        tmp_path,
        collections=[CollectionSpec("b", "sub/b.jsonl", recs("y"))],
        containers={"sub": Readme({"name": "sub", "record_count": 7}, "")},
    )
    fm = frontmatter(built.members, "sub/README.md")
    assert "record_count" not in fm
    assert fm["name"] == "sub"


def test_empty_collection_written_empty(tmp_path):
    built = build(tmp_path, collections=[CollectionSpec("a", "a.jsonl", [])])
    assert built.members["a.jsonl"].read_bytes() == b""
    assert built.record_counts == {"a": 0}
    assert schema(built.members)["a"]["record_count"] == 0


def test_frontmatter_stamps(tmp_path):
    given = {"name": "t", "description": "d", "datetime": "2026", "generator": "g"}
    built = build(
        tmp_path,
        frontmatter=dict(given),
        collections=[CollectionSpec("a", "a.jsonl", recs("x"))],
    )
    fm = frontmatter(built.members)
    assert fm["arkiv_format"] == "0.3"
    assert fm["arkiv_writer"] == f"arkiv {__version__}"
    assert {k: fm[k] for k in given} == given
    assert list(fm) == [*given, "arkiv_format", "contents", "arkiv_writer"]


def test_frontmatter_stamps_in_place(tmp_path):
    built = build(
        tmp_path,
        frontmatter={"arkiv_writer": "old", "name": "t", "arkiv_format": "0.2"},
        collections=[],
    )
    fm = frontmatter(built.members)
    assert list(fm) == ["arkiv_writer", "name", "arkiv_format", "contents"]
    assert fm["contents"] == []


def test_curated_docs_reach_schema_yaml(tmp_path):
    built = build(
        tmp_path,
        collections=[
            CollectionSpec(
                "a",
                "a.jsonl",
                [Record(content="x", uri="u", metadata={"k": "v"})],
                description="coll",
                uri="x://<id>",
                field_docs={"uri": "the uri", "content": "the body"},
                key_docs={"k": SchemaEntry(type="string", count=0, description="kd")},
            )
        ],
    )
    entry = schema(built.members)["a"]
    assert entry["description"] == "coll"
    assert entry["uri"] == "x://<id>"
    # Fields render in record field order, whatever order the docs gave.
    assert list(entry["fields"]) == ["uri", "content"]
    assert entry["fields"]["uri"] == {"description": "the uri", "count": 1}
    assert entry["metadata_keys"]["k"]["description"] == "kd"


@pytest.mark.parametrize(
    "path, name",
    [
        ("../a.jsonl", "a"),
        ("a.json", "a"),
        ("b.jsonl", "a"),
        ("media/a.jsonl", "a"),
        ("site/a.jsonl", "a"),
        ("/a.jsonl", "a"),
    ],
)
def test_bad_collection_path_raises_before_writing(tmp_path, path, name):
    with pytest.raises(ValueError):
        build(tmp_path, collections=[CollectionSpec(name, path, recs("x"))])
    assert list((tmp_path / "stage").iterdir()) == []


@pytest.mark.parametrize("key", ["x.png", "media", "media/../x", "media//x"])
def test_bad_media_key_raises(tmp_path, key):
    with pytest.raises(ValueError):
        build(tmp_path, collections=[], media={key: b"x"})


def test_reserved_and_colliding_names_raise(tmp_path):
    with pytest.raises(ValueError, match="reserved"):
        build(tmp_path, collections=[CollectionSpec("site", "site.jsonl", [])])
    with pytest.raises(ValueError):
        build(
            tmp_path,
            collections=[
                CollectionSpec("a", "a.jsonl", []),
                CollectionSpec("A", "A.jsonl", []),
            ],
        )
    assert list((tmp_path / "stage").iterdir()) == []


def test_media_members_pass_through(tmp_path):
    src = tmp_path / "big.bin"
    src.write_bytes(b"123")
    built = build(
        tmp_path, collections=[], media={"media/a.png": b"x", "media/d/b.bin": src}
    )
    assert built.members["media/a.png"] == b"x"
    assert built.members["media/d/b.bin"] == src


# -- re-export pruning ------------------------------------------------------


def write(path: Path, data: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")
    return path


def previous_archive(root: Path) -> Path:
    write(
        root / "README.md",
        "---\ncontents:\n- path: a.jsonl\n- path: b.jsonl\n- path: notes.pdf\n---\n",
    )
    write(root / "a.jsonl", '{"content": "a"}\n')
    write(root / "b.jsonl", '{"content": "b"}\n')
    write(root / "media/x.png")
    write(root / "media/old/y.png")
    write(root / "notes.pdf")
    write(root / "NOTES.txt")
    write(root / "FIXITY.sha256")
    write(root / "site/index.html")
    return root


def test_stale_paths(tmp_path):
    target = previous_archive(tmp_path / "arch")
    stale = stale_paths(target, {"a.jsonl": b"", "media/x.png": b""})
    assert sorted(stale.files) == ["b.jsonl", "media/old/y.png"]
    assert stale.containers == []


def test_stale_paths_folds_case_and_normalization(tmp_path):
    """On APFS or NTFS the old name *is* the file just written: never stale."""
    target = tmp_path / "arch"
    write(target / "README.md", "---\ncontents:\n- path: Books.jsonl\n---\n")
    write(target / "Books.jsonl", "{}\n")
    write(target / "media/IMG.png")
    write(target / "media/cafe\u0301.png")  # NFD
    new = {"books.jsonl": b"", "media/img.png": b"", "media/caf\u00e9.png": b""}
    assert stale_paths(target, new).files == []


def test_stale_paths_folds_container_dirs(tmp_path):
    target = tmp_path / "arch"
    write(target / "README.md", "---\ncontents:\n- path: Sub/\n---\n")
    write(target / "Sub/b.jsonl", "{}\n")
    stale = stale_paths(target, {"sub/b.jsonl": b"{}\n"})
    assert stale == StalePaths(files=[], containers=[])


def test_stale_paths_without_readme_is_empty(tmp_path):
    target = previous_archive(tmp_path / "arch")
    (target / "README.md").unlink()
    assert stale_paths(target, {}) == StalePaths(files=[], containers=[])
    assert stale_paths(tmp_path / "missing", {}) == StalePaths([], [])


def test_stale_paths_unreadable_readme_raises(tmp_path):
    target = tmp_path / "arch"
    write(target / "README.md", "---\ncontents: 3\n---\n")
    with pytest.raises(ValueError, match="cannot be read"):
        stale_paths(target, {})


def test_stale_paths_finds_old_containers(tmp_path):
    target = tmp_path / "arch"
    write(target / "README.md", "---\ncontents:\n- path: old/\n- path: keep/\n---\n")
    write(target / "old/old.jsonl", "{}\n")
    write(target / "keep/keep.jsonl", "{}\n")
    stale = stale_paths(target, {"keep/keep.jsonl": b"{}\n"})
    assert stale.files == ["old/old.jsonl"]
    assert stale.containers == ["old"]


def test_write_directory_prunes_and_removes_empty_media_dirs(tmp_path):
    target = previous_archive(tmp_path / "arch")
    members = {"README.md": b"---\nname: n\n---\n", "a.jsonl": b"{}\n"}
    members["media/x.png"] = b"new"
    write_directory(target, members, stale_paths(target, members))
    assert not (target / "b.jsonl").exists()
    assert not (target / "media/old").exists()
    assert (target / "media/x.png").read_bytes() == b"new"
    assert (target / "a.jsonl").read_bytes() == b"{}\n"
    for kept in ("notes.pdf", "NOTES.txt", "FIXITY.sha256", "site/index.html"):
        assert (target / kept).exists(), kept
    assert not list(target.rglob(".arkiv-*"))


def test_write_directory_removes_empty_collection_dirs(tmp_path):
    target = tmp_path / "arch"
    write(target / "README.md", "---\ncontents:\n- path: deep/x/c.jsonl\n---\n")
    write(target / "deep/x/c.jsonl", "{}\n")
    members = {"README.md": b"---\nname: n\n---\n"}
    write_directory(target, members, stale_paths(target, members))
    assert not (target / "deep").exists()
    assert target.is_dir()


def test_write_directory_keeps_container_with_user_files(tmp_path):
    target = tmp_path / "arch"
    write(
        target / "README.md",
        "---\ncontents:\n- path: kept/\n- path: gone/\n---\n",
    )
    for d in ("kept", "gone"):
        write(target / d / "README.md", f"---\ncontents:\n- path: {d}.jsonl\n---\n")
        write(target / d / "schema.yaml", "{}\n")
        write(target / d / f"{d}.jsonl", "{}\n")
    write(target / "kept/prose.md", "mine")
    members = {"README.md": b"---\nname: n\n---\n"}
    stale = stale_paths(target, members)
    assert sorted(stale.containers) == ["gone", "kept"]
    write_directory(target, members, stale)
    assert not (target / "gone").exists()
    assert sorted(p.name for p in (target / "kept").iterdir()) == [
        "README.md",
        "prose.md",
        "schema.yaml",
    ]


def test_planned_deletions_are_what_write_directory_deletes(tmp_path):
    # Final review F1: the export guard names exactly the files the write
    # deletes, container README and schema.yaml included (decision 8).
    target = previous_archive(tmp_path / "arch")
    write(
        target / "README.md",
        "---\ncontents:\n- path: a.jsonl\n- path: gone/\n" "- path: kept/\n---\n",
    )
    for d in ("gone", "kept"):
        write(target / d / "README.md", f"---\ncontents:\n- path: {d}.jsonl\n---\n")
        write(target / d / "schema.yaml", "{}\n")
        write(target / d / f"{d}.jsonl", "{}\n")
    write(target / "kept/prose.md", "mine")
    members = {"README.md": b"---\nname: n\n---\n", "a.jsonl": b"{}\n"}
    stale = stale_paths(target, members)
    planned = planned_deletions(target, stale)
    before = {
        p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()
    }
    write_directory(target, members, stale)
    after = {p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}
    assert sorted(planned) == sorted(before - after)
    assert sorted(planned) == [
        "gone/README.md",
        "gone/gone.jsonl",
        "gone/schema.yaml",
        "kept/kept.jsonl",
        "media/old/y.png",
        "media/x.png",
    ]


def test_write_directory_never_deletes_through_symlinks(tmp_path):
    outside = tmp_path / "outside"
    write(outside / "b.jsonl", "keep me")
    target = tmp_path / "arch"
    target.mkdir()
    (target / "link").symlink_to(outside)
    (target / "c.jsonl").symlink_to(outside / "b.jsonl")
    stale = StalePaths(files=["link/b.jsonl", "c.jsonl"], containers=["link"])
    write_directory(target, {}, stale)
    assert (outside / "b.jsonl").read_text() == "keep me"
    assert (target / "c.jsonl").is_symlink()
    assert (target / "link").is_symlink()


@pytest.mark.parametrize("bad", ["../outside/b.jsonl", "/abs", "a/../b"])
def test_write_directory_refuses_unsafe_stale_paths_before_writing(tmp_path, bad):
    target = tmp_path / "arch"
    with pytest.raises(ValueError):
        write_directory(target, {"a.jsonl": b"{}\n"}, StalePaths([bad], []))
    with pytest.raises(ValueError):
        write_directory(target, {"a.jsonl": b"{}\n"}, StalePaths([], [bad]))
    assert not target.exists()


def test_build_then_write_round_trips_through_discover_layout(tmp_path):
    from arkiv.archive import discover_layout

    built = build(
        tmp_path,
        collections=[
            CollectionSpec("a", "a.jsonl", recs("x")),
            CollectionSpec("b", "sub/b.jsonl", recs("y")),
            CollectionSpec("c", "bare/c.jsonl", recs("z")),
        ],
        containers={"sub": Readme({"name": "sub"}, ""), "bare": None},
    )
    target = tmp_path / "out"
    write_directory(target, built.members, stale_paths(target, built.members))
    layout = discover_layout(target)
    assert [(c.name, c.path) for c in layout.collections] == [
        ("a", "a.jsonl"),
        ("b", "sub/b.jsonl"),
        ("c", "bare/c.jsonl"),
    ]
    assert set(layout.containers) == {"sub", "bare"}


@pytest.mark.parametrize(
    "key, message",
    [
        ("media/../x", "unsafe media path"),
        ("media//x", "unsafe media path"),
        ("./media/x", "unsafe media path"),
        ("README.md", "must be under media/"),
        ("media", "must be under media/"),
    ],
)
def test_one_media_path_rule(tmp_path, key, message):
    # Final review F4c: build_members and Database.export apply one rule
    # (archive.check_media_path), each with its own message.
    import sqlite3

    from arkiv import Database

    with pytest.raises(ValueError, match=message):
        build(tmp_path, collections=[], media={key: b"x"})
    db_path = tmp_path / "a.db"
    Database(db_path).close()
    conn = sqlite3.connect(str(db_path))
    conn.execute("INSERT INTO _assets VALUES (?, ?)", (key, b"x"))
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match="unsafe asset path"):
        Database(db_path, read_only=True).export(tmp_path / "out")


@pytest.mark.parametrize(
    "bad", ["../x", "../../etc/passwd", "/etc/passwd", "a\\b", "x/../y"]
)
def test_contents_template_paths_follow_the_reader_rule(tmp_path, bad):
    # Final review F5: export must not write a README its own reader
    # refuses, in the root README or in a container's.
    with pytest.raises(ValueError, match="unsafe contents path"):
        build(tmp_path, collections=[], contents=[{"path": bad}])
    with pytest.raises(ValueError, match="unsafe contents path"):
        build(
            tmp_path,
            collections=[CollectionSpec("a", "sub/a.jsonl", recs("x"))],
            containers={"sub": Readme({"contents": [{"path": bad}]}, "")},
        )


@pytest.mark.parametrize("ok", ["./notes.pdf", "notes.pdf", "docs/a.txt", "", "."])
def test_contents_template_keeps_paths_the_reader_accepts(tmp_path, ok):
    # Ruling 2: ``./notes.pdf`` normalizes like a bundle member name; the
    # bare ``.`` is the base directory, which readers ignore.
    built = build(tmp_path, collections=[], contents=[{"path": ok}])
    fm, _ = split_frontmatter(member_text(built.members, "README.md"))
    assert {"path": ok} in yaml.safe_load(fm)["contents"]
