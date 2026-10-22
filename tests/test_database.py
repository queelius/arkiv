"""Tests for arkiv.database."""

import json
import sqlite3
import pytest
from arkiv.database import Database


class TestImport:
    def test_import_jsonl(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"mimetype": "text/plain", "content": "hello", "metadata": {"role": "user"}}\n'
            '{"mimetype": "text/plain", "content": "world", "metadata": {"role": "assistant"}}\n'
        )
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f, collection="test")
        db.close()

        conn = sqlite3.connect(db_path)
        rows = conn.execute("SELECT COUNT(*) FROM records").fetchone()
        assert rows[0] == 2
        conn.close()

    def test_import_preserves_fields(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"mimetype": "text/plain", "uri": "https://example.com", "content": "hello", "timestamp": "2024-01-15", "metadata": {"key": "val"}}\n'
        )
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f, collection="test")
        db.close()

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT mimetype, uri, content, timestamp, metadata FROM records"
        ).fetchone()
        assert row[0] == "text/plain"
        assert row[1] == "https://example.com"
        assert row[2] == "hello"
        assert row[3] == "2024-01-15"
        assert json.loads(row[4]) == {"key": "val"}
        conn.close()

    def test_import_empty_record(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text("{}\n")
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f, collection="test")
        db.close()

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT mimetype, content FROM records").fetchone()
        assert row[0] is None
        assert row[1] is None
        conn.close()

    def test_import_computes_schema(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"metadata": {"role": "user"}}\n'
            '{"metadata": {"role": "assistant"}}\n'
        )
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f, collection="test")
        db.close()

        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT key_path, type, count FROM _schema WHERE collection = 'test'"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0][0] == "role"
        assert rows[0][1] == "string"
        assert rows[0][2] == 2
        conn.close()

    def test_collection_name_from_filename(self, tmp_path):
        f = tmp_path / "conversations.jsonl"
        f.write_text('{"content": "hello"}\n')
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f)
        db.close()

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT collection FROM records").fetchone()
        assert row[0] == "conversations"
        conn.close()


class TestQuery:
    def test_sql_query(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"content": "hello", "metadata": {"role": "user"}}\n'
            '{"content": "world", "metadata": {"role": "assistant"}}\n'
        )
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f, collection="test")

        results = db.query(
            "SELECT content FROM records WHERE json_extract(metadata, '$.role') = 'user'"
        )
        assert len(results) == 1
        assert results[0]["content"] == "hello"
        db.close()

    def test_query_returns_dicts(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello", "mimetype": "text/plain"}\n')
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f, collection="test")

        results = db.query("SELECT content, mimetype FROM records")
        assert results[0]["content"] == "hello"
        assert results[0]["mimetype"] == "text/plain"
        db.close()

    def test_query_bounded_truncates(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text("".join(f'{{"content": "r{i}"}}\n' for i in range(10)))
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="test")
        rows, truncated = db.query_bounded("SELECT content FROM records", 4)
        db.close()
        assert len(rows) == 4
        assert truncated is True

    def test_query_bounded_not_truncated(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "only"}\n')
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="test")
        rows, truncated = db.query_bounded("SELECT content FROM records", 10)
        db.close()
        assert len(rows) == 1
        assert truncated is False

    def test_query_rejects_writes(self, tmp_path):
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        with pytest.raises(ValueError):
            db.query("DROP TABLE records")
        db.close()


class TestReadOnly:
    def test_read_only_nonexistent_raises(self, tmp_path):
        db_path = tmp_path / "nonexistent.db"
        with pytest.raises(FileNotFoundError, match="Database not found"):
            Database(db_path, read_only=True)

    def test_read_only_prevents_writes(self, tmp_path):
        # Create a valid DB first
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f, collection="test")
        db.close()

        # Open read-only and try to write
        db = Database(db_path, read_only=True)
        with pytest.raises(Exception):
            db.conn.execute("INSERT INTO records (content) VALUES ('bad')")
        db.close()


