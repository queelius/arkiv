"""Database.export on the shared member builder (spec sections 2-5).

``write_archive -> convert -> convert`` must give back the same bytes, and
an export of an archive arkiv did not write must be a fixed point of
``convert -> convert``.
"""

import json
import shutil
import sqlite3
import warnings
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

import arkiv
from arkiv import Collection, Database, write_archive
from arkiv.archive import plain_paragraph
from arkiv.database import build_database
from arkiv.errors import ArkivWarning
from arkiv.readme import split_frontmatter
from arkiv.schema import discover_schema

STAMP = "2026-10-21T12:00:00Z"
FIXTURES = Path(__file__).parent / "fixtures"


def tree_bytes(root):
    root = Path(root)
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def readme(root):
    fm, body = split_frontmatter((Path(root) / "README.md").read_text("utf-8"))
    return yaml.safe_load(fm), body


def lines(path):
    return [json.loads(x) for x in Path(path).read_text("utf-8").splitlines()]


def to_db(src, db_path, fingerprint=True):
    build_database(src, db_path, fingerprint=fingerprint)
    return db_path


def export(db_path, out, **kw):
    db = Database(db_path, read_only=True)
    try:
        db.export(out, **kw)
    finally:
        db.close()
    return out


def convert_convert(src, tmp_path, tag, **kw):
    """``convert src db`` then ``convert db <new dir>``."""
    db_path = to_db(src, tmp_path / f"{tag}.db")
    return export(db_path, tmp_path / f"{tag}-out", **kw)


def sample_collections():
    return {
        "emails": Collection(
            records=[
                {
                    "content": "hi",
                    "timestamp": "2024-01-15T10:00:00+02:00",
                    "folder": "inbox",
                },
                {"content": "yo", "metadata": {"folder": "sent", "n": 1.5}},
            ],
            description="All mail",
            uri="mail-memex://email/<message_id>",
            fields={"content": "The body"},
            keys={"folder": "Mailbox folder", "never.seen": "Documented only"},
        ),
        "notes": [{"content": "n", "timestamp": "2024-02-01"}],
        "empty": Collection(records=[]),
    }


@pytest.mark.parametrize(
    "kw",
    [
        {},
        {"nested": True},
        {"media": {"a.png": b"\x89PNG", "d/b.pdf": b"%PDF"}},
        {"nested": True, "media": {"a.png": b"\x89PNG"}},
    ],
    ids=["flat", "nested", "media", "nested-media"],
)
def test_write_archive_convert_convert_byte_identical(tmp_path, kw):
    src = tmp_path / "src"
    write_archive(
        src,
        sample_collections(),
        name="Mail",
        description="My mail",
        generator="mail-memex 1.0",
        readme_body="Written by hand.",
        frontmatter={"uri_scheme": "mail-memex"},
        datetime=STAMP,
        **kw,
    )
    out = convert_convert(src, tmp_path, "one")
    assert tree_bytes(out) == tree_bytes(src)
    # And once more, from the export.
    assert tree_bytes(convert_convert(out, tmp_path, "two")) == tree_bytes(src)


def hand_built(root):
    """An archive arkiv did not write: a README-less container, a listed
    notes.pdf, and a directory entry inside a container README."""
    root.mkdir()
    (root / "README.md").write_text(
        "---\n"
        "name: Hand\n"
        "contents:\n"
        "- path: a.jsonl\n"
        "  description: Alpha\n"
        "- path: notes.pdf\n"
        "  description: My notes\n"
        "- path: bare/\n"
        "- path: box/\n"
        "  description: A box\n"
        "---\n\n# Hand\n\nBuilt by hand.\n",
        "utf-8",
    )
    (root / "a.jsonl").write_text('{"content": "a", "metadata": {"k": 1}}\n')
    (root / "notes.pdf").write_bytes(b"%PDF")
    (root / "bare").mkdir()
    (root / "bare" / "b.jsonl").write_text('{"content": "b"}\n')
    (root / "box").mkdir()
    (root / "box" / "README.md").write_text(
        "---\nname: box\ncontents:\n- path: c.jsonl\n- path: deeper/\n---\n"
        "\nBox prose.\n",
        "utf-8",
    )
    (root / "box" / "c.jsonl").write_text('{"content": "c"}\n')
    (root / "box" / "deeper").mkdir()
    (root / "box" / "deeper" / "d.jsonl").write_text('{"content": "d"}\n')
    return root


