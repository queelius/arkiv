"""longecho compliance for every arkiv writer, producer shapes, and 0.2
archives (spec section 9).

longecho is a test-only dependency (Python 3.9+), so on 3.8 this module is
skipped. It is never imported under ``src/``.
"""

import json
import shutil
import warnings
from pathlib import Path

import pytest
import yaml

longecho = pytest.importorskip("longecho")
from longecho.checker import check_compliance  # noqa: E402
from longecho.formats import is_durable_mimetype  # noqa: E402

import arkiv  # noqa: E402
from arkiv import Collection, Database, write_archive  # noqa: E402
from arkiv.archive import RECOMMENDED_MEDIA_MIMETYPES  # noqa: E402
from arkiv.database import build_database  # noqa: E402
from arkiv.errors import ArkivWarning  # noqa: E402
from arkiv.readme import split_frontmatter  # noqa: E402
from arkiv.schema import discover_schema  # noqa: E402

from . import producers  # noqa: E402

ROOT = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
STAMP = producers.STAMP
MEDIA_PREFIX = "file://media/"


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


def schema_yaml(root):
    return yaml.safe_load((Path(root) / "schema.yaml").read_text("utf-8"))


def to_db(src, db_path):
    build_database(src, db_path, fingerprint=True)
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
    return export(to_db(src, tmp_path / f"{tag}.db"), tmp_path / f"{tag}-out", **kw)


def stored_records(db_path):
    db = Database(db_path, read_only=True)
    try:
        rows = db.query(
            "SELECT collection, mimetype, uri, content, timestamp, metadata "
            "FROM records ORDER BY collection, id"
        )
    finally:
        db.close()
    return [{**r, "metadata": json.loads(r["metadata"] or "null")} for r in rows]


def jsonl_records(root):
    """Every record in every ``.jsonl`` file under ``root``, with its file."""
    for path in sorted(Path(root).rglob("*.jsonl")):
        for line in path.read_text("utf-8").splitlines():
            yield path, json.loads(line)


def points_into_media(record):
    uri = record.get("uri")
    return isinstance(uri, str) and uri.startswith(MEDIA_PREFIX)


def media_records(root):
    """Every record under ``root`` whose ``uri`` points into ``media/``."""
    for path, record in jsonl_records(root):
        if points_into_media(record):
            yield path, record


def assert_compliant(out):
    result = check_compliance(out)
    assert result.compliant, result.reason
    assert result.warnings == []


# -- the writers ---------------------------------------------------------------


def sample_collections():
    return {
        "emails": Collection(
            records=[
                {
                    "mimetype": "message/rfc822",
                    "content": "hi",
                    "timestamp": "2024-01-15T10:00:00+02:00",
                    "folder": "inbox",
                },
                {"content": "yo", "metadata": {"folder": "sent", "n": 1.5}},
            ],
            description="All mail",
            uri="mail-memex://email/<message_id>",
            keys={"folder": "Mailbox folder"},
        ),
        "scans": Collection(
            records=[
                {
                    "mimetype": "image/png",
                    "uri": "file://media/scans/a.png",
                    "timestamp": "2024-02-01",
                }
            ],
            description="Scanned pages",
        ),
        "empty": Collection(records=[]),
    }


def _write_archive(out, nested):
    write_archive(
        out,
        sample_collections(),
        name="Sample",
        description="A sample archive",
        generator="sample 1.0",
        media={"scans/a.png": producers.png((0, 0, 0)), "b.pdf": producers.PDF},
        nested=nested,
        datetime=STAMP,
    )


def _export(out, nested):
    # From the other layout, so the forced one is what export writes.
    src = out.parent / f"{out.name}-src"
    _write_archive(src, nested=not nested)
    db_path = to_db(src, out.parent / f"{out.name}.db")
    export(db_path, out, nested=nested)


WRITERS = {
    "export-flat": lambda out: _export(out, nested=False),
    "export-nested": lambda out: _export(out, nested=True),
    "write_archive-flat": lambda out: _write_archive(out, nested=False),
    "write_archive-nested": lambda out: _write_archive(out, nested=True),
    **{b.__name__: b for b in producers.BUILDERS},
}


