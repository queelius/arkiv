"""Tests for arkiv MCP server tools (unit tests, no MCP transport)."""

import json
import time

import pytest
from arkiv.server import ArkivServer


class TestArkivServer:
    @pytest.fixture
    def server(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"content": "hello", "metadata": {"role": "user"}}\n'
            '{"content": "world", "metadata": {"role": "assistant"}}\n'
        )
        from arkiv.database import Database
        from arkiv.readme import Readme, save_readme

        # Import via README.md with metadata
        readme = Readme(
            frontmatter={
                "name": "Test archive",
                "description": "Test archive",
                "contents": [{"path": "test.jsonl", "description": "Test data"}],
            },
        )
        save_readme(readme, tmp_path / "README.md")

        db = Database(tmp_path / "test.db")
        db.import_readme(tmp_path / "README.md")
        db.close()

        srv = ArkivServer(db_path=tmp_path / "test.db")
        yield srv
        srv.close()

    def test_get_manifest(self, server):
        result = server.get_manifest()
        assert result["description"] == "Test archive"
        assert len(result["collections"]) == 1

    def test_get_manifest_has_schema(self, server):
        result = server.get_manifest()
        coll = result["collections"][0]
        assert "schema" in coll
        assert "role" in coll["schema"]["metadata_keys"]

    def test_get_manifest_has_description(self, server):
        result = server.get_manifest()
        coll = result["collections"][0]
        assert coll["description"] == "Test data"

    def test_get_schema(self, server):
        result = server.get_schema("test")
        assert "metadata_keys" in result
        assert "role" in result["metadata_keys"]

    def test_get_schema_all(self, server):
        result = server.get_schema()
        assert "test" in result

    def test_sql_query(self, server):
        results = server.sql_query(
            "SELECT content FROM records WHERE json_extract(metadata, '$.role') = 'user'"
        )
        assert len(results) == 1
        assert results[0]["content"] == "hello"

    def test_sql_query_rejects_writes(self, server):
        with pytest.raises(ValueError):
            server.sql_query("DELETE FROM records")

    def test_get_manifest_bare_import(self, tmp_path):
        """When no README metadata exists, generate from DB info."""
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        from arkiv.database import Database

        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="data")
        db.close()

        srv = ArkivServer(db_path=tmp_path / "test.db")
        result = srv.get_manifest()
        assert len(result["collections"]) == 1
        assert result["collections"][0]["file"] == "data.jsonl"
        srv.close()