def test_hand_built_archive_is_fixed_point(tmp_path):
    src = hand_built(tmp_path / "src")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ArkivWarning)  # the deeper/ entry
        first = convert_convert(src, tmp_path, "one")
        second = convert_convert(first, tmp_path, "two")
    assert tree_bytes(second) == tree_bytes(first)

    fm, body = readme(first)
    assert [e["path"] for e in fm["contents"]] == [
        "a.jsonl",
        "notes.pdf",
        "bare/",
        "box/",
    ]
    assert fm["contents"][1] == {"path": "notes.pdf", "description": "My notes"}
    assert fm["contents"][3] == {"path": "box/", "description": "A box"}
    assert body.lstrip().startswith("# Hand\n\nBuilt by hand.")
    assert not (first / "bare" / "README.md").exists()
    assert (first / "bare" / "b.jsonl").is_file()
    box_fm, box_body = readme(first / "box")
    assert box_fm["contents"] == [{"path": "c.jsonl"}, {"path": "deeper/"}]
    assert "Box prose." in box_body


def layout_db(tmp_path):
    """A database whose stored layout has a root-listed nested path, a
    container, a non-collection entry and a records-only collection."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "README.md").write_text(
        "---\nname: L\ncontents:\n- path: sub/data.jsonl\n- path: notes.pdf\n"
        "- path: box/\n---\n",
        "utf-8",
    )
    (src / "sub").mkdir()
    (src / "sub" / "data.jsonl").write_text('{"content": "d"}\n')
    (src / "box").mkdir()
    (src / "box" / "README.md").write_text(
        "---\nname: box\ndescription: The box\ncontents:\n- path: c.jsonl\n---\n",
        "utf-8",
    )
    (src / "box" / "c.jsonl").write_text('{"content": "c"}\n')
    db_path = to_db(src, tmp_path / "l.db")
    db = Database(db_path)
    db.insert_record("extra", "e")
    db.close()
    return db_path


def test_default_layout_follows_stored_paths(tmp_path):
    out = export(layout_db(tmp_path), tmp_path / "out")
    assert sorted(tree_bytes(out)) == [
        "README.md",
        "box/README.md",
        "box/c.jsonl",
        "box/schema.yaml",
        "extra.jsonl",
        "schema.yaml",
        "sub/data.jsonl",
    ]
    fm, _ = readme(out)
    assert fm["contents"] == [
        {"path": "sub/data.jsonl"},
        {"path": "notes.pdf"},
        {"path": "box/"},
        {"path": "extra.jsonl"},
    ]
    assert readme(out / "box")[0]["contents"] == [{"path": "c.jsonl"}]


def test_nested_and_flat_force_layout(tmp_path):
    db_path = layout_db(tmp_path)
    nested = export(db_path, tmp_path / "nested", nested=True)
    assert sorted(tree_bytes(nested)) == [
        "README.md",
        "c/README.md",
        "c/c.jsonl",
        "c/schema.yaml",
        "data/README.md",
        "data/data.jsonl",
        "data/schema.yaml",
        "extra/README.md",
        "extra/extra.jsonl",
        "extra/schema.yaml",
        "schema.yaml",
    ]
    fm, _ = readme(nested)
    assert [e["path"] for e in fm["contents"]] == [
        "notes.pdf",
        "data/",
        "c/",
        "extra/",
    ]
    assert readme(nested / "c")[0]["name"] == "c"

    flat = export(db_path, tmp_path / "flat", nested=False)
    assert sorted(tree_bytes(flat)) == [
        "README.md",
        "c.jsonl",
        "data.jsonl",
        "extra.jsonl",
        "schema.yaml",
    ]
    fm, _ = readme(flat)
    assert [e["path"] for e in fm["contents"]] == [
        "notes.pdf",
        "data.jsonl",
        "c.jsonl",
        "extra.jsonl",
    ]


def _stored_readme_db(tmp_path, readme_text):
    src = tmp_path / "src"
    src.mkdir(parents=True)
    (src / "c.jsonl").write_text('{"content": "x"}\n')
    if readme_text is not None:
        (src / "README.md").write_text(readme_text, "utf-8")
    return to_db(src, tmp_path / "s.db")


def _near_now(stamp):
    parsed = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return abs((now - parsed).total_seconds()) < 120


def test_export_keeps_generator_and_datetime(tmp_path):
    kept = _stored_readme_db(
        tmp_path / "kept",
        f"---\nname: K\ndatetime: '{STAMP}'\ngenerator: mail-memex 1.0\n---\n",
    )
    fm, _ = readme(export(kept, tmp_path / "kept-out"))
    assert fm["generator"] == "mail-memex 1.0"
    assert fm["datetime"] == STAMP
    assert fm["arkiv_writer"] == f"arkiv {arkiv.__version__}"
    assert fm["arkiv_format"] == "0.3"

    no_datetime = _stored_readme_db(
        tmp_path / "nd", "---\nname: K\ngenerator: mail-memex 1.0\n---\n"
    )
    fm, _ = readme(export(no_datetime, tmp_path / "nd-out"))
    assert fm["generator"] == "mail-memex 1.0" and _near_now(fm["datetime"])

    bare = _stored_readme_db(tmp_path / "bare", None)
    out = export(bare, tmp_path / "bare-out")
    fm, body = readme(out)
    assert fm["generator"] == f"arkiv {arkiv.__version__}"
    assert _near_now(fm["datetime"])
    # Decision 13: an empty stored body gets the plain paragraph, named by
    # the output directory when the frontmatter has no name.
    assert body.lstrip().startswith(
        plain_paragraph("bare-out", f"arkiv {arkiv.__version__}")
    )


def test_v041_archive_upgrades(tmp_path):
    # Review Focus 1. The fixture is examples/repos as arkiv 0.4.1 exported
    # it: flat, arkiv_format "0.2", generator "arkiv v0.4.1", and a
    # schema.yaml whose values were discovered then frozen into the file.
    src = tmp_path / "v041"
    shutil.copytree(FIXTURES / "v041-archive", src)
    old_fm, _ = readme(src)
    assert old_fm["arkiv_format"] == "0.2"
    # The data moves on: the old file's language values no longer hold.
    records = lines(src / "repos.jsonl")
    for record in records:
        if record["metadata"]["language"] == "R":
            record["metadata"]["language"] = "Rust"
    (src / "repos.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records), "utf-8"
    )

    with warnings.catch_warnings():
        warnings.simplefilter("error", ArkivWarning)
        out = convert_convert(src, tmp_path, "up")

    fm, _ = readme(out)
    assert fm["arkiv_format"] == "0.3"
    assert fm["generator"] == "arkiv v0.4.1"
    assert fm["datetime"] == old_fm["datetime"]
    assert fm["arkiv_writer"] == f"arkiv {arkiv.__version__}"
    assert fm["contents"] == old_fm["contents"]
    keys = yaml.safe_load((out / "schema.yaml").read_text("utf-8"))["repos"][
        "metadata_keys"
    ]
    live = discover_schema(out / "repos.jsonl")
    for key, entry in live.items():
        assert keys[key].get("values") == entry.values, key
    assert keys["language"]["values"] == ["C++", "Go", "JavaScript", "Python", "Rust"]
    assert keys["language"]["description"] == "Primary programming language"
    assert not any("value_descriptions" in k for k in keys.values())


def _media_archive(tmp_path):
    src = tmp_path / "src"
    write_archive(
        src,
        {"c": [{"content": "x"}]},
        name="M",
        description="m",
        generator="g 1",
        media={"keep.png": b"k", "drop.png": b"d"},
        datetime=STAMP,
    )
    return src


def test_reexport_prunes_media_when_in_sync(tmp_path):
    src = _media_archive(tmp_path)
    db_path = to_db(src, tmp_path / "m.db")
    conn = sqlite3.connect(str(db_path))
    conn.execute("DELETE FROM _assets WHERE path = 'media/drop.png'")
    conn.commit()
    conn.close()
    export(db_path, src)
    assert (src / "media" / "keep.png").read_bytes() == b"k"
    assert not (src / "media" / "drop.png").exists()


@pytest.mark.parametrize("fingerprint", [True, False])
def test_reexport_refuses_media_prune_when_dir_changed(tmp_path, fingerprint):
    src = _media_archive(tmp_path)
    db_path = to_db(src, tmp_path / "m.db", fingerprint=fingerprint)
    if fingerprint:
        (src / "media" / "by-hand.png").write_bytes(b"mine")
    else:
        # No stored fingerprint: the database cannot know the directory.
        conn = sqlite3.connect(str(db_path))
        conn.execute("DELETE FROM _assets WHERE path = 'media/drop.png'")
        conn.commit()
        conn.close()
    before = tree_bytes(src)
    with pytest.raises(ValueError) as exc:
        export(db_path, src)
    message = str(exc.value)
    assert ("by-hand.png" if fingerprint else "drop.png") in message
    assert "convert" in message
    assert tree_bytes(src) == before
    assert not [p for p in src.rglob("*") if p.name.startswith(".arkiv-")]


def test_reexport_keeps_user_files(tmp_path):
    # Review Focus 2, the export half (write_archive's is in
    # test_write_archive.py).
    src = tmp_path / "src"
    write_archive(
        src,
        {"old": [{"content": "o"}], "emails": [{"content": "e"}]},
        name="M",
        description="m",
        generator="g 1",
        media={"keep.png": b"k", "drop.png": b"d"},
        datetime=STAMP,
    )
    (src / "NOTES.txt").write_text("mine")
    (src / "FIXITY.sha256").write_text("stale")
    (src / "site").mkdir()
    (src / "site" / "index.html").write_text("<html>")
    (src / "notes.pdf").write_bytes(b"%PDF")
    fm, body = readme(src)
    fm["contents"].append({"path": "notes.pdf"})
    (src / "README.md").write_text(
        "---\n" + yaml.safe_dump(fm, sort_keys=False) + "---\n" + body, "utf-8"
    )
    db_path = to_db(src, tmp_path / "m.db")
    conn = sqlite3.connect(str(db_path))
    for table in ("records", "_collections", "_schema"):
        conn.execute(f"DELETE FROM {table} WHERE collection = 'old'")
    conn.execute("DELETE FROM _assets WHERE path = 'media/drop.png'")
    conn.commit()
    conn.close()

    export(db_path, src)

    assert not (src / "old.jsonl").exists()
    assert lines(src / "emails.jsonl") == [{"content": "e"}]
    assert (src / "media" / "keep.png").exists()
    assert not (src / "media" / "drop.png").exists()
    assert (src / "NOTES.txt").read_text() == "mine"
    assert (src / "FIXITY.sha256").read_text() == "stale"
    assert (src / "site" / "index.html").read_text() == "<html>"
    assert (src / "notes.pdf").read_bytes() == b"%PDF"
    assert [e["path"] for e in readme(src)[0]["contents"]] == [
        "emails.jsonl",
        "notes.pdf",
    ]
    assert not [p for p in src.iterdir() if p.name.startswith(".arkiv-")]


def _rewrite_readme(root, edit):
    fm, body = readme(root)
    edit(fm)
    (Path(root) / "README.md").write_text(
        "---\n" + yaml.safe_dump(fm, sort_keys=False) + "---\n" + body, "utf-8"
    )


def test_reexport_refuses_to_delete_a_hand_added_collection(tmp_path):
    # Final review F1: the --writable workflow. A collection file added to
    # the directory by hand (and listed) after the last convert is not in
    # the database; exporting over the directory must not delete it.
    src = tmp_path / "src"
    write_archive(
        src,
        {"notes": [{"content": "x"}]},
        name="B",
        description="d",
        generator="g",
        datetime=STAMP,
    )
    db_path = to_db(src, src / "arkiv.db")
    db = Database(db_path)
    db.insert_record("notes", "written via mcp")
    db.close()
    (src / "journal.jsonl").write_text('{"content": "my diary"}\n')
    _rewrite_readme(src, lambda fm: fm["contents"].append({"path": "journal.jsonl"}))
    before = tree_bytes(src)
    del before["arkiv.db"]
    with pytest.raises(ValueError) as exc:
        export(db_path, src)
    message = str(exc.value)
    assert "journal.jsonl" in message
    assert "convert" in message
    after = tree_bytes(src)
    del after["arkiv.db"]
    assert after == before
    assert not [p for p in src.rglob("*") if p.name.startswith(".arkiv-")]


def test_reexport_refuses_to_delete_a_container_readme_it_never_saw(tmp_path):
    # Final review F1: a stale container's README.md and schema.yaml are
    # deleted when nothing else is left in it, so they are guarded too.
    src = tmp_path / "src"
    src.mkdir()
    (src / "README.md").write_text(
        "---\ncontents:\n- path: a.jsonl\n- path: gone/\n---\nProse.\n"
    )
    (src / "a.jsonl").write_text('{"content": "a"}\n')
    (src / "gone").mkdir()
    (src / "gone" / "README.md").write_text("---\ncontents: []\n---\nMine.\n")
    (src / "gone" / "schema.yaml").write_text("{}\n")
    db_path = to_db(src, tmp_path / "g.db", fingerprint=False)
    conn = sqlite3.connect(str(db_path))
    conn.execute("DELETE FROM _readmes WHERE dir = 'gone'")
    conn.commit()
    conn.close()
    before = tree_bytes(src)
    with pytest.raises(ValueError) as exc:
        export(db_path, src)
    assert "gone/README.md" in str(exc.value)
    assert "gone/schema.yaml" in str(exc.value)
    assert tree_bytes(src) == before
    # With a matching fingerprint the same export prunes the container.
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT OR REPLACE INTO _metadata VALUES ('source_fingerprint', ?)",
        (arkiv.database._source_fingerprint(src),),
    )
    conn.commit()
    conn.close()
    export(db_path, src)
    assert not (src / "gone").exists()


def _as_v04(db_path):
    """Drop the tables 0.4 did not have, keeping everything else."""
    conn = sqlite3.connect(str(db_path))
    conn.execute("DROP TABLE _collections")
    conn.execute("DROP TABLE _readmes")
    conn.commit()
    conn.close()


def _nested_source(tmp_path):
    src = tmp_path / "src"
    (src / "mail").mkdir(parents=True)
    (src / "README.md").write_text(
        "---\nname: Old\ncontents:\n- path: mail/\n- path: notes.jsonl\n---\n"
        "Prose.\n"
    )
    (src / "notes.jsonl").write_text('{"content": "n"}\n')
    (src / "mail" / "README.md").write_text(
        "---\nname: mail\ncontents:\n- path: email.jsonl\n---\nMail prose.\n"
    )
    (src / "mail" / "email.jsonl").write_text('{"content": "hi"}\n')
    return src


def test_v04_db_refuses_to_flatten_its_nested_source(tmp_path):
    # Final review F3: a database with no stored layout (0.4) cannot place
    # mail/email.jsonl, so the default-layout export would move it to the
    # root and delete mail/README.md. It refuses instead.
    src = _nested_source(tmp_path)
    db_path = to_db(src, tmp_path / "old.db")
    _as_v04(db_path)
    before = tree_bytes(src)
    with pytest.raises(ValueError) as exc:
        export(db_path, src)
    message = str(exc.value)
    assert "mail/email.jsonl" in message
    assert "--flat" in message and "--nested" in message
    assert f"arkiv convert {src}" in message
    assert tree_bytes(src) == before
    assert not [p for p in src.rglob("*") if p.name.startswith(".arkiv-")]


def test_v04_db_with_an_explicit_layout_exports_over_its_source(tmp_path):
    # Final review F3: an explicit layout is the user's choice; the F1
    # fingerprint guard still applies, and here the directory is in sync.
    src = _nested_source(tmp_path)
    db_path = to_db(src, tmp_path / "old.db")
    _as_v04(db_path)
    export(db_path, src, nested=False)
    assert lines(src / "email.jsonl") == [{"content": "hi"}]
    assert not (src / "mail" / "email.jsonl").exists()
    assert not (src / "mail").exists()


def test_v04_db_exports_over_its_flat_source(tmp_path):
    # Final review F3: nothing moves or is deleted, so nothing is refused.
    src = tmp_path / "src"
    src.mkdir()
    (src / "README.md").write_text("---\ncontents:\n- path: a.jsonl\n---\n")
    (src / "a.jsonl").write_text('{"content": "a"}\n')
    db_path = to_db(src, tmp_path / "old.db")
    _as_v04(db_path)
    db = Database(db_path)
    db.insert_record("a", "b")
    db.close()
    # The writable open re-created the tables, empty: still no stored layout.
    conn = sqlite3.connect(str(db_path))
    assert conn.execute("SELECT COUNT(*) FROM _collections").fetchone()[0] == 0
    conn.close()
    export(db_path, src)
    assert [r["content"] for r in lines(src / "a.jsonl")] == ["a", "b"]


def test_since_until_skips_empty_and_counts_filtered(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "old.jsonl").write_text(
        '{"timestamp": "2020-01-01", "content": "ancient", "metadata": {"k": 1}}\n'
    )
    (src / "new.jsonl").write_text(
        '{"timestamp": "2020-01-01", "metadata": {"gone": true, "tag": "a"}}\n'
        '{"timestamp": "2024-06-01", "metadata": {"tag": "b"}}\n'
        '{"timestamp": "2024-07-01", "metadata": {"tag": "c"}}\n'
    )
    db_path = to_db(src, tmp_path / "t.db")
    db = Database(db_path, read_only=True)
    statements = []
    db.conn.set_trace_callback(statements.append)
    out = tmp_path / "out"
    db.export(out, since="2024-01-01")
    db.close()

    assert sorted(tree_bytes(out)) == ["README.md", "new.jsonl", "schema.yaml"]
    assert [e["path"] for e in readme(out)[0]["contents"]] == ["new.jsonl"]
    schema = yaml.safe_load((out / "schema.yaml").read_text("utf-8"))
    assert list(schema) == ["new"]
    assert schema["new"]["record_count"] == 2
    assert schema["new"]["metadata_keys"] == {
        "tag": {"type": "string", "count": 2, "values": ["b", "c"]}
    }
    # One pass: the kept collection's records are read once, and the
    # skipped one never.
    reads = [s for s in statements if "FROM records" in s and "COUNT" not in s]
    reads = [s for s in reads if "DISTINCT" not in s]
    assert len(reads) == 1


def _crafted(tmp_path, sql, params=()):
    db_path = tmp_path / "x.db"
    Database(db_path).close()
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO records (collection, content, metadata) VALUES (?, ?, ?)",
        ("c", "ok", None),
    )
    conn.execute(sql, params)
    conn.commit()
    conn.close()
    return db_path


@pytest.mark.parametrize(
    "sql, params",
    [
        (
            "INSERT INTO _metadata VALUES ('readme_frontmatter', ?)",
            ("contents:\n- path: 5\n",),
        ),
        ("INSERT INTO _metadata VALUES ('readme_body', ?)", (b"\x00body",)),
        ("INSERT INTO records (collection, content) VALUES ('c', ?)", (b"blob",)),
        ("INSERT INTO records (collection, timestamp) VALUES ('c', ?)", (b"2024",)),
        ("INSERT INTO records (collection, metadata) VALUES ('c', ?)", ("[1, 2]",)),
        ("INSERT INTO records (collection, metadata) VALUES ('c', ?)", ("{oops",)),
        ("INSERT INTO _assets VALUES (?, ?)", ("README.md", b"pwned")),
        (
            "INSERT INTO _collections (collection, path, fields) VALUES ('c', ?, ?)",
            ("c.jsonl", "[1]"),
        ),
        (
            "INSERT INTO _schema (collection, key_path, type, count, "
            "value_descriptions) VALUES ('c', 'k', 'string', 1, ?)",
            ('["x"]',),
        ),
        (
            "INSERT INTO _metadata VALUES ('readme_frontmatter', ?)",
            ("contents: {a: 1}\n",),
        ),
        ("INSERT INTO records (collection, metadata) VALUES ('c', ?)", (b"{}",)),
        (
            "INSERT INTO _collections (collection, path, fields) VALUES ('c', ?, ?)",
            ("c.jsonl", "{oops"),
        ),
        ("INSERT INTO _assets VALUES (?, ?)", ("media/a.png", "text")),
        ("INSERT INTO records (collection, content) VALUES (?, 'x')", (None,)),
    ],
    ids=[
        "contents-path",
        "blob-body",
        "blob-content",
        "blob-timestamp",
        "metadata-array",
        "metadata-invalid",
        "asset-outside-media",
        "fields-not-object",
        "value-descriptions-not-object",
        "contents-not-list",
        "blob-metadata",
        "fields-invalid-json",
        "asset-text-content",
        "null-collection",
    ],
)
def test_crafted_db_raises_value_error(tmp_path, sql, params):
    db_path = _crafted(tmp_path, sql, params)
    out = tmp_path / "out"
    with pytest.raises(ValueError):
        export(db_path, out)
    assert not out.exists()


@pytest.mark.parametrize("vintage", ["0.4", "0.3"])
def test_old_db_read_only_export(tmp_path, vintage):
    # Review Focus 5: a database from before _collections, _readmes and
    # _schema.value_descriptions, opened read-only (so never migrated). The
    # "0.3" shape also lacks timestamp_original and _assets.
    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(str(db_path))
    ts_original = ", timestamp_original TEXT" if vintage == "0.4" else ""
    conn.executescript(f"""
        CREATE TABLE records (id INTEGER PRIMARY KEY, collection TEXT,
            mimetype TEXT, uri TEXT, content TEXT, timestamp TEXT{ts_original},
            metadata JSON);
        CREATE TABLE _schema (collection TEXT, key_path TEXT, type TEXT,
            count INTEGER, sample_values TEXT, description TEXT);
        CREATE TABLE _metadata (key TEXT PRIMARY KEY, value TEXT);
        """)
    if vintage == "0.4":
        conn.execute("CREATE TABLE _assets (path TEXT PRIMARY KEY, content BLOB)")
        conn.execute("INSERT INTO _assets VALUES ('media/a.png', ?)", (b"png",))
    conn.executemany(
        "INSERT INTO records (collection, content, timestamp, metadata) "
        "VALUES (?, ?, ?, ?)",
        [
            ("zeta", "z", "2024-01-01", '{"k": "v"}'),
            ("alpha", "a", None, None),
        ],
    )
    conn.execute(
        "INSERT INTO _schema VALUES ('zeta', 'k', 'string', 1, '[\"old\"]', 'Key')"
    )
    conn.execute(
        "INSERT INTO _metadata VALUES ('readme_frontmatter', ?)",
        ("name: Old\ngenerator: arkiv v0.4.1\narkiv_format: '0.2'\n",),
    )
    conn.commit()
    conn.close()

    out = export(db_path, tmp_path / "out")
    fm, _ = readme(out)
    assert fm["generator"] == "arkiv v0.4.1" and fm["arkiv_format"] == "0.3"
    assert [e["path"] for e in fm["contents"]] == ["alpha.jsonl", "zeta.jsonl"]
    assert lines(out / "zeta.jsonl") == [
        {"content": "z", "timestamp": "2024-01-01", "metadata": {"k": "v"}}
    ]
    keys = yaml.safe_load((out / "schema.yaml").read_text("utf-8"))["zeta"][
        "metadata_keys"
    ]
    assert keys == {
        "k": {"type": "string", "count": 1, "values": ["v"], "description": "Key"}
    }
    assert (out / "media" / "a.png").exists() == (vintage == "0.4")


def test_export_refuses_reserved_collection(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "media.jsonl").write_text('{"content": "m"}\n')
    with pytest.warns(ArkivWarning, match="media"):
        db_path = to_db(src, tmp_path / "r.db")
    with pytest.raises(ValueError, match="'media'.*reserved"):
        export(db_path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_export_edge_cases(tmp_path):
    db_path = tmp_path / "e.db"
    db = Database(db_path)
    db.insert_record("c", "x")
    db.conn.execute(
        "INSERT INTO _collections (collection, description) VALUES ('c', 'About c')"
    )
    db.conn.execute("INSERT INTO _assets VALUES ('media/empty.bin', NULL)")
    db.conn.commit()
    db.close()
    # nested=True generates a container README carrying the description.
    out = export(db_path, tmp_path / "out", nested=True)
    assert readme(out / "c")[0] == {
        "name": "c",
        "description": "About c",
        "arkiv_format": "0.3",
        "contents": [{"path": "c.jsonl", "description": "About c"}],
        "arkiv_writer": f"arkiv {arkiv.__version__}",
    }
    # A NULL asset is an empty file.
    assert (out / "media" / "empty.bin").read_bytes() == b""
    # A file where the directory should be.
    (tmp_path / "file").write_text("x")
    with pytest.raises(ValueError, match="not a directory"):
        export(db_path, tmp_path / "file")
    assert (tmp_path / "file").read_text() == "x"


def test_old_db_contents_descriptions_survive_export(tmp_path):
    # Coordinator ruling on Task 9 concern 2: a collection with no
    # _collections row takes its description from the stored root contents
    # entry naming it (`<name>.jsonl`, else 0.4 nested-style `<name>/`), as
    # 0.4.1's export did; dropping it would lose data on upgrade.
    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE records (id INTEGER PRIMARY KEY, collection TEXT,
            mimetype TEXT, uri TEXT, content TEXT, timestamp TEXT,
            timestamp_original TEXT, metadata JSON);
        CREATE TABLE _schema (collection TEXT, key_path TEXT, type TEXT,
            count INTEGER, sample_values TEXT, description TEXT, example TEXT);
        CREATE TABLE _metadata (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE _assets (path TEXT PRIMARY KEY, content BLOB);
        """)
    conn.executemany(
        "INSERT INTO records (collection, content) VALUES (?, ?)",
        [("a", "x"), ("b", "y"), ("c", "z")],
    )
    conn.execute(
        "INSERT INTO _metadata VALUES ('readme_frontmatter', ?)",
        (
            "name: Old\ncontents:\n- path: a.jsonl\n  description: A\n"
            "- path: b/\n  description: B\n",
        ),
    )
    conn.commit()
    conn.close()

    out = export(db_path, tmp_path / "out")
    schema = yaml.safe_load((out / "schema.yaml").read_text("utf-8"))
    assert schema["a"]["description"] == "A"
    assert schema["b"]["description"] == "B"
    assert "description" not in schema["c"]
    assert readme(out)[0]["contents"] == [
        {"path": "a.jsonl", "description": "A"},
        {"path": "b.jsonl", "description": "B"},
        {"path": "c.jsonl"},
    ]


