"""write_archive, the producer function (spec section 2)."""

import json
import tarfile
import warnings
import zipfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

import arkiv
from arkiv import ArchiveResult, Collection, Database, write_archive
from arkiv.archive import RECOMMENDED_MEDIA_MIMETYPES, plain_paragraph
from arkiv.errors import ArkivWarning
from arkiv.readme import split_frontmatter
from arkiv.render import BEGIN_SENTINEL, END_SENTINEL

STAMP = "2026-10-21T12:00:00Z"
COMMON = dict(name="Mail", description="My mail", generator="mail-memex 1.0")


def write(path, collections=None, **kw):
    for k, v in COMMON.items():
        kw.setdefault(k, v)
    kw.setdefault("datetime", STAMP)
    if collections is None:
        collections = {"emails": [{"content": "hello"}, {"content": "world"}]}
    return write_archive(path, collections, **kw)


def readme(root):
    fm, body = split_frontmatter((Path(root) / "README.md").read_text("utf-8"))
    return yaml.safe_load(fm), body


def lines(path):
    return [json.loads(x) for x in Path(path).read_text("utf-8").splitlines()]


def tree_bytes(root):
    root = Path(root)
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_minimal_directory_archive(tmp_path):
    out = tmp_path / "arc"
    result = write(out)
    assert isinstance(result, ArchiveResult)
    assert result.path == out and result.form == "directory"
    fm, _ = readme(out)
    assert list(fm) == [
        "name",
        "description",
        "datetime",
        "generator",
        "arkiv_format",
        "contents",
        "arkiv_writer",
    ]
    assert fm["datetime"] == STAMP
    assert fm["name"] == "Mail" and fm["generator"] == "mail-memex 1.0"
    assert fm["arkiv_format"] == "0.3"
    assert fm["arkiv_writer"] == f"arkiv {arkiv.__version__}"
    assert fm["contents"] == [{"path": "emails.jsonl"}]
    assert lines(out / "emails.jsonl") == [{"content": "hello"}, {"content": "world"}]
    assert (out / "schema.yaml").is_file()


def test_datetime_defaults_to_now(tmp_path):
    out = tmp_path / "arc"
    write_archive(out, {"a": [{"content": "x"}]}, **COMMON)
    stamp = readme(out)[0]["datetime"]
    parsed = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    assert (
        abs(
            (
                datetime.now(timezone.utc) - parsed.replace(tzinfo=timezone.utc)
            ).total_seconds()
        )
        < 120
    )


def test_body_opens_with_plain_paragraph(tmp_path):
    out = tmp_path / "arc"
    write(out, readme_body="Notes by hand.")
    _, body = readme(out)
    first, rest = body.lstrip().split("\n\n", 1)
    assert first == plain_paragraph("Mail", "mail-memex 1.0")
    assert "mail-memex 1.0" in first and "Mail" in first
    assert ".jsonl" in first and "text editor" in first
    assert "\n" not in first  # one paragraph
    assert rest.lstrip().startswith("Notes by hand.")
    begin, end = body.index(BEGIN_SENTINEL), body.index(END_SENTINEL)
    assert body.index("Notes by hand.") < begin < end
    assert "emails" in body[begin:end]


def test_plain_paragraph_has_no_em_dash():
    assert "\u2014" not in plain_paragraph("X", "y 1")


def test_frontmatter_extra_collision_raises(tmp_path):
    for key in (
        "name",
        "description",
        "datetime",
        "generator",
        "arkiv_format",
        "contents",
        "arkiv_writer",
    ):
        with pytest.raises(ValueError, match=key):
            write(tmp_path / "arc", frontmatter={key: "x"})
    assert not (tmp_path / "arc").exists()


def test_frontmatter_extra_kept(tmp_path):
    out = tmp_path / "arc"
    write(out, frontmatter={"uri_scheme": "mail-memex"})
    fm, _ = readme(out)
    assert fm["uri_scheme"] == "mail-memex"
    assert set(fm) == {
        "name",
        "description",
        "datetime",
        "generator",
        "uri_scheme",
        "arkiv_format",
        "contents",
        "arkiv_writer",
    }


def test_records_normalized_to_known_fields(tmp_path):
    out = tmp_path / "arc"
    write(
        out,
        {"c": [{"content": "x", "mimetype": "text/plain", "folder": "inbox"}]},
    )
    assert lines(out / "c.jsonl") == [
        {"mimetype": "text/plain", "content": "x", "metadata": {"folder": "inbox"}}
    ]