class TestManifestIdentity:
    """Spec section 5: get_manifest uses the _collections table and cascade."""

    def test_manifest_uses_collections_table(self, tmp_path):
        from arkiv.archive import write_archive

        arch = tmp_path / "arch"
        write_archive(
            arch,
            {"alpha": [{"content": "a"}], "beta": [{"content": "b"}, {"content": "c"}]},
            name="Nested",
            description="A nested archive",
            generator="t",
            nested=True,
        )
        # curate a collection description in its own container README
        from arkiv.database import Database

        db = Database(tmp_path / "x.db")
        db.import_directory(arch)
        db.close()
        srv = ArkivServer(db_path=tmp_path / "x.db")
        result = srv.get_manifest()
        srv.close()
        assert result["name"] == "Nested"
        assert result["description"] == "A nested archive"
        files = {c["file"]: c["record_count"] for c in result["collections"]}
        assert files == {"alpha/alpha.jsonl": 1, "beta/beta.jsonl": 2}

    def test_manifest_collection_row_description_and_empty_collection(self, tmp_path):
        from arkiv.archive import Collection, write_archive
        from arkiv.database import Database

        arch = tmp_path / "arch"
        write_archive(
            arch,
            {
                "zed": Collection(records=[{"content": "z"}], description="Zed docs"),
                "empty": Collection(records=[], description="Nothing yet"),
            },
            name="N",
            description="D",
            generator="t",
        )
        db = Database(tmp_path / "x.db")
        db.import_directory(arch)
        db.close()
        srv = ArkivServer(db_path=tmp_path / "x.db")
        colls = srv.get_manifest()["collections"]
        srv.close()
        by_file = {c["file"]: c for c in colls}
        assert by_file["zed.jsonl"]["description"] == "Zed docs"
        assert by_file["empty.jsonl"]["description"] == "Nothing yet"
        assert by_file["empty.jsonl"]["record_count"] == 0
        # _collections (import) order
        assert [c["file"] for c in colls] == ["zed.jsonl", "empty.jsonl"]

    def test_manifest_name_fallback_for_auto_db(self, tmp_path):
        d = tmp_path / "my-archive"
        d.mkdir()
        (d / "data.jsonl").write_text('{"content": "x"}\n')
        from arkiv.database import Database

        db = Database(d / "arkiv.db")
        db.import_directory(d)
        db.close()
        srv = ArkivServer(db_path=d / "arkiv.db")
        manifest = srv.get_manifest()
        srv.close()
        assert manifest["name"] == "my-archive"
        assert "description" not in manifest

        db = Database(tmp_path / "other.db")
        db.import_directory(d)
        db.close()
        srv = ArkivServer(db_path=tmp_path / "other.db")
        assert srv.get_manifest()["name"] == "other"
        srv.close()

    def test_manifest_name_and_description_from_body(self, tmp_path):
        from arkiv.database import Database
        from arkiv.readme import Readme, save_readme

        (tmp_path / "data.jsonl").write_text('{"content": "x"}\n')
        save_readme(
            Readme(
                frontmatter={"contents": ["data.jsonl"]},
                body="# Body title\n\nBody paragraph.\n",
            ),
            tmp_path / "README.md",
        )
        db = Database(tmp_path / "x.db")
        db.import_readme(tmp_path / "README.md")
        db.close()
        srv = ArkivServer(db_path=tmp_path / "x.db")
        manifest = srv.get_manifest()
        srv.close()
        assert manifest["name"] == "Body title"
        assert manifest["description"] == "Body paragraph."

    def test_manifest_old_db(self, tmp_path):
        """Review Focus 5: a 0.4 database (no _collections) read-only."""
        import sqlite3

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
        conn.execute("INSERT INTO records (collection, content) VALUES ('notes', 'hi')")
        conn.execute(
            "INSERT INTO _metadata VALUES ('readme_frontmatter', ?)",
            (
                "name: Old\ndescription: Old archive\ncontents:\n"
                "- path: notes.jsonl\n  description: Old notes\n",
            ),
        )
        conn.commit()
        conn.close()
        srv = ArkivServer(db_path=p)
        result = srv.get_manifest()
        srv.close()
        assert result["name"] == "Old"
        assert result["description"] == "Old archive"
        assert result["collections"][0]["file"] == "notes.jsonl"
        assert result["collections"][0]["description"] == "Old notes"
        assert result["collections"][0]["record_count"] == 1

    def test_manifest_old_db_uses_the_export_description_rule(self, tmp_path):
        """Final review F4b: a listed notes.pdf (same stem) must not hide
        notes.jsonl's description, and the manifest describes each
        collection exactly as export does (one rule)."""
        import sqlite3

        import yaml

        from arkiv.database import Database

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
        conn.executemany(
            "INSERT INTO records (collection, content) VALUES (?, ?)",
            [("notes", "hi"), ("mail", "m")],
        )
        conn.execute(
            "INSERT INTO _metadata VALUES ('readme_frontmatter', ?)",
            (
                "name: Old\ncontents:\n"
                "- path: notes.jsonl\n  description: Old notes\n"
                "- path: notes.pdf\n"
                "- path: mail/\n  description: Old mail\n",
            ),
        )
        conn.commit()
        conn.close()
        srv = ArkivServer(db_path=p)
        manifest = srv.get_manifest()
        srv.close()
        described = {c["file"]: c.get("description") for c in manifest["collections"]}
        assert described == {"mail.jsonl": "Old mail", "notes.jsonl": "Old notes"}

        db = Database(p, read_only=True)
        db.export(tmp_path / "out")
        db.close()
        schema = yaml.safe_load((tmp_path / "out" / "schema.yaml").read_text())
        assert {f"{n}.jsonl": s.get("description") for n, s in schema.items()} == (
            described
        )