def test_stored_row_keeps_its_own_description(tmp_path):
    # A _collections row with no description stays without one, even when
    # the stored contents entry has text (the row is the database's truth).
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.jsonl").write_text('{"content": "x"}\n')
    db_path = to_db(src, tmp_path / "a.db")
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO _metadata VALUES ('readme_frontmatter', ?)",
        ("contents:\n- path: a.jsonl\n  description: Stale\n",),
    )
    conn.commit()
    conn.close()
    out = export(db_path, tmp_path / "out")
    assert readme(out)[0]["contents"] == [{"path": "a.jsonl"}]


def test_generated_container_readme_is_one_rule(tmp_path):
    # Final review F4a: write_archive(nested=True) and export(nested=True) of
    # a database with no stored layout build the same container README.
    ts = "2024-01-01T00:00:00.000000Z"
    out = tmp_path / "wa"
    write_archive(
        out,
        {
            "c": Collection(
                records=[{"mimetype": "text/plain", "content": "x", "timestamp": ts}],
                description="About c",
            )
        },
        name="N",
        description="d",
        generator="g",
        nested=True,
        datetime=STAMP,
    )
    db_path = tmp_path / "e.db"
    db = Database(db_path)
    db.insert_record("c", "x", timestamp=ts)
    db.conn.execute(
        "INSERT INTO _collections (collection, description) VALUES ('c', 'About c')"
    )
    db.conn.commit()
    db.close()
    exported = export(db_path, tmp_path / "ex", nested=True)
    assert (exported / "c" / "README.md").read_bytes() == (
        out / "c" / "README.md"
    ).read_bytes()
    assert (exported / "c" / "schema.yaml").read_bytes() == (
        out / "c" / "schema.yaml"
    ).read_bytes()