def test_python_values_become_strict_json(tmp_path):
    def boom(token):
        raise AssertionError(f"non-strict JSON token {token}")

    ts = datetime(2024, 3, 5, 12, 30, tzinfo=timezone.utc)
    out = tmp_path / "arc"
    write(
        out,
        {
            "c": [
                {
                    "content": "x",
                    "timestamp": ts,
                    "metadata": {
                        "when": ts,
                        "amount": Decimal("1.5"),
                        "x": float("nan"),
                    },
                }
            ]
        },
    )
    for line in (out / "c.jsonl").read_text("utf-8").splitlines():
        json.loads(line, parse_constant=boom)
    (rec,) = lines(out / "c.jsonl")
    assert rec["metadata"]["amount"] == "1.5" and rec["metadata"]["x"] == "nan"
    assert rec["metadata"]["when"] == str(ts)
    # The schema describes what the JSONL holds, not the Python types.
    schema = yaml.safe_load((out / "schema.yaml").read_text("utf-8"))
    assert schema["c"]["metadata_keys"]["amount"]["type"] == "string"
    db = Database(tmp_path / "a.db")
    db.import_directory(out)
    row = db.conn.execute("SELECT timestamp FROM records").fetchone()
    db.close()
    assert row["timestamp"] == "2024-03-05T12:30:00.000000Z"


def test_non_object_record_raises(tmp_path):
    with pytest.raises(ValueError, match="record"):
        write(tmp_path / "arc", {"c": [["not", "an", "object"]]})
    assert not (tmp_path / "arc").exists()


def test_generator_failure_leaves_no_stage_dir(tmp_path):
    def gen():
        yield {"content": "ok"}
        raise RuntimeError("source died")

    out = tmp_path / "arc"
    with pytest.raises(RuntimeError, match="source died"):
        write(out, {"c": gen()})
    assert not out.exists()  # created by this call, empty again

    # Into an existing directory: no stage dir, nothing else changes.
    out.mkdir()
    (out / "mine.txt").write_text("keep")
    with pytest.raises(RuntimeError):
        write(out, {"c": gen()})
    assert sorted(p.name for p in out.iterdir()) == ["mine.txt"]


def test_failure_in_bundle_leaves_nothing(tmp_path):
    def gen():
        raise RuntimeError("source died")
        yield  # pragma: no cover

    with pytest.raises(RuntimeError):
        write(tmp_path / "sub" / "x.zip", {"c": gen()})
    assert not (tmp_path / "sub").exists()
    tmp_path.joinpath("sub").mkdir()
    with pytest.raises(RuntimeError):
        write(tmp_path / "sub" / "x.zip", {"c": gen()})
    assert list((tmp_path / "sub").iterdir()) == []


def test_nested_layout(tmp_path):
    out = tmp_path / "arc"
    write(
        out,
        {
            "emails": Collection(records=[{"content": "a"}], description="All mail"),
            "notes": [{"content": "n"}],
        },
        nested=True,
    )
    assert (out / "emails" / "emails.jsonl").is_file()
    assert (out / "notes" / "notes.jsonl").is_file()
    assert not (out / "emails.jsonl").exists()
    fm, _ = readme(out / "emails")
    assert fm["name"] == "emails" and fm["description"] == "All mail"
    assert "description" not in readme(out / "notes")[0]
    root_fm, _ = readme(out)
    assert [e["path"] for e in root_fm["contents"]] == ["emails/", "notes/"]
    # And it reads back as two collections.
    db = Database(tmp_path / "a.db")
    db.import_directory(out)
    counts = dict(
        db.conn.execute("SELECT collection, COUNT(*) FROM records GROUP BY 1")
    )
    db.close()
    assert counts == {"emails": 1, "notes": 1}


@pytest.mark.parametrize(
    "names",
    [["media"], ["site"], ["Media"], ["a", "A"], ["con"], [".hidden"], ["a/b"], [""]],
)
def test_reserved_and_colliding_names_raise(tmp_path, names):
    out = tmp_path / "arc"
    with pytest.raises(ValueError):
        write(out, {n: [{"content": "x"}] for n in names})
    assert not out.exists()


@pytest.mark.parametrize(
    "key", ["../x.png", "/abs.png", "a//b.png", "a\\b.png", "", ".", "d/", "a/../b"]
)
def test_unsafe_media_key_raises(tmp_path, key):
    out = tmp_path / "arc"
    with pytest.raises(ValueError):
        write(out, media={key: b"x"})
    assert not out.exists()