class TestReplaceSemantics:
    def test_double_import_replaces(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f, collection="test")
        db.import_jsonl(f, collection="test")

        results = db.query("SELECT COUNT(*) as cnt FROM records")
        assert results[0]["cnt"] == 1
        db.close()

    def test_replace_only_affects_same_collection(self, tmp_path):
        f1 = tmp_path / "a.jsonl"
        f1.write_text('{"content": "aaa"}\n')
        f2 = tmp_path / "b.jsonl"
        f2.write_text('{"content": "bbb"}\n')
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f1, collection="a")
        db.import_jsonl(f2, collection="b")
        # Re-import a
        db.import_jsonl(f1, collection="a")

        results = db.query("SELECT COUNT(*) as cnt FROM records")
        assert results[0]["cnt"] == 2
        db.close()


class TestQueryGuard:
    def test_with_insert_rejected(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f, collection="test")

        with pytest.raises(ValueError):
            db.query(
                "WITH x AS (SELECT 1) INSERT INTO records (content) VALUES ('hack')"
            )
        db.close()

    def test_delete_rejected(self, tmp_path):
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        with pytest.raises(ValueError):
            db.query("DELETE FROM records")
        db.close()

    def test_read_only_query_blocks_write_attempt(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f, collection="test")
        db.close()

        db = Database(db_path, read_only=True)
        with pytest.raises(ValueError):
            db.query("DROP TABLE records")
        db.close()

    @pytest.mark.parametrize(
        "name", ["notes#1.db", "q?x.db", "100%.db", "spa ce.db", "ünï.db"]
    )
    def test_read_only_open_with_uri_metacharacters(self, tmp_path, name):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        db = Database(tmp_path / name)
        db.import_jsonl(f, collection="test")
        db.close()

        before = sorted(p.name for p in tmp_path.iterdir())
        db = Database(tmp_path / name, read_only=True)
        assert db.query("SELECT count(*) AS n FROM records") == [{"n": 1}]
        db.close()
        assert sorted(p.name for p in tmp_path.iterdir()) == before

    def test_comment_injection_blocked(self, tmp_path):
        """Authorizer blocks write attempts even with SQL comment prefix."""
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="test")

        with pytest.raises(ValueError):
            db.query("SELECT 1; DELETE FROM records")
        # Verify data is still intact
        result = db.query("SELECT COUNT(*) as n FROM records")
        assert result[0]["n"] == 1
        db.close()


class TestConnectionUsableAfterQuery:
    """On Python 3.8-3.10, set_authorizer(None) installs None as the callback
    instead of clearing it, so every later statement was denied."""

    def _db(self, tmp_path):
        f = tmp_path / "c.jsonl"
        f.write_text('{"content": "hello", "metadata": {"k": "v"}}\n')
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="c")
        return db

    def test_reads_and_writes_work_after_query(self, tmp_path):
        db = self._db(tmp_path)
        assert db.query("SELECT 1 AS one") == [{"one": 1}]
        db.get_readme()
        assert "k" in db.get_schema("c")["metadata_keys"]
        db.insert_record("c", "after")
        assert db.query("SELECT COUNT(*) AS n FROM records") == [{"n": 2}]
        db.close()

    def test_usable_after_failed_query(self, tmp_path):
        db = self._db(tmp_path)
        with pytest.raises(ValueError):
            db.query("SELECT * FROM no_such_table")
        db.insert_record("c", "after")
        assert db.get_schema("c")["record_count"] == 2
        db.close()

    def test_multiple_statements_are_a_value_error(self, tmp_path):
        db = self._db(tmp_path)
        with pytest.raises(ValueError, match="one statement"):
            db.query("SELECT 1; SELECT 2")
        db.close()


class TestGetSchemaRecordCount:
    """SPEC 3.2: get_schema returns record_count alongside metadata_keys."""

    def test_single_collection_has_record_count(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"metadata": {"role": "user"}}\n'
            '{"metadata": {"role": "assistant"}}\n'
            '{"metadata": {"role": "user"}}\n'
        )
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="conv")
        schema = db.get_schema("conv")
        db.close()
        assert schema["record_count"] == 3
        assert "metadata_keys" in schema

    def test_all_collections_have_record_count(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"x": 1}}\n')
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="conv")
        alls = db.get_schema()
        db.close()
        assert alls["conv"]["record_count"] == 1