class TestWritableServer:
    def test_insert_record_via_server(self, tmp_path):
        """Write via Database.insert_record, read back via ArkivServer."""
        from arkiv.database import Database

        db = Database(tmp_path / "test.db")
        db.insert_record("test", "hello", metadata={"key": "val"})
        db.close()

        srv = ArkivServer(db_path=tmp_path / "test.db")
        result = srv.sql_query("SELECT content FROM records WHERE collection = 'test'")
        assert len(result) == 1
        assert result[0]["content"] == "hello"
        srv.close()

    def test_writable_server_can_write(self, tmp_path):
        """ArkivServer with writable=True opens DB in read-write mode."""
        srv = ArkivServer(db_path=tmp_path / "test.db", writable=True)
        result = srv.db.insert_record("test", "written via writable server")
        assert result["id"] is not None
        rows = srv.sql_query("SELECT content FROM records WHERE collection = 'test'")
        assert len(rows) == 1
        srv.close()

    def test_readonly_server_cannot_write(self, tmp_path):
        """ArkivServer without writable flag opens DB read-only."""
        # Create DB first so it exists for read-only open
        from arkiv.database import Database

        db = Database(tmp_path / "test.db")
        db.close()

        srv = ArkivServer(db_path=tmp_path / "test.db")
        # read_only DB should reject writes
        with pytest.raises(Exception):
            srv.db.insert_record("test", "should fail")


class TestRunSqlCapped:
    """The MCP sql_query surface must bound rows returned to the LLM so a
    broad query cannot exfiltrate or OOM the whole archive."""

    def _server(self, tmp_path, n_rows):
        from arkiv.database import Database

        f = tmp_path / "data.jsonl"
        f.write_text(
            "".join(f'{{"content": "r{i}"}}\n' for i in range(n_rows))
        )
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="data")
        db.close()
        return ArkivServer(db_path=tmp_path / "test.db")

    def test_truncates_and_flags(self, tmp_path):
        srv = self._server(tmp_path, n_rows=10)
        out = srv.run_sql_capped("SELECT content FROM records", max_rows=3)
        srv.close()
        assert out["truncated"] is True
        assert out["row_count"] == 3
        assert len(out["rows"]) == 3
        assert "note" in out

    def test_not_truncated_when_under_cap(self, tmp_path):
        srv = self._server(tmp_path, n_rows=2)
        out = srv.run_sql_capped("SELECT content FROM records", max_rows=10)
        srv.close()
        assert out["truncated"] is False
        assert out["row_count"] == 2
        assert "note" not in out

    def test_rejects_writes(self, tmp_path):
        srv = self._server(tmp_path, n_rows=1)
        with pytest.raises(ValueError):
            srv.run_sql_capped("DELETE FROM records", max_rows=10)
        srv.close()


class TestServerUsableAfterQuery:
    def test_schema_and_manifest_after_sql_query(self, tmp_path):
        from arkiv.database import Database

        f = tmp_path / "data.jsonl"
        f.write_text('{"content": "r", "metadata": {"k": "v"}}\n')
        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="data")
        db.close()
        srv = ArkivServer(db_path=tmp_path / "test.db")
        assert srv.run_sql_capped("SELECT 1 AS one", max_rows=10)["rows"] == [
            {"one": 1}
        ]
        assert "data" in srv.get_schema()
        manifest = srv.get_manifest()
        assert [c["record_count"] for c in manifest["collections"]] == [1]
        srv.close()

    def test_write_record_after_sql_query(self, tmp_path):
        srv = ArkivServer(db_path=tmp_path / "w.db", writable=True)
        srv.run_sql_capped("SELECT 1", max_rows=10)
        out = srv.write_record("notes", "hello")
        srv.close()
        assert "id" in out, out


class TestWriteRecordMethod:
    """ArkivServer.write_record holds the MCP write tool's logic (so the
    error paths are testable). Returns a result dict or {'error': ...}."""

    def _writable(self, tmp_path):
        return ArkivServer(db_path=tmp_path / "w.db", writable=True)

    def test_success(self, tmp_path):
        srv = self._writable(tmp_path)
        out = srv.write_record("notes", "hello", metadata='{"k": "v"}')
        srv.close()
        assert "id" in out
        assert out["collection"] == "notes"

    def test_invalid_metadata_json(self, tmp_path):
        srv = self._writable(tmp_path)
        out = srv.write_record("notes", "hi", metadata="{not json")
        srv.close()
        assert "error" in out
        assert "JSON" in out["error"]

    def test_non_dict_metadata(self, tmp_path):
        srv = self._writable(tmp_path)
        out = srv.write_record("notes", "hi", metadata="[1, 2, 3]")
        srv.close()
        assert "error" in out
        assert "object" in out["error"]

    def test_bad_collection_name(self, tmp_path):
        srv = self._writable(tmp_path)
        out = srv.write_record("../escape", "hi")
        srv.close()
        assert "error" in out

    def test_read_only_server_refuses_write(self, tmp_path):
        from arkiv.database import Database

        Database(tmp_path / "ro.db").close()
        srv = ArkivServer(db_path=tmp_path / "ro.db")  # not writable
        out = srv.write_record("notes", "hi")
        srv.close()
        assert "error" in out
        srv.close()