@pytest.mark.parametrize("writer", list(WRITERS.values()), ids=list(WRITERS))
def test_compliant(tmp_path, writer):
    out = tmp_path / "out"
    writer(out)
    assert_compliant(out)


def test_export_covers_both_layouts(tmp_path):
    # The export cases above write the layout they claim, not the stored one.
    flat, nested = tmp_path / "flat", tmp_path / "nested"
    WRITERS["export-flat"](flat)
    WRITERS["export-nested"](nested)
    assert sorted(p.name for p in flat.glob("*.jsonl")) == [
        "emails.jsonl",
        "empty.jsonl",
        "scans.jsonl",
    ]
    assert not list(flat.glob("*/README.md"))
    assert not list(nested.glob("*.jsonl"))
    for name in ("emails", "empty", "scans"):
        assert (nested / name / f"{name}.jsonl").is_file()
        assert (nested / name / "README.md").is_file()
    assert (flat / "media" / "scans" / "a.png").is_file()
    assert (nested / "media" / "b.pdf").is_file()


# -- durable media types ------------------------------------------------------


@pytest.mark.parametrize("mimetype", RECOMMENDED_MEDIA_MIMETYPES)
def test_recommended_media_mimetypes_durable(mimetype):
    assert is_durable_mimetype(mimetype)


def test_example_media_mimetypes_durable():
    """A guard (spec section 9): a record in examples/ that points into
    media/ names a durable type. No example has media today, so this bites
    only once one does; test_producer_media_mimetypes_durable exercises real
    media now. Counting what was scanned keeps a wrong path or an empty
    examples/ from passing silently."""
    scanned = 0
    for path, record in jsonl_records(ROOT / "examples"):
        scanned += 1
        if not points_into_media(record):
            continue
        mimetype = record.get("mimetype")
        assert isinstance(mimetype, str) and is_durable_mimetype(mimetype), (
            path,
            record["uri"],
        )
    assert scanned >= 1


@pytest.mark.parametrize("builder", producers.BUILDERS, ids=lambda b: b.__name__)
def test_producer_media_mimetypes_durable(tmp_path, builder):
    # What the example test asks of examples/, asked of each producer shape:
    # a record pointing into media/ names a durable type, and the file is there.
    out = tmp_path / "out"
    builder(out)
    for path, record in media_records(out):
        assert is_durable_mimetype(record["mimetype"]), (path, record["uri"])
        assert (out / record["uri"].split("://", 1)[1]).is_file(), record["uri"]


# -- producer shapes ----------------------------------------------------------


@pytest.mark.parametrize("builder", producers.BUILDERS, ids=lambda b: b.__name__)
def test_producer_roundtrip(tmp_path, builder):
    src = tmp_path / "src"
    result = builder(src)
    src_fm, _ = readme(src)
    src_schema = schema_yaml(src)
    src_containers = {
        p.parent.relative_to(src).as_posix(): p.read_bytes()
        for p in src.glob("*/README.md")
    }

    one = to_db(src, tmp_path / "one.db")
    out = export(one, tmp_path / "out")
    two = to_db(out, tmp_path / "two.db")

    # Records: every one written, unchanged through both conversions.
    records = stored_records(one)
    assert records == stored_records(two)
    counts = {}
    for record in records:
        counts[record["collection"]] = counts.get(record["collection"], 0) + 1
    assert counts == dict(result.record_counts)

    fm, _ = readme(out)
    assert fm["generator"] == src_fm["generator"]
    assert fm["arkiv_format"] == "0.3"
    assert fm["contents"] == src_fm["contents"]
    out_schema = schema_yaml(out)
    for name, entry in src_schema.items():
        assert out_schema[name].get("description") == entry.get("description")
        assert out_schema[name].get("uri") == entry.get("uri")
    described = {Path(c["path"]).stem: c.get("description") for c in src_fm["contents"]}
    for name, text in described.items():
        if text is None:  # a nested archive lists containers, not collections
            continue
        assert out_schema[name]["description"] == text

    # Nested READMEs come back as written.
    assert {
        p.parent.relative_to(out).as_posix(): p.read_bytes()
        for p in out.glob("*/README.md")
    } == src_containers

    assert tree_bytes(out) == tree_bytes(src)
    assert tree_bytes(convert_convert(out, tmp_path, "again")) == tree_bytes(src)