class TestSchemaDescription:
    def test_schema_has_description_column(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n')
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="test")

        schema = db.get_schema("test")
        # Description defaults to None when not curated
        assert "description" not in schema["metadata_keys"]["role"]
        db.close()

    def test_merge_curated_schema(self, tmp_path):
        from arkiv.schema import SchemaEntry

        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"metadata": {"role": "user"}}\n'
            '{"metadata": {"role": "assistant"}}\n'
        )
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="test")

        curated = {
            "role": SchemaEntry(
                type="string", count=0, description="Speaker identity"
            ),
        }
        db.merge_curated_schema("test", curated)

        schema = db.get_schema("test")
        assert schema["metadata_keys"]["role"]["description"] == "Speaker identity"
        # Live fields should come from auto-discovered data
        assert schema["metadata_keys"]["role"]["count"] == 2
        db.close()

    def test_merge_curated_adds_missing_keys(self, tmp_path):
        from arkiv.schema import SchemaEntry

        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n')
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="test")

        curated = {
            "old_key": SchemaEntry(
                type="string", count=10, description="Deprecated"
            ),
        }
        db.merge_curated_schema("test", curated)

        schema = db.get_schema("test")
        assert "old_key" in schema["metadata_keys"]
        assert schema["metadata_keys"]["old_key"]["count"] == 0
        assert schema["metadata_keys"]["old_key"]["description"] == "Deprecated"
        db.close()

    def test_reimport_preserves_descriptions(self, tmp_path):
        from arkiv.schema import SchemaEntry

        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n')
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="test")

        # Add curated description
        curated = {
            "role": SchemaEntry(
                type="string", count=0, description="Speaker identity"
            ),
        }
        db.merge_curated_schema("test", curated)

        # Re-import same JSONL
        db.import_jsonl(f, collection="test")

        schema = db.get_schema("test")
        assert schema["metadata_keys"]["role"]["description"] == "Speaker identity"
        db.close()


class TestReadmeMetadata:
    def test_store_and_load_readme(self, tmp_path):
        from arkiv.readme import Readme

        db = Database(tmp_path / "test.db")
        readme = Readme(
            frontmatter={"name": "Test", "description": "A test"},
            body="# Test\n",
        )
        db._store_readme_metadata(readme)
        loaded = db._load_readme_metadata()
        assert loaded.frontmatter["name"] == "Test"
        assert loaded.frontmatter["description"] == "A test"
        assert "# Test" in loaded.body
        db.close()

    def test_load_returns_none_when_empty(self, tmp_path):
        db = Database(tmp_path / "test.db")
        loaded = db._load_readme_metadata()
        assert loaded is None
        db.close()

    def test_import_readme_stores_metadata(self, tmp_path):
        (tmp_path / "data.jsonl").write_text('{"content": "hello"}\n')
        readme_text = (
            "---\nname: Test Archive\ndescription: A test\n"
            "contents:\n- path: data.jsonl\n  description: Test data\n---\n"
            "# Test Archive\n"
        )
        (tmp_path / "README.md").write_text(readme_text)

        db = Database(tmp_path / "test.db")
        count = db.import_readme(tmp_path / "README.md")
        assert count == 1

        loaded = db._load_readme_metadata()
        assert loaded.frontmatter["name"] == "Test Archive"
        db.close()

    def test_import_readme_merges_schema_yaml(self, tmp_path):
        (tmp_path / "data.jsonl").write_text(
            '{"metadata": {"role": "user"}}\n'
        )
        readme_text = (
            "---\ncontents:\n- path: data.jsonl\n---\n"
        )
        (tmp_path / "README.md").write_text(readme_text)

        schema_yaml = (
            "data:\n  record_count: 1\n  metadata_keys:\n"
            "    role:\n      description: Speaker identity\n"
            "      type: string\n      count: 1\n"
        )
        (tmp_path / "schema.yaml").write_text(schema_yaml)

        db = Database(tmp_path / "test.db")
        db.import_readme(tmp_path / "README.md")

        schema = db.get_schema("data")
        assert schema["metadata_keys"]["role"]["description"] == "Speaker identity"
        db.close()