INFINITE = (
    "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) "
    "SELECT count(*) FROM c"
)


class TestQueryLimits:
    """The MCP sql_query surface must bound time and cell size, not just rows:
    a recursive CTE can hang the server and one huge cell can flood the
    model's context."""

    @pytest.fixture
    def server(self, tmp_path):
        f = tmp_path / "data.jsonl"
        f.write_text('{"content": "hello"}\n')
        from arkiv.database import Database

        db = Database(tmp_path / "test.db")
        db.import_jsonl(f, collection="data")
        db.close()
        srv = ArkivServer(db_path=tmp_path / "test.db")
        yield srv
        srv.close()

    @pytest.fixture
    def writable_server(self, tmp_path):
        srv = ArkivServer(db_path=tmp_path / "w.db", writable=True)
        yield srv
        srv.close()

    def test_sql_query_times_out(self, server):
        t0 = time.monotonic()
        with pytest.raises(ValueError, match="time limit"):
            server.run_sql_capped(INFINITE, timeout_s=0.2)
        assert time.monotonic() - t0 < 5

    def test_timeout_message_names_the_limit(self, server):
        with pytest.raises(ValueError, match="0.2 second time limit"):
            server.run_sql_capped(INFINITE, timeout_s=0.2)

    def test_timeout_does_not_leak_into_next_query(self, server):
        with pytest.raises(ValueError):
            server.run_sql_capped(INFINITE, timeout_s=0.2)
        sql = (
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c "
            "WHERE x < 200000) SELECT count(*) AS n FROM c"
        )
        assert server.db.query(sql) == [{"n": 200000}]

    def test_other_operational_errors_are_not_reported_as_timeouts(self, server):
        with pytest.raises(ValueError) as exc:
            server.run_sql_capped("SELECT nope FROM records", timeout_s=5)
        assert "time limit" not in str(exc.value)

    def test_fast_query_succeeds_within_timeout(self, server):
        out = server.run_sql_capped("SELECT content FROM records", timeout_s=5)
        assert out["rows"] == [{"content": "hello"}]
        assert "cells_truncated" not in out

    def test_default_limits(self):
        from arkiv import server as srv

        assert srv.DEFAULT_QUERY_TIMEOUT_S == 10.0
        assert srv.DEFAULT_MAX_CELL_CHARS == 100_000

    def test_long_cell_is_truncated(self, writable_server):
        writable_server.write_record("c", "x" * 500)
        r = writable_server.run_sql_capped(
            "SELECT content FROM records", max_cell_chars=100
        )
        assert r["rows"][0]["content"] == "x" * 100
        assert r["cells_truncated"] == 1
        assert "100" in r["note"]

    def test_bytes_cell_is_truncated(self, server):
        r = server.run_sql_capped(
            "SELECT randomblob(500) AS b, 'ok' AS s", max_cell_chars=100
        )
        assert len(r["rows"][0]["b"]) == 100
        assert r["rows"][0]["s"] == "ok"
        assert r["cells_truncated"] == 1

    def test_cell_at_limit_is_untouched(self, writable_server):
        writable_server.write_record("c", "x" * 100)
        r = writable_server.run_sql_capped(
            "SELECT content FROM records", max_cell_chars=100
        )
        assert r["rows"][0]["content"] == "x" * 100
        assert "cells_truncated" not in r
        assert "note" not in r

    def test_cell_and_row_truncation_notes_combine(self, writable_server):
        for _ in range(3):
            writable_server.write_record("c", "x" * 500)
        r = writable_server.run_sql_capped(
            "SELECT content FROM records", max_rows=2, max_cell_chars=100
        )
        assert r["truncated"] is True
        assert r["cells_truncated"] == 2
        assert "LIMIT/OFFSET" in r["note"]
        assert "100" in r["note"]
