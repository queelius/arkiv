"""Import through the layout: ``_collections``, ``_readmes``, curated schema
precedence and ``value_descriptions`` (spec sections 3 and 5)."""

import json
import sqlite3
import warnings
from pathlib import Path

import pytest

from arkiv.database import CollectionRow, Database
from arkiv.errors import ArkivWarning


def write(path: Path, text: str = '{"content": "x"}\n') -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def readme(root: Path, frontmatter: str, rel: str = "README.md", body="") -> Path:
    return write(root / rel, f"---\n{frontmatter}\n---\n{body}")


def imported(root: Path, name: str = "test.db") -> Database:
    db = Database(root.parent / name)
    db.import_directory(root)
    return db


@pytest.fixture
def archive(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    return root


def raw_rows(db, sql):
    return [tuple(r) for r in db.conn.execute(sql).fetchall()]


def test_nested_paths_stored(archive):
    # D7: a collection's file path is kept as imported.
    write(archive / "top.jsonl")
    write(archive / "sub" / "data.jsonl", '{"content": "a"}\n{"content": "b"}\n')
    readme(archive / "sub", "contents:\n- path: data.jsonl")
    readme(archive, "contents:\n- path: top.jsonl\n- path: sub/")
    db = imported(archive)
    rows = db.load_collections()
    db.close()
    assert [(r.name, r.path) for r in rows] == [
        ("top", "top.jsonl"),
        ("data", "sub/data.jsonl"),
    ]
    assert all(isinstance(r, CollectionRow) for r in rows)


def test_container_readme_stored(archive):
    write(archive / "sub" / "data.jsonl")
    readme(
        archive / "sub",
        "name: Sub\ndescription: The sub directory.\nwhen: 2024-01-02\n"
        "contents:\n- path: data.jsonl",
        body="# Sub\n\nProse about sub.\n",
    )
    write(archive / "bare" / "bare.jsonl")
    readme(archive, "name: Root\ncontents:\n- path: sub/\n- path: bare/")
    db = imported(archive)
    readmes = db.load_readmes()
    raw = raw_rows(db, "SELECT dir, frontmatter, body FROM _readmes ORDER BY rowid")
    root = db.get_readme()
    db.close()

    assert list(readmes) == ["sub", "bare"]
    sub = readmes["sub"]
    assert sub.frontmatter["name"] == "Sub"
    assert sub.frontmatter["description"] == "The sub directory."
    # YAML text, not JSON: a date survives as a date (decision 1).
    assert str(sub.frontmatter["when"]) == "2024-01-02"
    assert sub.frontmatter["contents"] == [{"path": "data.jsonl"}]
    assert sub.body == "# Sub\n\nProse about sub.\n"
    # A README-less container is still a container (decision 2).
    assert readmes["bare"] is None
    assert raw[1] == ("bare", None, None)
    # The root README stays in _metadata, not _readmes.
    assert root.frontmatter["name"] == "Root"


def _precedence_fixture(root: Path, sources) -> None:
    write(root / "sub" / "data.jsonl")
    entry = "- path: data.jsonl"
    if "container contents" in sources:
        entry += "\n  description: container contents"
    readme(root / "sub", "contents:\n" + entry)
    # The directory entry's description is always present: it describes the
    # container and must never become the collection's (spec section 3).
    readme(root, "contents:\n- path: sub/\n  description: the sub directory")
    if "container schema" in sources:
        write(root / "sub" / "schema.yaml", "data:\n  description: container schema\n")
    if "root schema" in sources:
        write(root / "schema.yaml", "data:\n  description: root schema\n")


_PRECEDENCE = ["container schema", "root schema", "container contents"]


@pytest.mark.parametrize("removed", range(len(_PRECEDENCE) + 1))
def test_description_precedence(tmp_path, removed):
    # C8: the most specific source wins (spec section 3, in this order).
    sources = _PRECEDENCE[removed:]
    root = tmp_path / "archive"
    _precedence_fixture(root, sources)
    db = imported(root)
    (row,) = db.load_collections()
    schema = db.get_schema("data")
    db.close()
    expected = sources[0] if sources else None
    assert row.description == expected
    if expected is None:
        assert "description" not in schema
    else:
        assert schema["description"] == expected


def test_container_entry_description_is_not_a_collection_description(archive):
    # A container collection with no description of its own gets none, even
    # when the root's ``sub/`` entry (or the container README) has one.
    write(archive / "sub" / "a.jsonl")
    write(archive / "bare" / "b.jsonl")
    readme(archive / "sub", "description: sub readme\ncontents:\n- path: a.jsonl")
    readme(
        archive,
        "contents:\n- path: sub/\n  description: the sub directory\n"
        "- path: bare/\n  description: the bare directory",
    )
    db = imported(archive)
    rows = db.load_collections()
    db.close()
    assert [(r.name, r.description) for r in rows] == [("a", None), ("b", None)]


@pytest.mark.parametrize(
    "schema_yaml, expected",
    [("a:\n  description: root schema\n", "root schema"), (None, "listed")],
)
def test_root_listed_collection_description(archive, schema_yaml, expected):
    # Root schema.yaml, then the root contents entry that lists the file.
    write(archive / "a.jsonl")
    readme(archive, "contents:\n- path: a.jsonl\n  description: listed")
    if schema_yaml is not None:
        write(archive / "schema.yaml", schema_yaml)
    db = imported(archive)
    (row,) = db.load_collections()
    db.close()
    assert row.description == expected


def test_key_curation_container_wins_field_by_field(archive):
    write(
        archive / "sub" / "data.jsonl",
        '{"metadata": {"role": "user", "folder": "inbox"}}\n'
        '{"metadata": {"role": "bot", "folder": "sent"}}\n',
    )
    readme(archive / "sub", "contents:\n- path: data.jsonl")
    readme(archive, "contents:\n- path: sub/")
    write(
        archive / "schema.yaml",
        "data:\n  metadata_keys:\n"
        "    role:\n      description: root role\n"
        "      value_descriptions: {user: root user, bot: root bot}\n"
        "    folder:\n      description: root folder\n",
    )
    write(
        archive / "sub" / "schema.yaml",
        "data:\n  metadata_keys:\n"
        "    role:\n      value_descriptions: {user: container user}\n"
        "    folder:\n      description: container folder\n"
        # Live values in a curated file never reach the database.
        "      count: 99\n      values: [stale]\n"
        "    gone:\n      description: documented but absent\n"
        "      type: number\n      count: 7\n      values: [1, 2]\n",
    )
    db = imported(archive)
    keys = db.get_schema("data")["metadata_keys"]
    db.close()
    assert keys["role"]["description"] == "root role"
    assert keys["role"]["value_descriptions"] == {
        "user": "container user",
        "bot": "root bot",
    }
    assert keys["folder"]["description"] == "container folder"
    assert keys["folder"]["count"] == 2
    assert keys["folder"]["values"] == ["inbox", "sent"]
    assert keys["role"]["values"] == ["bot", "user"]
    # A documented curated-only key survives with no live data (decision 11).
    assert keys["gone"]["count"] == 0
    assert keys["gone"]["values"] == []
    assert keys["gone"]["description"] == "documented but absent"


def test_value_descriptions_without_text_are_stored_but_not_reported(archive):
    # Decision 12: a 0.2 curated values list migrates to text-less entries.
    write(archive / "data.jsonl", '{"metadata": {"role": "user"}}\n')
    write(
        archive / "schema.yaml",
        "data:\n  metadata_keys:\n    role:\n      values: [user, admin]\n"
        "    other:\n      values: [x]\n      value_descriptions: {x: an x}\n",
    )
    db = imported(archive)
    keys = db.get_schema("data")["metadata_keys"]
    (stored,) = raw_rows(
        db, "SELECT value_descriptions FROM _schema WHERE key_path = 'role'"
    )
    db.close()
    assert json.loads(stored[0]) == {"user": None, "admin": None}
    assert "value_descriptions" not in keys["role"]
    assert keys["other"]["value_descriptions"] == {"x": "an x"}


def test_uri_and_field_docs_stored(archive):
    write(archive / "data.jsonl", '{"content": "a", "uri": "x://1"}\n')
    write(archive / "plain.jsonl")
    write(
        archive / "schema.yaml",
        "data:\n  uri: x://{id}\n  fields:\n"
        "    content: {description: Body text.}\n    uri: {count: 3}\n",
    )
    db = imported(archive)
    data, plain = db.load_collections()
    schema = db.get_schema("data")
    plain_schema = db.get_schema("plain")
    raw = dict(raw_rows(db, "SELECT collection, fields FROM _collections"))
    db.close()
    assert data.uri == "x://{id}"
    assert data.field_docs == {"content": "Body text."}
    assert json.loads(raw["data"]) == {"content": "Body text."}
    assert schema["uri"] == "x://{id}"
    # No curation: NULL in the table, {} from the reader.
    assert raw["plain"] is None
    assert plain.field_docs == {} and plain.uri is None
    assert "uri" not in plain_schema


def test_empty_jsonl_collection_has_row(archive):
    write(archive / "empty.jsonl", "")
    readme(archive, "contents:\n- path: empty.jsonl\n  description: none yet")
    db = imported(archive)
    rows = db.load_collections()
    schema = db.get_schema("empty")
    db.close()
    assert [(r.name, r.path, r.description) for r in rows] == [
        ("empty", "empty.jsonl", "none yet")
    ]
    assert schema["record_count"] == 0


def test_readme_without_contents_imports_jsonl(tmp_path):
    # L6, end to end through build_database.
    from arkiv.database import build_database

    root = tmp_path / "archive"
    write(root / "b.jsonl", '{"content": "b"}\n')
    write(root / "a.jsonl", '{"content": "a1"}\n{"content": "a2"}\n')
    readme(root, "name: no contents here")
    out = tmp_path / "out.db"
    assert build_database(root, out, fingerprint=True) == 3
    db = Database(out, read_only=True)
    rows = db.load_collections()
    assert db.get_info()["total_records"] == 3
    assert db.get_readme().frontmatter["name"] == "no contents here"
    db.close()
    assert [(r.name, r.path) for r in rows] == [("a", "a.jsonl"), ("b", "b.jsonl")]


def test_import_readme_with_another_name(archive):
    write(archive / "a.jsonl")
    readme(archive, "name: index\ncontents:\n- path: a.jsonl", rel="INDEX.md")
    db = Database(archive.parent / "t.db")
    assert db.import_readme(archive / "INDEX.md") == 1
    assert db.get_readme().frontmatter["name"] == "index"
    assert [r.path for r in db.load_collections()] == ["a.jsonl"]
    db.close()


def test_import_readme_missing_file_raises(archive):
    db = Database(archive.parent / "t.db")
    with pytest.raises(FileNotFoundError):
        db.import_readme(archive / "README.md")
    db.close()


def test_reimport_replaces_readmes_and_collection_rows(archive):
    write(archive / "sub" / "data.jsonl")
    readme(archive, "contents:\n- path: sub/")
    readme(
        archive / "sub",
        "name: one\ncontents:\n- path: data.jsonl\n  description: first",
    )
    db = Database(archive.parent / "t.db")
    db.import_directory(archive)
    readme(
        archive / "sub",
        "name: two\ncontents:\n- path: data.jsonl\n  description: second",
    )
    db.import_directory(archive)
    rows = db.load_collections()
    readmes = db.load_readmes()
    db.close()
    assert [(r.name, r.description) for r in rows] == [("data", "second")]
    assert readmes["sub"].frontmatter["name"] == "two"


def _make_041_db(path: Path) -> None:
    """A database as arkiv 0.4.1 wrote it: no _collections, no _readmes, no
    _schema.value_descriptions."""
    conn = sqlite3.connect(str(path))
    conn.executescript(
        "CREATE TABLE records (id INTEGER PRIMARY KEY, collection TEXT, "
        "mimetype TEXT, uri TEXT, content TEXT, timestamp TEXT, "
        "timestamp_original TEXT, metadata JSON);"
        "CREATE TABLE _schema (collection TEXT, key_path TEXT, type TEXT, "
        "count INTEGER, sample_values TEXT, description TEXT, example TEXT);"
        "CREATE TABLE _metadata (key TEXT PRIMARY KEY, value TEXT);"
        "CREATE TABLE _assets (path TEXT PRIMARY KEY, content BLOB);"
    )
    conn.execute(
        "INSERT INTO records (collection, content, metadata) "
        "VALUES ('c', 'hi', '{\"k\": \"a\"}')"
    )
    conn.execute(
        "INSERT INTO _schema VALUES ('c', 'k', 'string', 1, '[\"a\"]', 'a key', NULL)"
    )
    conn.commit()
    conn.close()


def test_old_database_read_only(tmp_path):
    p = tmp_path / "old.db"
    _make_041_db(p)
    db = Database(p, read_only=True)
    assert db.load_collections() == []
    assert db.load_readmes() == {}
    schema = db.get_schema("c")
    db.close()
    assert schema["record_count"] == 1
    assert schema["metadata_keys"]["k"] == {
        "type": "string",
        "count": 1,
        "values": ["a"],
        "description": "a key",
    }
    assert "description" not in schema and "uri" not in schema


def test_old_database_writable_open_migrates(tmp_path):
    p = tmp_path / "old.db"
    _make_041_db(p)
    Database(p).close()
    db = Database(p, read_only=True)
    assert db._has_column("_schema", "value_descriptions")
    assert db.load_collections() == [] and db.load_readmes() == {}
    db.close()


def test_kind_keyed_schema_yaml_warns_and_records_import(archive):
    # A 0.2 mail-memex style schema.yaml: three non-collection entries.
    write(archive / "records.jsonl", '{"content": "a"}\n{"content": "b"}\n')
    write(
        archive / "schema.yaml",
        "scheme: mail-memex\ncounts: {email: 2}\n"
        "kinds:\n  email: {metadata_keys: {subject: {type: string}}}\n",
    )
    readme(archive, "contents:\n- path: records.jsonl")
    db = Database(archive.parent / "t.db")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert db.import_directory(archive) == 2
    rows = db.load_collections()
    db.close()
    arkiv_warnings = [w for w in caught if issubclass(w.category, ArkivWarning)]
    assert len(arkiv_warnings) == 3
    assert [r.name for r in rows] == ["records"]


def test_corrupt_stored_container_frontmatter_raises_value_error(archive):
    write(archive / "sub" / "data.jsonl")
    readme(archive / "sub", "contents:\n- path: data.jsonl")
    readme(archive, "contents:\n- path: sub/")
    db = imported(archive)
    db.conn.execute("UPDATE _readmes SET frontmatter = 'a: [unclosed'")
    with pytest.raises(ValueError, match="invalid YAML"):
        db.load_readmes()
    db.conn.execute("UPDATE _readmes SET frontmatter = '- a list'")
    assert db.load_readmes()["sub"].frontmatter == {}
    db.close()


_TABLES = ("records", "_schema", "_collections", "_readmes", "_metadata")


def _snapshot(db_path: Path):
    # A separate connection sees only what was committed.
    conn = sqlite3.connect(str(db_path))
    try:
        return {
            table: conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in _TABLES
        }
    finally:
        conn.close()


def test_failed_reimport_leaves_database_unchanged(archive, monkeypatch):
    import arkiv.database as database

    write(archive / "a.jsonl", '{"content": "a", "metadata": {"k": 1}}\n')
    write(archive / "sub" / "b.jsonl", '{"content": "b1"}\n{"content": "b2"}\n')
    readme(archive / "sub", "name: sub\ncontents:\n- path: b.jsonl\n  description: B")
    readme(archive, "name: one\ncontents:\n- path: a.jsonl\n- path: sub/")
    db_path = archive.parent / "t.db"
    db = Database(db_path)
    db.import_directory(archive)
    before = _snapshot(db_path)

    # The reimport changes everything; collection a completes, then reading
    # b.jsonl fails midway.
    write(archive / "a.jsonl", '{"content": "A", "metadata": {"j": "x"}}\n')
    readme(archive / "sub", "name: two\ncontents:\n- path: b.jsonl\n  description: C")
    readme(
        archive,
        "name: two\ncontents:\n- path: a.jsonl\n  description: new\n- path: sub/",
    )
    real = database.parse_jsonl

    def failing(path):
        for i, record in enumerate(real(path)):
            if Path(path).name == "b.jsonl" and i == 1:
                raise OSError("read failure")
            yield record

    monkeypatch.setattr(database, "parse_jsonl", failing)
    with pytest.raises(OSError, match="read failure"):
        db.import_directory(archive)
    assert _snapshot(db_path) == before
    # The connection itself is rolled back too, not just uncommitted.
    assert [r.description for r in db.load_collections()] == [None, "B"]
    db.close()
    assert _snapshot(db_path) == before
    assert before["_collections"] and before["_readmes"] and before["_metadata"]