class TestInsertRecord:
    def test_basic_insert(self, tmp_path):
        db = Database(tmp_path / "test.db")
        result = db.insert_record("test", "hello world")
        assert result["id"] is not None
        assert result["collection"] == "test"
        rows = db.query("SELECT content FROM records WHERE collection = 'test'")
        assert len(rows) == 1
        assert rows[0]["content"] == "hello world"
        db.close()

    def test_insert_with_metadata(self, tmp_path):
        db = Database(tmp_path / "test.db")
        db.insert_record("test", "msg", metadata={"role": "user", "session": "s1"})
        rows = db.query(
            "SELECT json_extract(metadata, '$.role') as role FROM records"
        )
        assert rows[0]["role"] == "user"
        db.close()

    def test_insert_default_timestamp(self, tmp_path):
        db = Database(tmp_path / "test.db")
        result = db.insert_record("test", "msg")
        assert result["timestamp"] is not None
        assert "T" in result["timestamp"]
        db.close()

    def test_insert_custom_timestamp(self, tmp_path):
        db = Database(tmp_path / "test.db")
        result = db.insert_record("test", "msg", timestamp="2026-01-01T00:00:00Z")
        # Spec section 6: stored timestamps have six fraction digits.
        assert result["timestamp"] == "2026-01-01T00:00:00.000000Z"
        db.close()

    def test_insert_append_semantics(self, tmp_path):
        db = Database(tmp_path / "test.db")
        db.insert_record("test", "first")
        db.insert_record("test", "second")
        rows = db.query("SELECT content FROM records WHERE collection = 'test' ORDER BY id")
        assert len(rows) == 2
        assert rows[0]["content"] == "first"
        assert rows[1]["content"] == "second"
        db.close()

    def test_insert_validates_collection_name(self, tmp_path):
        db = Database(tmp_path / "test.db")
        with pytest.raises(ValueError, match="path separator"):
            db.insert_record("../escape", "msg")
        with pytest.raises(ValueError, match="dot"):
            db.insert_record(".hidden", "msg")
        db.close()

    def test_insert_rejects_non_dict_metadata(self, tmp_path):
        """Metadata must be a dict or None. Lists, strings, numbers, etc.
        would silently produce invalid records that crash discover_schema
        on re-import."""
        db = Database(tmp_path / "test.db")
        with pytest.raises(ValueError, match="metadata must be a dict"):
            db.insert_record("test", "msg", metadata=[1, 2, 3])
        with pytest.raises(ValueError, match="metadata must be a dict"):
            db.insert_record("test", "msg", metadata="string")
        with pytest.raises(ValueError, match="metadata must be a dict"):
            db.insert_record("test", "msg", metadata=42)
        db.close()

    def test_insert_rejects_empty_collection_name(self, tmp_path):
        """Regression: empty collection name must not be silently accepted."""
        db = Database(tmp_path / "test.db")
        with pytest.raises(ValueError, match="non-empty"):
            db.insert_record("", "msg")
        with pytest.raises(ValueError, match="non-empty"):
            db.insert_record("   ", "msg")
        db.close()

    def test_insert_with_mimetype(self, tmp_path):
        db = Database(tmp_path / "test.db")
        db.insert_record("test", '{"key": "value"}', mimetype="application/json")
        rows = db.query("SELECT mimetype FROM records WHERE collection = 'test'")
        assert rows[0]["mimetype"] == "application/json"
        db.close()