def test_media_bytes_and_path_values(tmp_path):
    src = tmp_path / "src.bin"
    src.write_bytes(b"\x89PNG-from-path")
    out = tmp_path / "arc"
    write(out, media={"a.png": b"\x89PNG-bytes", "sub/b.png": src})
    assert (out / "media" / "a.png").read_bytes() == b"\x89PNG-bytes"
    assert (out / "media" / "sub" / "b.png").read_bytes() == b"\x89PNG-from-path"
    # str paths work too; a missing file is refused before anything is written.
    out2 = tmp_path / "arc2"
    write(out2, media={"c.png": str(src)})
    assert (out2 / "media" / "c.png").read_bytes() == b"\x89PNG-from-path"
    with pytest.raises(FileNotFoundError):
        write(tmp_path / "arc3", media={"d.png": tmp_path / "missing"})
    assert not (tmp_path / "arc3").exists()


@pytest.mark.parametrize(
    "name, form",
    [("x.zip", "zip"), ("x.tar.gz", "tar.gz"), ("x.tgz", "tar.gz")],
)
def test_bundle_forms(tmp_path, name, form):
    out = tmp_path / "deep" / name
    result = write(out, media={"a.png": b"png"})
    assert result.form == form and result.path == out
    if form == "zip":
        with zipfile.ZipFile(out) as z:
            names = set(z.namelist())
    else:
        with tarfile.open(out) as t:
            names = set(t.getnames())
    assert {"README.md", "schema.yaml", "emails.jsonl", "media/a.png"} <= names
    assert sorted(p.name for p in out.parent.iterdir()) == [name]


@pytest.mark.parametrize("name", ["x.jsonl", "x.jsonl.gz"])
def test_jsonl_target_raises(tmp_path, name):
    with pytest.raises(ValueError):
        write(tmp_path / name)
    assert list(tmp_path.iterdir()) == []


def archive_tree(path):
    path = Path(path)
    if path.is_dir():
        return tree_bytes(path)
    return {"bundle": path.read_bytes()}


def test_reproducible(tmp_path):
    media = {"a.png": b"png", "d/b.png": b"png2"}
    colls = lambda: {  # noqa: E731
        "emails": Collection(
            records=iter([{"content": "a", "k": 1}]), description="d", uri="m://<id>"
        ),
        "notes": iter([{"content": "n"}]),
    }
    for name in ("dir", "a.zip", "a.tar.gz"):
        first, second = tmp_path / "one" / name, tmp_path / "two" / name
        write(first, colls(), media=media)
        write(second, colls(), media=media)
        assert archive_tree(first) == archive_tree(second)
    assert not [p for p in tmp_path.rglob("*") if p.name.startswith(".arkiv-")]
    # Same directory twice.
    again = tmp_path / "one" / "dir"
    before = archive_tree(again)
    write(again, colls(), media=media)
    assert archive_tree(again) == before
    assert not [p for p in tmp_path.rglob("*") if p.name.startswith(".arkiv-")]


def test_reexport_keeps_user_files(tmp_path):
    out = tmp_path / "arc"
    write(
        out,
        {"old": [{"content": "o"}], "emails": [{"content": "e"}]},
        media={"keep.png": b"k", "drop.png": b"d"},
    )
    (out / "NOTES.txt").write_text("mine")
    (out / "FIXITY.sha256").write_text("stale")
    (out / "site").mkdir()
    (out / "site" / "index.html").write_text("<html>")
    (out / "notes.pdf").write_bytes(b"%PDF")
    fm, body = readme(out)
    fm["contents"].append({"path": "notes.pdf"})
    (out / "README.md").write_text(
        "---\n" + yaml.safe_dump(fm, sort_keys=False) + "---\n" + body, "utf-8"
    )

    write(out, {"emails": [{"content": "e2"}]}, media={"keep.png": b"k"})

    assert not (out / "old.jsonl").exists()
    assert lines(out / "emails.jsonl") == [{"content": "e2"}]
    assert (out / "media" / "keep.png").exists()
    assert not (out / "media" / "drop.png").exists()
    assert (out / "NOTES.txt").read_text() == "mine"
    assert (out / "FIXITY.sha256").read_text() == "stale"
    assert (out / "site" / "index.html").read_text() == "<html>"
    assert (out / "notes.pdf").read_bytes() == b"%PDF"
    assert not [p for p in out.iterdir() if p.name.startswith(".arkiv-")]


def test_record_counts(tmp_path):
    def gen():
        for i in range(5):
            yield {"content": str(i)}

    result = write(
        tmp_path / "arc", {"a": gen(), "b": Collection(records=[]), "c": [{"x": 1}]}
    )
    assert dict(result.record_counts) == {"a": 5, "b": 0, "c": 1}
    assert (tmp_path / "arc" / "b.jsonl").read_bytes() == b""