def test_export_refuses_a_stored_contents_path_its_reader_refuses(tmp_path):
    # Final review F5: a crafted stored README listing ../../etc/passwd used
    # to export, giving an archive the next convert refuses.
    src = tmp_path / "src"
    write_archive(
        src, {"n": [{"content": "x"}]}, name="A", description="d", generator="g"
    )
    db_path = to_db(src, tmp_path / "a.db")
    conn = sqlite3.connect(str(db_path))
    (fm,) = conn.execute(
        "SELECT value FROM _metadata WHERE key = 'readme_frontmatter'"
    ).fetchone()
    fm = fm.replace("contents:\n", "contents:\n- path: ../../etc/passwd\n", 1)
    conn.execute(
        "UPDATE _metadata SET value = ? WHERE key = 'readme_frontmatter'", (fm,)
    )
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match="unsafe contents path"):
        export(db_path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_export_does_not_prune_a_hand_written_readme_dir(tmp_path):
    # Final review F7, the export half: no contents key, no previous archive.
    src = tmp_path / "src"
    write_archive(
        src, {"n": [{"content": "x"}]}, name="A", description="d", generator="g"
    )
    db_path = to_db(src, tmp_path / "a.db", fingerprint=False)
    out = tmp_path / "out"
    out.mkdir()
    (out / "README.md").write_text("# Mine\n")
    (out / "diary.jsonl").write_text('{"content": "mine"}\n')
    (out / "media").mkdir()
    (out / "media" / "photo.png").write_bytes(b"png")
    export(db_path, out)
    assert (out / "diary.jsonl").exists()
    assert (out / "media" / "photo.png").exists()
    assert lines(out / "n.jsonl") == [{"content": "x"}]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_schema_is_a_fixed_point_for_non_finite_numbers(tmp_path, value):
    # Final review F8: discovery sees exactly what the JSONL holds (the
    # _json_safe string), so the first export already says "nan".
    src = tmp_path / "src"
    write_archive(
        src,
        {"x": [{"metadata": {"v": value}}]},
        name="N",
        description="d",
        generator="g",
        datetime=STAMP,
    )
    first = convert_convert(src, tmp_path, "a")
    second = convert_convert(first, tmp_path, "b")
    assert tree_bytes(first) == tree_bytes(src)
    assert tree_bytes(second) == tree_bytes(first)


def test_schema_is_a_fixed_point_for_a_nan_token_in_jsonl(tmp_path):
    # Final review F8: a hand-made JSONL with a NaN token (json.loads reads
    # it) is stored as a float; the first export writes "nan" and must
    # describe it as the string it wrote.
    src = tmp_path / "src"
    src.mkdir()
    (src / "x.jsonl").write_text('{"metadata": {"v": NaN}}\n')
    first = export(to_db(src, tmp_path / "1.db"), tmp_path / "first")
    second = export(to_db(first, tmp_path / "2.db"), tmp_path / "second")
    assert (first / "x.jsonl").read_text() == '{"metadata": {"v": "nan"}}\n'
    keys = yaml.safe_load((first / "schema.yaml").read_text())["x"]["metadata_keys"]
    assert keys["v"]["type"] == "string"
    assert keys["v"]["values"] == ["nan"]
    for name in ("schema.yaml", "README.md", "x.jsonl"):
        assert (second / name).read_bytes() == (first / name).read_bytes(), name