class TestRefreshSchema:
    """insert_record does not update _schema by design. refresh_schema
    brings the pre-computed schema back in sync after batches of writes."""

    def test_insert_does_not_update_schema(self, tmp_path):
        """Establishes expected behavior: writes are invisible to get_schema
        until refresh_schema is called."""
        db = Database(tmp_path / "test.db")
        f = tmp_path / "data.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n')
        db.import_jsonl(f, collection="data")

        db.insert_record("data", "new msg", metadata={"role": "admin", "topic": "math"})

        schema = db.get_schema("data")
        # "topic" not visible yet; "admin" not in role values yet
        assert "topic" not in schema["metadata_keys"]
        assert "admin" not in schema["metadata_keys"]["role"].get("values", [])
        db.close()

    def test_refresh_schema_picks_up_new_keys(self, tmp_path):
        db = Database(tmp_path / "test.db")
        f = tmp_path / "data.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n')
        db.import_jsonl(f, collection="data")

        db.insert_record("data", "new", metadata={"role": "admin", "topic": "math"})
        db.refresh_schema("data")

        schema = db.get_schema("data")
        assert "topic" in schema["metadata_keys"]
        assert schema["metadata_keys"]["role"]["count"] == 2
        db.close()

    def test_refresh_schema_preserves_descriptions(self, tmp_path):
        db = Database(tmp_path / "test.db")
        f = tmp_path / "data.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n')
        db.import_jsonl(f, collection="data")

        # Set a curated description
        db.conn.execute(
            "UPDATE _schema SET description = ? WHERE collection = ? AND key_path = ?",
            ("Speaker identity", "data", "role"),
        )
        db.conn.commit()

        db.insert_record("data", "new", metadata={"role": "admin"})
        db.refresh_schema("data")

        schema = db.get_schema("data")
        assert schema["metadata_keys"]["role"]["description"] == "Speaker identity"
        db.close()

    def test_refresh_schema_validates_collection_name(self, tmp_path):
        db = Database(tmp_path / "test.db")
        with pytest.raises(ValueError, match="path separator"):
            db.refresh_schema("../evil")
        db.close()


class TestPathTraversalGuard:
    """Regression: _validate_collection_name must be called from every
    code path that accepts a collection name, not just nested export."""

    def test_import_jsonl_rejects_path_traversal(self, tmp_path):
        db = Database(tmp_path / "test.db")
        f = tmp_path / "data.jsonl"
        f.write_text('{"content": "hi"}\n')
        with pytest.raises(ValueError, match="path separator"):
            db.import_jsonl(f, collection="../pwn")
        db.close()

    def test_import_jsonl_rejects_dot_prefix(self, tmp_path):
        db = Database(tmp_path / "test.db")
        f = tmp_path / "data.jsonl"
        f.write_text('{"content": "hi"}\n')
        with pytest.raises(ValueError, match="dot"):
            db.import_jsonl(f, collection=".hidden")
        db.close()

    def test_flat_export_rejects_unsafe_collection_from_db(self, tmp_path):
        """Even if unsafe names somehow got into the DB, flat export must
        reject them before writing files outside the output directory."""
        # Open DB read-write and inject a bad name directly (bypassing import_jsonl)
        db = Database(tmp_path / "test.db")
        db.conn.execute(
            "INSERT INTO records (collection, content) VALUES (?, ?)",
            ("../pwn", "hello"),
        )
        db.conn.commit()
        with pytest.raises(ValueError, match="path separator"):
            db.export(tmp_path / "out", nested=False)
        db.close()