def test_collection_docs_reach_schema(tmp_path):
    out = tmp_path / "arc"
    write(
        out,
        {
            "emails": Collection(
                records=[{"content": "a", "folder": "inbox"}],
                description="All mail",
                uri="mail-memex://email/<message_id>",
                fields={"content": "The body"},
                keys={"folder": "Mailbox folder", "never.seen": "Documented only"},
            )
        },
    )
    schema = yaml.safe_load((out / "schema.yaml").read_text("utf-8"))["emails"]
    assert schema["description"] == "All mail"
    assert schema["uri"] == "mail-memex://email/<message_id>"
    assert schema["fields"]["content"]["description"] == "The body"
    assert schema["metadata_keys"]["folder"]["description"] == "Mailbox folder"
    assert schema["metadata_keys"]["folder"]["count"] == 1
    assert schema["metadata_keys"]["never.seen"]["description"] == "Documented only"
    fm, _ = readme(out)
    assert fm["contents"] == [{"path": "emails.jsonl", "description": "All mail"}]


def test_round_trip_through_database(tmp_path):
    out = tmp_path / "arc"
    write(out, {"emails": [{"content": "a"}]})
    db = Database(tmp_path / "a.db")
    with warnings.catch_warnings():
        warnings.simplefilter("error", ArkivWarning)
        db.import_directory(out)
    assert db.conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1
    db.close()


def test_recommended_media_mimetypes_tuple():
    assert isinstance(RECOMMENDED_MEDIA_MIMETYPES, tuple)
    assert RECOMMENDED_MEDIA_MIMETYPES == (
        "image/png",
        "image/jpeg",
        "image/svg+xml",
        "application/pdf",
        "audio/flac",
        "audio/wav",
        "video/mp4",
        "text/plain",
        "text/markdown",
    )
    assert len(set(RECOMMENDED_MEDIA_MIMETYPES)) == len(RECOMMENDED_MEDIA_MIMETYPES)
    assert all(m == m.lower() for m in RECOMMENDED_MEDIA_MIMETYPES)


def test_public_exports():
    for name in ("write_archive", "Collection", "ArchiveResult", "ArkivWarning"):
        assert name in arkiv.__all__ and hasattr(arkiv, name)


@pytest.mark.parametrize(
    "extra",
    [{"p": Path("/tmp/x")}, {"o": object()}, {1: "x"}, {"nested": {"p": Path("x")}}],
)
def test_unserializable_frontmatter_extra_raises(tmp_path, extra):
    out = tmp_path / "arc"
    with pytest.raises(ValueError, match=str(next(iter(extra)))):
        write(out, frontmatter=extra)
    assert not out.exists()


def test_frontmatter_extra_rich_values_round_trip(tmp_path):
    out = tmp_path / "arc"
    extras = {"tags": ["a", "b"], "meta": {"n": 1, "ok": True}, "when": "2026-01-01"}
    write(out, frontmatter=extras)
    fm, _ = readme(out)
    assert {k: fm[k] for k in extras} == extras
    from arkiv.readme import parse_readme

    assert parse_readme(out / "README.md").frontmatter == fm


def test_broken_existing_readme_raises_before_any_record(tmp_path):
    out = tmp_path / "arc"
    out.mkdir()
    (out / "README.md").write_text("---\ncontents: [unclosed\n---\n")
    pulled = []

    def gen():
        for i in range(3):
            pulled.append(i)
            yield {"content": str(i)}

    with pytest.raises(ValueError, match="cannot be read"):
        write(out, {"c": gen()})
    assert pulled == []
    assert sorted(p.name for p in out.iterdir()) == ["README.md"]


def test_reexport_prunes_database_files_in_media(tmp_path):
    # Final review F2: media/viewer.db is content (import_assets stores it),
    # so a re-export without it must delete it, or the next convert brings
    # it back.
    out = tmp_path / "arc"
    write(out, media={"viewer.db": b"sqlite-ish", "x.sqlite3": b"s", "x.png": b"p"})
    assert (out / "media" / "viewer.db").read_bytes() == b"sqlite-ish"
    write(out, media={"x.png": b"p"})
    assert sorted(p.name for p in (out / "media").iterdir()) == ["x.png"]


def _never_read():
    raise AssertionError("a record was read before the arguments were checked")
    yield {}  # pragma: no cover