def test_producer_shapes_cover_both_layouts(tmp_path):
    # At least one builder writes containers, so the nested-README checks
    # in test_producer_roundtrip are not vacuous.
    nested = []
    for builder in producers.BUILDERS:
        out = tmp_path / builder.__name__
        builder(out)
        if list(out.glob("*/README.md")):
            nested.append(builder.__name__)
    assert nested and len(nested) < len(producers.BUILDERS)


# -- 0.2 archives -------------------------------------------------------------


def test_v02_kind_keyed_imports(tmp_path):
    # Spec section 3: a kind-keyed schema.yaml ({scheme, counts, kinds})
    # warns once per top-level entry and contributes nothing; the records
    # still import, and the export is a compliant 0.3 archive.
    src = tmp_path / "v02"
    shutil.copytree(FIXTURES / "v02-kind-keyed", src)
    with pytest.warns(ArkivWarning) as caught:
        db_path = to_db(src, tmp_path / "v02.db")
    messages = [str(w.message) for w in caught if w.category is ArkivWarning]
    assert len(messages) == 3
    for key in ("scheme", "counts", "kinds"):
        assert sum(repr(key) in m for m in messages) == 1, key

    records = stored_records(db_path)
    assert [r["collection"] for r in records] == ["records"] * 3
    assert [r["metadata"]["kind"] for r in records] == [
        "email",
        "email",
        "marginalia",
    ]

    out = export(db_path, tmp_path / "out")
    fm, _ = readme(out)
    assert fm["arkiv_format"] == "0.3"
    assert fm["generator"] == "mail-memex 0.6.0"
    assert fm["arkiv_writer"] == f"arkiv {arkiv.__version__}"
    # The schema.yaml entry is not a collection: kept where it was.
    assert [c["path"] for c in fm["contents"]] == ["records.jsonl", "schema.yaml"]
    assert list(schema_yaml(out)) == ["records"]
    assert schema_yaml(out)["records"]["record_count"] == 3
    assert_compliant(out)


def test_v02_collection_keyed_imports(tmp_path):
    # A 0.2 collection-keyed schema.yaml imports with no warning. Its curated
    # descriptions survive; its curated values do not override the data
    # (spec section 3: values are live, the old list carried no text).
    src = tmp_path / "v02"
    shutil.copytree(FIXTURES / "v02-collection-keyed", src)
    with warnings.catch_warnings():
        warnings.simplefilter("error", ArkivWarning)
        db_path = to_db(src, tmp_path / "v02.db")
    assert [r["collection"] for r in stored_records(db_path)] == (
        ["bookmarks"] * 3 + ["notes"] * 2
    )

    out = export(db_path, tmp_path / "out")
    fm, _ = readme(out)
    old_fm, _ = readme(src)
    assert fm["arkiv_format"] == "0.3"
    assert fm["generator"] == "bookmark-memex 0.3.0"
    assert fm["datetime"] == old_fm["datetime"]
    assert fm["contents"] == old_fm["contents"]

    schema = schema_yaml(out)
    assert list(schema) == ["bookmarks", "notes"]
    # On export the contents description is written to schema.yaml too.
    assert schema["bookmarks"]["description"] == "Saved web pages"
    assert schema["notes"]["description"] == "Notes on saved pages"
    keys = schema["bookmarks"]["metadata_keys"]
    assert keys["folder"]["description"] == "Bookmark folder"
    assert keys["folder"]["values"] == ["read-later", "toolbar"]
    for key, entry in discover_schema(out / "bookmarks.jsonl").items():
        assert keys[key].get("values") == entry.values, key
    assert not any("value_descriptions" in k for k in keys.values())
    assert (
        schema["notes"]["metadata_keys"]["bookmark_uri"]["description"]
        == "The bookmarked page this note is about"
    )
    assert_compliant(out)

    # And the 0.3 export is a fixed point of convert -> convert.
    assert tree_bytes(convert_convert(out, tmp_path, "again")) == tree_bytes(out)