class TestRecursiveCTE:
    """A read-only recursive CTE must be allowed (the query() prefix gate
    advertises WITH, so WITH RECURSIVE must not be denied by the authorizer)."""

    def test_with_recursive_is_allowed(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "a"}\n')
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="test")
        rows = db.query(
            "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL "
            "SELECT x + 1 FROM cnt WHERE x < 5) SELECT x FROM cnt"
        )
        db.close()
        assert [r["x"] for r in rows] == [1, 2, 3, 4, 5]

    def test_recursive_cte_over_records(self, tmp_path):
        """A realistic shape: recursively walk a self-referential chain
        stored in metadata (the kind of query an LLM would issue)."""
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"content": "root", "metadata": {"id": 1, "parent": null}}\n'
            '{"content": "child", "metadata": {"id": 2, "parent": 1}}\n'
            '{"content": "grandchild", "metadata": {"id": 3, "parent": 2}}\n'
        )
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="test")
        rows = db.query(
            "WITH RECURSIVE chain(id, content) AS ("
            "  SELECT json_extract(metadata, '$.id'), content FROM records "
            "    WHERE json_extract(metadata, '$.parent') IS NULL "
            "  UNION ALL "
            "  SELECT json_extract(r.metadata, '$.id'), r.content FROM records r "
            "    JOIN chain c ON json_extract(r.metadata, '$.parent') = c.id"
            ") SELECT content FROM chain"
        )
        db.close()
        assert [r["content"] for r in rows] == ["root", "child", "grandchild"]


class TestFalsyExample:
    """A high-cardinality key whose first observed value is falsy (0, "",
    False) must still keep that value as the schema's sample example."""

    def test_falsy_first_example_preserved(self, tmp_path):
        f = tmp_path / "test.jsonl"
        # 25 distinct numeric values (> MAX_ENUM_VALUES) so the entry uses
        # `example` rather than enumerated `values`; the first value is 0.
        lines = "".join(
            f'{{"content": "r{i}", "metadata": {{"score": {i}}}}}\n'
            for i in range(25)
        )
        f.write_text(lines)
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="test")
        schema = db.get_schema("test")
        db.close()
        score = schema["metadata_keys"]["score"]
        assert score["type"] == "number"
        assert score["count"] == 25
        # The example (0) must survive as the example, not be dropped.
        assert score["example"] == 0
        assert score["values"] == []


class TestInfo:
    def test_get_info(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "a"}\n{"content": "b"}\n')
        db_path = tmp_path / "test.db"
        db = Database(db_path)
        db.import_jsonl(f, collection="test")

        info = db.get_info()
        assert info["total_records"] == 2
        assert "test" in info["collections"]
        assert info["collections"]["test"]["record_count"] == 2
        db.close()


class TestSchemaExampleColumn:
    def test_opens_database_from_before_example_column(self, tmp_path):
        # Review Focus 2: a 0.4.0 _schema table has no example column.
        p = tmp_path / "old.db"
        conn = sqlite3.connect(str(p))
        conn.executescript(
            "CREATE TABLE records (id INTEGER PRIMARY KEY, collection TEXT, "
            "mimetype TEXT, uri TEXT, content TEXT, timestamp TEXT, "
            "timestamp_original TEXT, metadata JSON);"
            "CREATE TABLE _schema (collection TEXT, key_path TEXT, type TEXT, "
            "count INTEGER, sample_values TEXT, description TEXT);"
            "CREATE TABLE _metadata (key TEXT PRIMARY KEY, value TEXT);"
        )
        conn.execute(
            "INSERT INTO _schema VALUES ('c', 'k', 'string', 1, '[\"a\"]', NULL)"
        )
        conn.commit()
        conn.close()

        ro = Database(p, read_only=True)
        assert ro.get_schema("c")["metadata_keys"]["k"]["values"] == ["a"]
        ro.close()
        Database(p).close()  # writable open migrates
        conn = sqlite3.connect(str(p))
        cols = {r[1] for r in conn.execute("PRAGMA table_info(_schema)")}
        conn.close()
        assert "example" in cols

    def test_get_schema_exposes_example(self, tmp_path):
        f = tmp_path / "t.jsonl"
        f.write_text(
            "".join(f'{{"metadata": {{"id": "id-{i}"}}}}\n' for i in range(30))
        )
        db = Database(tmp_path / "t.db")
        db.import_jsonl(f, collection="c")
        entry = db.get_schema("c")["metadata_keys"]["id"]
        db.close()
        assert entry["values"] == []
        assert entry["example"] == "id-0"