@pytest.mark.parametrize("arg", ["name", "description", "generator"])
@pytest.mark.parametrize("bad", [None, "", "   ", 5])
def test_identity_arguments_must_be_text(tmp_path, arg, bad):
    # Final review F6: generator=None used to write "generator: null" and
    # "written by None", and the next export stamped arkiv's generator.
    with pytest.raises(ValueError, match=arg):
        write(tmp_path / "arc", {"c": _never_read()}, **{arg: bad})
    assert not (tmp_path / "arc").exists()


@pytest.mark.parametrize("arg", ["name", "generator"])
def test_name_and_generator_are_one_line(tmp_path, arg):
    # Final review F6: they are interpolated into the plain-language
    # paragraph, which must stay one paragraph.
    with pytest.raises(ValueError, match=arg):
        write(tmp_path / "arc", {"c": _never_read()}, **{arg: "a\nb"})


def test_description_may_span_lines(tmp_path):
    write(tmp_path / "arc", description="first\nsecond")
    assert readme(tmp_path / "arc")[0]["description"] == "first\nsecond"


@pytest.mark.parametrize(
    "kw, match",
    [
        ({"fields": {"subject": "the subject"}}, "subject"),
        ({"fields": {"metadata": "m"}}, "metadata"),
        ({"description": 5}, "description"),
        ({"uri": ["x"]}, "uri"),
    ],
)
def test_collection_docs_are_checked(tmp_path, kw, match):
    # Final review F6: a fields key outside the four string known fields was
    # silently dropped; a non-string description or uri reached the README.
    with pytest.raises(ValueError, match=match):
        write(tmp_path / "arc", {"c": Collection(records=_never_read(), **kw)})
    assert not (tmp_path / "arc").exists()


def test_hand_written_readme_is_not_an_archive_to_prune(tmp_path):
    # Final review F7: pruning needs a previous arkiv README (one with a
    # contents key). A hand-written README.md says nothing about which
    # files are collections, so nothing is deleted.
    out = tmp_path / "arc"
    out.mkdir()
    (out / "README.md").write_text("# My folder\n\nJust notes.\n")
    (out / "diary.jsonl").write_text('{"content": "mine"}\n')
    (out / "media").mkdir()
    (out / "media" / "photo.png").write_bytes(b"png")
    write(out, {"emails": [{"content": "e"}]})
    assert (out / "diary.jsonl").read_text() == '{"content": "mine"}\n'
    assert (out / "media" / "photo.png").read_bytes() == b"png"
    assert lines(out / "emails.jsonl") == [{"content": "e"}]


def test_frontmatter_without_contents_is_not_an_archive_to_prune(tmp_path):
    out = tmp_path / "arc"
    out.mkdir()
    (out / "README.md").write_text("---\nname: Mine\n---\nNotes.\n")
    (out / "diary.jsonl").write_text('{"content": "mine"}\n')
    write(out, {"emails": [{"content": "e"}]})
    assert (out / "diary.jsonl").exists()


@pytest.mark.parametrize("where", ["schema.yaml", "emails/schema.yaml"])
def test_broken_old_schema_does_not_block_its_replacement(tmp_path, where):
    # Final review F9: pruning needs only the previous collections, so an
    # unreadable schema.yaml that this write replaces does not stop it.
    out = tmp_path / "arc"
    write(out, nested=where != "schema.yaml")
    (out / where).write_text("key: [unclosed\n")
    write(out, nested=where != "schema.yaml")
    assert yaml.safe_load((out / where).read_text())["emails"]["record_count"] == 2
    # Imports still read the schema, and still report it.
    (out / where).write_text("key: [unclosed\n")
    with pytest.raises(ValueError):
        Database(tmp_path / "a.db").import_directory(out)


def test_any_mapping_is_a_record(tmp_path):
    # Final review F10: records and nested values may be any Mapping.
    from types import MappingProxyType

    out = tmp_path / "arc"
    record = MappingProxyType(
        {"content": "x", "metadata": MappingProxyType({"k": MappingProxyType({1: 2})})}
    )
    write(out, {"c": [record]})
    assert lines(out / "c.jsonl") == [{"content": "x", "metadata": {"k": {"1": 2}}}]


def test_a_key_json_cannot_hold_names_the_record(tmp_path):
    # Final review F10: a tuple key used to escape as a TypeError.
    with pytest.raises(ValueError, match=r"collection 'c': record 1"):
        write(
            tmp_path / "arc",
            {"c": [{"content": "ok"}, {"metadata": {(1, 2): 3}}]},
        )
    assert not (tmp_path / "arc").exists()