class TestBareJsonlCollectionRow:
    """A bare ``.jsonl`` import writes a ``_collections`` row with no stored
    path, and keeps curation already stored for the collection (spec 3)."""

    def test_new_collection_row_has_no_path(self, tmp_path):
        f = tmp_path / "notes.jsonl"
        f.write_text('{"content": "a"}\n')
        db = Database(tmp_path / "t.db")
        assert db.import_jsonl(f) == 1
        (row,) = db.load_collections()
        db.close()
        assert (row.name, row.path, row.description, row.uri) == (
            "notes",
            None,
            None,
            None,
        )
        assert row.field_docs == {}

    def test_reimport_keeps_stored_row_and_value_descriptions(self, tmp_path):
        root = tmp_path / "archive"
        (root / "sub").mkdir(parents=True)
        (root / "sub" / "data.jsonl").write_text(
            '{"content": "a", "metadata": {"role": "user"}}\n'
        )
        (root / "README.md").write_text(
            "---\ncontents:\n- path: sub/data.jsonl\n  description: Data.\n---\n"
        )
        (root / "schema.yaml").write_text(
            "data:\n  uri: d://{id}\n  fields:\n    content: {description: Text.}\n"
            "  metadata_keys:\n    role:\n      description: Who.\n"
            "      value_descriptions: {user: A person.}\n"
        )
        db = Database(tmp_path / "t.db")
        db.import_directory(root)
        newer = tmp_path / "data.jsonl"
        newer.write_text(
            '{"content": "b", "metadata": {"role": "user"}}\n'
            '{"content": "c", "metadata": {"role": "bot"}}\n'
        )
        assert db.import_jsonl(newer) == 2
        (row,) = db.load_collections()
        key = db.get_schema("data")["metadata_keys"]["role"]
        db.close()
        assert (row.path, row.description, row.uri) == (
            "sub/data.jsonl",
            "Data.",
            "d://{id}",
        )
        assert row.field_docs == {"content": "Text."}
        assert key["description"] == "Who."
        assert key["value_descriptions"] == {"user": "A person."}
        assert key["count"] == 2 and key["values"] == ["bot", "user"]

    def test_refresh_schema_keeps_value_descriptions(self, tmp_path):
        root = tmp_path / "archive"
        root.mkdir()
        (root / "data.jsonl").write_text('{"metadata": {"role": "user"}}\n')
        (root / "schema.yaml").write_text(
            "data:\n  metadata_keys:\n    role:\n"
            "      value_descriptions: {user: A person.}\n"
        )
        db = Database(tmp_path / "t.db")
        db.import_directory(root)
        db.insert_record("data", "x", metadata={"role": "bot"})
        db.refresh_schema("data")
        key = db.get_schema("data")["metadata_keys"]["role"]
        db.close()
        assert key["values"] == ["bot", "user"]
        assert key["value_descriptions"] == {"user": "A person."}

    def test_reimport_keeps_collection_order(self, tmp_path):
        # Decision 4: collection order is _collections rowid order.
        db = Database(tmp_path / "t.db")
        for name in ("b", "a", "c"):
            f = tmp_path / f"{name}.jsonl"
            f.write_text('{"content": "x"}\n')
            db.import_jsonl(f)
        db.import_jsonl(tmp_path / "b.jsonl")
        assert [row.name for row in db.load_collections()] == ["b", "a", "c"]
        db.close()

    def test_reimport_of_reordered_directory_follows_the_new_order(self, tmp_path):
        # Decision 4 with the directory authoritative: import_layout reorders.
        root = tmp_path / "archive"
        root.mkdir()
        for name in ("a", "b"):
            (root / f"{name}.jsonl").write_text('{"content": "x"}\n')
        readme = root / "README.md"
        readme.write_text("---\ncontents:\n- path: a.jsonl\n- path: b.jsonl\n---\n")
        db = Database(tmp_path / "t.db")
        db.import_directory(root)
        readme.write_text("---\ncontents:\n- path: b.jsonl\n- path: a.jsonl\n---\n")
        db.import_directory(root)
        assert [row.name for row in db.load_collections()] == ["b", "a"]
        db.close()
