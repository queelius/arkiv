"""Tests for arkiv CLI."""

import json
import subprocess
import sys
import pytest


def run_arkiv(*args):
    result = subprocess.run(
        [sys.executable, "-m", "arkiv.cli", *args],
        capture_output=True,
        text=True,
    )
    return result


class TestCLI:
    def test_version(self):
        from arkiv import __version__
        result = run_arkiv("--version")
        assert __version__ in result.stdout

    def test_help(self):
        result = run_arkiv("--help")
        assert "convert" in result.stdout
        assert "detect" in result.stdout
        assert "mcp" in result.stdout

    def test_convert_jsonl_to_db(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        db_path = tmp_path / "test.db"
        result = run_arkiv("convert", str(f), str(db_path))
        assert result.returncode == 0
        assert db_path.exists()

    def test_query(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        db_path = tmp_path / "test.db"
        run_arkiv("convert", str(f), str(db_path))
        result = run_arkiv(
            "query", str(db_path), "SELECT content FROM records"
        )
        assert result.returncode == 0
        assert "hello" in result.stdout

    def test_schema(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n')
        result = run_arkiv("schema", str(f))
        assert result.returncode == 0
        assert "role" in result.stdout

    def test_schema_from_db(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n')
        db_path = tmp_path / "test.db"
        run_arkiv("convert", str(f), str(db_path))
        result = run_arkiv("schema", str(db_path))
        assert result.returncode == 0
        assert "role" in result.stdout

    def test_info(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "a"}\n{"content": "b"}\n')
        db_path = tmp_path / "test.db"
        run_arkiv("convert", str(f), str(db_path))
        result = run_arkiv("info", str(db_path))
        assert result.returncode == 0
        assert "2" in result.stdout

    def test_query_nonexistent_db(self, tmp_path):
        db_path = tmp_path / "nope.db"
        result = run_arkiv("query", str(db_path), "SELECT 1")
        assert result.returncode == 1
        assert "Error" in result.stderr
        assert not db_path.exists()

    def test_info_nonexistent_db(self, tmp_path):
        db_path = tmp_path / "nope.db"
        result = run_arkiv("info", str(db_path))
        assert result.returncode == 1
        assert "Error" in result.stderr

    def test_schema_nonexistent_db(self, tmp_path):
        db_path = tmp_path / "nope.db"
        result = run_arkiv("schema", str(db_path))
        assert result.returncode == 1
        assert "Error" in result.stderr

    def test_double_convert_no_duplicates(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        db_path = tmp_path / "test.db"
        run_arkiv("convert", str(f), str(db_path))
        run_arkiv("convert", str(f), str(db_path))
        result = run_arkiv(
            "query", str(db_path), "SELECT COUNT(*) as cnt FROM records"
        )
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert data[0]["cnt"] == 1

    # --- info on JSONL ---

    def test_info_jsonl(self, tmp_path):
        f = tmp_path / "conversations.jsonl"
        f.write_text('{"content": "a", "metadata": {"role": "user"}}\n{"content": "b"}\n')
        result = run_arkiv("info", str(f))
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert data["total_records"] == 2
        assert "conversations" in data["collections"]

    def test_info_jsonl_shows_schema_keys(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n{"metadata": {"role": "assistant"}}\n')
        result = run_arkiv("info", str(f))
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert "role" in data["collections"]["test"].get("metadata_keys", {})

    # --- helpful errors for JSONL on DB-only commands ---

    def test_query_jsonl_auto_creates_db(self, tmp_path):
        """Querying a JSONL file auto-creates a sibling .db and returns results."""
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        result = run_arkiv("query", str(f), "SELECT content FROM records")
        assert result.returncode == 0
        assert "hello" in result.stdout
        assert (tmp_path / "test.db").exists()

    # --- detect command ---

    def test_detect_valid_jsonl(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"content": "hello", "mimetype": "text/plain", "metadata": {"role": "user"}}\n'
            '{"content": "world"}\n'
        )
        result = run_arkiv("detect", str(f))
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert data["valid_jsonl"] is True
        assert data["total_records"] == 2

    def test_detect_shows_fields_and_keys(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hi", "metadata": {"lang": "en"}}\n')
        result = run_arkiv("detect", str(f))
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert "content" in data["fields_used"]
        assert "lang" in data["metadata_keys"]

    def test_detect_warns_on_invalid_lines(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "ok"}\nnot json\n{"content": "fine"}\n')
        result = run_arkiv("detect", str(f))
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert data["valid_jsonl"] is False  # parse errors make it invalid
        assert data["total_records"] == 2
        assert len(data["warnings"]) > 0

    def test_detect_warns_unknown_fields(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hi", "url": "https://example.com"}\n')
        result = run_arkiv("detect", str(f))
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert data["valid_jsonl"] is True  # unknown fields are warnings, not errors
        assert "url" in data["unknown_fields"]
        assert any("uri" in w for w in data["warnings"])

    def test_detect_warns_on_metadata_top_level_collision(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"role": "user", "metadata": {"role": "system"}}\n')
        result = run_arkiv("detect", str(f))
        assert result.returncode == 0
        data = json.loads(result.stdout)
        # The collision is surfaced and the metadata value is the one kept.
        assert any(
            "role" in w and "collid" in w.lower() for w in data["warnings"]
        )

    def test_detect_empty_file(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text("")
        result = run_arkiv("detect", str(f))
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert data["total_records"] == 0

    # --- detect --strict ---

    def test_detect_strict_exits_1_on_warnings(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"url": "https://example.com"}\n')
        result = run_arkiv("detect", "--strict", str(f))
        assert result.returncode == 1

    def test_detect_strict_exits_0_when_clean(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"uri": "https://example.com", "content": "hi"}\n')
        result = run_arkiv("detect", "--strict", str(f))
        assert result.returncode == 0

    # --- detect --fix ---

    def test_fix_duplicates_url_to_uri(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"url": "https://example.com", "content": "hi"}\n')
        result = run_arkiv("fix", str(f))
        assert result.returncode == 0
        assert "fixed" in result.stdout.lower() or "uri" in result.stdout.lower()
        # Verify the file was rewritten with uri added, url preserved
        import json as json_mod
        line = f.read_text().strip()
        obj = json_mod.loads(line)
        assert obj["uri"] == "https://example.com"
        assert obj["url"] == "https://example.com"

    def test_fix_skips_if_target_exists(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"url": "old", "uri": "correct", "content": "hi"}\n')
        result = run_arkiv("fix", str(f))
        assert result.returncode == 0
        import json as json_mod
        obj = json_mod.loads(f.read_text().strip())
        assert obj["uri"] == "correct"
        assert obj["url"] == "old"

    def test_fix_idempotent(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"url": "https://example.com"}\n')
        run_arkiv("fix", str(f))
        content_after_first = f.read_text()
        run_arkiv("fix", str(f))
        content_after_second = f.read_text()
        assert content_after_first == content_after_second

    # --- mcp subcommand ---

    def test_mcp_in_help(self):
        result = run_arkiv("--help")
        assert "mcp" in result.stdout

    def test_convert_db_to_dir(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        db_path = tmp_path / "test.db"
        run_arkiv("convert", str(f), str(db_path))
        out = tmp_path / "exported"
        result = run_arkiv("convert", str(db_path), str(out))
        assert result.returncode == 0
        assert (out / "test.jsonl").exists()
        assert (out / "README.md").exists()
        assert (out / "schema.yaml").exists()

    def test_convert_readme_to_db(self, tmp_path):
        (tmp_path / "data.jsonl").write_text('{"content": "hello"}\n')
        readme_text = (
            "---\nname: Test\ncontents:\n- path: data.jsonl\n---\n# Test\n"
        )
        (tmp_path / "README.md").write_text(readme_text)
        db_path = tmp_path / "test.db"
        result = run_arkiv(
            "convert", str(tmp_path / "README.md"), str(db_path)
        )
        assert result.returncode == 0
        assert "1" in result.stdout

    def test_convert_directory_to_db(self, tmp_path):
        archive_dir = tmp_path / "archive"
        archive_dir.mkdir()
        (archive_dir / "data.jsonl").write_text('{"content": "hello"}\n')
        readme_text = (
            "---\nname: Test\ncontents:\n- path: data.jsonl\n---\n# Test\n"
        )
        (archive_dir / "README.md").write_text(readme_text)
        db_path = tmp_path / "test.db"
        result = run_arkiv(
            "convert", str(archive_dir), str(db_path)
        )
        assert result.returncode == 0
        assert "1" in result.stdout

    def test_convert_empty_directory_fails(self, tmp_path):
        archive_dir = tmp_path / "archive"
        archive_dir.mkdir()
        db_path = tmp_path / "test.db"
        result = run_arkiv(
            "convert", str(archive_dir), str(db_path)
        )
        assert result.returncode == 1
        assert "no" in result.stderr.lower() or "readme" in result.stderr.lower()

    def test_convert_colliding_archive_exits_1(self, tmp_path):
        archive_dir = tmp_path / "archive"
        archive_dir.mkdir()
        (archive_dir / "data.jsonl").write_text('{"content": "flat"}\n')
        (archive_dir / "data").mkdir()
        (archive_dir / "data" / "data.jsonl").write_text('{"content": "nested"}\n')
        (archive_dir / "data" / "README.md").write_text(
            "---\ncontents:\n- path: data.jsonl\n---\n"
        )
        (archive_dir / "README.md").write_text(
            "---\ncontents:\n- path: data.jsonl\n- path: data/\n---\n"
        )
        db_path = tmp_path / "test.db"
        result = run_arkiv("convert", str(archive_dir), str(db_path))
        assert result.returncode == 1
        assert "collision" in result.stderr.lower()

    def test_convert_preserves_readme_metadata(self, tmp_path):
        (tmp_path / "data.jsonl").write_text('{"content": "hello"}\n')
        readme_text = (
            "---\nname: CLI test archive\ndescription: A test\n"
            "contents:\n- path: data.jsonl\n  description: Test data\n---\n"
            "# CLI test archive\n"
        )
        (tmp_path / "README.md").write_text(readme_text)
        db_path = tmp_path / "test.db"
        run_arkiv("convert", str(tmp_path / "README.md"), str(db_path))
        out = tmp_path / "exported"
        result = run_arkiv("convert", str(db_path), str(out))
        assert result.returncode == 0

        import yaml
        readme_text = (out / "README.md").read_text()
        # Parse frontmatter
        from arkiv.readme import parse_readme
        exported = parse_readme(out / "README.md")
        assert exported.frontmatter["name"] == "CLI test archive"
        assert exported.frontmatter["description"] == "A test"
        coll_by_path = {
            c["path"]: c for c in exported.frontmatter.get("contents", [])
        }
        assert coll_by_path["data.jsonl"]["description"] == "Test data"

    # --- convert auto-detection and flag routing ---

    def test_convert_directory_no_output_writes_arkiv_db_inside(self, tmp_path):
        """When input is a directory and no output is given, arkiv.db is
        written inside the directory (refresh workflow)."""
        archive = tmp_path / "archive"
        archive.mkdir()
        (archive / "data.jsonl").write_text('{"content": "hi"}\n')
        (archive / "README.md").write_text(
            "---\nname: Test\ncontents:\n- path: data.jsonl\n---\n"
        )
        result = run_arkiv("convert", str(archive))
        assert result.returncode == 0, result.stderr
        assert (archive / "arkiv.db").exists()

    def test_convert_db_no_output_writes_exported_directory(self, tmp_path):
        """When input is .db and no output is given, ./exported/ is used."""
        f = tmp_path / "data.jsonl"
        f.write_text('{"content": "hi"}\n')
        db_path = tmp_path / "archive.db"
        run_arkiv("convert", str(f), str(db_path))

        # Run convert with no output from a cwd we can control
        import subprocess as sp
        result = sp.run(
            [sys.executable, "-m", "arkiv.cli", "convert", str(db_path)],
            capture_output=True,
            text=True,
            cwd=str(tmp_path),
        )
        assert result.returncode == 0, result.stderr
        assert (tmp_path / "exported" / "README.md").exists()

    def test_convert_nested_flag_works_when_producing_directory(self, tmp_path):
        f = tmp_path / "data.jsonl"
        f.write_text('{"content": "hi"}\n')
        db_path = tmp_path / "archive.db"
        run_arkiv("convert", str(f), str(db_path))
        out = tmp_path / "nested_out"
        result = run_arkiv("convert", str(db_path), str(out), "--nested")
        assert result.returncode == 0, result.stderr
        assert (out / "data").is_dir()
        assert (out / "data" / "data.jsonl").exists()

    def test_convert_nested_flag_rejected_when_producing_database(self, tmp_path):
        f = tmp_path / "data.jsonl"
        f.write_text('{"content": "hi"}\n')
        db_path = tmp_path / "archive.db"
        result = run_arkiv("convert", str(f), str(db_path), "--nested")
        assert result.returncode == 1
        assert "--nested" in result.stderr or "producing a directory" in result.stderr

    def test_convert_since_flag_works_when_producing_directory(self, tmp_path):
        f = tmp_path / "data.jsonl"
        f.write_text(
            '{"timestamp": "2023-06-01", "content": "old"}\n'
            '{"timestamp": "2024-06-01", "content": "new"}\n'
        )
        db_path = tmp_path / "archive.db"
        run_arkiv("convert", str(f), str(db_path))
        out = tmp_path / "sliced"
        result = run_arkiv(
            "convert", str(db_path), str(out), "--since", "2024-01-01"
        )
        assert result.returncode == 0, result.stderr
        lines = (out / "data.jsonl").read_text().strip().split("\n")
        assert len(lines) == 1

    def test_convert_jsonl_to_db_requires_explicit_output(self, tmp_path):
        """A single file can't default its output; user must specify."""
        f = tmp_path / "data.jsonl"
        f.write_text('{"content": "hi"}\n')
        result = run_arkiv("convert", str(f))
        assert result.returncode == 1
        assert "output" in result.stderr.lower()

    def test_convert_rejects_nondb_output_when_producing_database(self, tmp_path):
        """If input is not .db and output is not .db, that's nonsense."""
        f = tmp_path / "data.jsonl"
        f.write_text('{"content": "hi"}\n')
        out = tmp_path / "whatever.txt"
        result = run_arkiv("convert", str(f), str(out))
        assert result.returncode == 1
        assert ".db" in result.stderr

    # --- detect with schema.yaml ---

    def test_detect_with_schema_warns_missing_key(self, tmp_path):
        """Key in schema.yaml but not in data → warning."""
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n')
        schema_yaml = (
            "test:\n  record_count: 1\n  metadata_keys:\n"
            "    role:\n      type: string\n      count: 1\n"
            "    old_key:\n      type: string\n      count: 5\n"
            "      description: Deprecated\n"
        )
        (tmp_path / "schema.yaml").write_text(schema_yaml)

        result = run_arkiv("detect", str(f))
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert any("old_key" in w and "not found" in w for w in data["warnings"])

    def test_detect_with_schema_info_undocumented(self, tmp_path):
        """Key in data but not in schema.yaml → info."""
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"role": "user", "extra": "val"}}\n')
        schema_yaml = (
            "test:\n  record_count: 1\n  metadata_keys:\n"
            "    role:\n      type: string\n      count: 1\n"
        )
        (tmp_path / "schema.yaml").write_text(schema_yaml)

        result = run_arkiv("detect", str(f))
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert any("extra" in i for i in data.get("schema_info", []))

    def test_detect_with_schema_type_mismatch(self, tmp_path):
        """Type mismatch between schema and data → warning."""
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"count": 42}}\n')
        schema_yaml = (
            "test:\n  record_count: 1\n  metadata_keys:\n"
            "    count:\n      type: string\n      count: 1\n"
        )
        (tmp_path / "schema.yaml").write_text(schema_yaml)

        result = run_arkiv("detect", str(f))
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert any("Type mismatch" in w for w in data["warnings"])

    def test_detect_strict_with_schema_warnings(self, tmp_path):
        """Schema warnings should trigger --strict exit 1."""
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n')
        schema_yaml = (
            "test:\n  record_count: 1\n  metadata_keys:\n"
            "    role:\n      type: string\n      count: 1\n"
            "    missing:\n      type: string\n      count: 5\n"
        )
        (tmp_path / "schema.yaml").write_text(schema_yaml)

        result = run_arkiv("detect", "--strict", str(f))
        assert result.returncode == 1

    def test_detect_without_schema_unchanged(self, tmp_path):
        """Without schema.yaml, no schema_info field."""
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n')
        result = run_arkiv("detect", str(f))
        assert result.returncode == 0
        data = json.loads(result.stdout)
        assert "schema_info" not in data


class TestAutoCreateDb:
    """arkiv query and arkiv mcp accept directories and JSONL files,
    auto-creating arkiv.db on first use."""

    def test_query_directory_auto_creates_arkiv_db(self, tmp_path):
        archive = tmp_path / "archive"
        archive.mkdir()
        (archive / "data.jsonl").write_text('{"content": "hello"}\n')
        (archive / "README.md").write_text(
            "---\nname: Test\ncontents:\n- path: data.jsonl\n---\n"
        )

        result = run_arkiv("query", str(archive), "SELECT content FROM records")
        assert result.returncode == 0
        assert "hello" in result.stdout
        assert (archive / "arkiv.db").exists()

    def test_query_directory_reuses_existing_db(self, tmp_path):
        archive = tmp_path / "archive"
        archive.mkdir()
        (archive / "data.jsonl").write_text('{"content": "first"}\n')
        (archive / "README.md").write_text(
            "---\nname: Test\ncontents:\n- path: data.jsonl\n---\n"
        )

        # First query creates the db
        run_arkiv("query", str(archive), "SELECT content FROM records")

        # Second query, directory unchanged: reuses the existing db.
        # (When the directory DOES change, the db is rebuilt instead;
        # see TestAutoDbFreshness.)
        result = run_arkiv("query", str(archive), "SELECT content FROM records")
        assert result.returncode == 0
        assert "first" in result.stdout

    def test_query_directory_no_readme_imports_all_jsonl(self, tmp_path):
        archive = tmp_path / "archive"
        archive.mkdir()
        (archive / "a.jsonl").write_text('{"content": "alpha"}\n')
        (archive / "b.jsonl").write_text('{"content": "beta"}\n')

        result = run_arkiv(
            "query", str(archive), "SELECT content FROM records ORDER BY content"
        )
        assert result.returncode == 0
        assert "alpha" in result.stdout
        assert "beta" in result.stdout

    def test_query_single_jsonl_auto_creates_db(self, tmp_path):
        f = tmp_path / "notes.jsonl"
        f.write_text('{"content": "remember this"}\n')

        result = run_arkiv("query", str(f), "SELECT content FROM records")
        assert result.returncode == 0
        assert "remember this" in result.stdout
        assert (tmp_path / "notes.db").exists()

    def test_query_db_file_still_works(self, tmp_path):
        """Passing a .db file directly continues to work as before."""
        f = tmp_path / "data.jsonl"
        f.write_text('{"content": "hello"}\n')
        db_path = tmp_path / "my.db"
        run_arkiv("convert", str(f), str(db_path))
        result = run_arkiv("query", str(db_path), "SELECT content FROM records")
        assert result.returncode == 0
        assert "hello" in result.stdout


class TestBundleNotAutoExtracted:
    """Bundles are transport containers. query and mcp do not auto-extract.
    The user must unpack first via convert."""

    def _seed_bundle(self, tmp_path, name="archive.zip"):
        """Create a simple .zip bundle with a valid arkiv archive inside."""
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.jsonl").write_text('{"content": "inside bundle"}\n')
        (src / "README.md").write_text(
            "---\nname: Test\ncontents:\n- path: data.jsonl\n---\n"
        )
        bundle = tmp_path / name
        from arkiv.bundle import pack_bundle
        pack_bundle(src, bundle)
        # Remove the source dir so we only have the bundle
        import shutil
        shutil.rmtree(src)
        return bundle

    def test_query_zip_rejected_with_helpful_error(self, tmp_path):
        bundle = self._seed_bundle(tmp_path, "archive.zip")
        result = run_arkiv("query", str(bundle), "SELECT content FROM records")
        assert result.returncode == 1
        assert "packed bundle" in result.stderr.lower()
        assert "unpack" in result.stderr.lower() or "convert" in result.stderr.lower()
        # Verify no sibling directory was silently created
        assert not (tmp_path / "archive").exists()

    def test_query_tar_gz_rejected(self, tmp_path):
        bundle = self._seed_bundle(tmp_path, "archive.tar.gz")
        result = run_arkiv("query", str(bundle), "SELECT content FROM records")
        assert result.returncode == 1
        assert "packed bundle" in result.stderr.lower()

    def test_mcp_zip_rejected(self, tmp_path):
        bundle = self._seed_bundle(tmp_path, "archive.zip")
        result = run_arkiv("mcp", str(bundle))
        assert result.returncode == 1
        assert "packed bundle" in result.stderr.lower()

    def test_convert_zip_to_db_works(self, tmp_path):
        """convert is explicit, so bundle unpack is appropriate."""
        bundle = self._seed_bundle(tmp_path, "archive.zip")
        db_path = tmp_path / "archive.db"
        result = run_arkiv("convert", str(bundle), str(db_path))
        assert result.returncode == 0
        # Query the resulting db normally
        query_result = run_arkiv("query", str(db_path), "SELECT content FROM records")
        assert query_result.returncode == 0
        assert "inside bundle" in query_result.stdout


class TestSqliteExtensionRecognition:
    """schema/info/detect/fix must treat .sqlite and .sqlite3 as databases,
    consistently with convert/query/mcp (which use _is_db_path)."""

    def _seed_sqlite(self, tmp_path, name):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello", "metadata": {"role": "user"}}\n')
        db_path = tmp_path / name
        run_arkiv("convert", str(f), str(db_path))
        return db_path

    @pytest.mark.parametrize("ext", ["sqlite", "sqlite3"])
    def test_schema_reads_sqlite_extension(self, tmp_path, ext):
        db_path = self._seed_sqlite(tmp_path, f"archive.{ext}")
        result = run_arkiv("schema", str(db_path))
        assert result.returncode == 0, result.stderr
        # Output is the DB schema map (keyed by collection), valid JSON.
        out = json.loads(result.stdout)
        assert "test" in out

    @pytest.mark.parametrize("ext", ["sqlite", "sqlite3"])
    def test_info_reads_sqlite_extension(self, tmp_path, ext):
        db_path = self._seed_sqlite(tmp_path, f"archive.{ext}")
        result = run_arkiv("info", str(db_path))
        assert result.returncode == 0, result.stderr
        out = json.loads(result.stdout)
        assert out["total_records"] == 1

    @pytest.mark.parametrize("ext", ["sqlite", "sqlite3"])
    def test_detect_rejects_sqlite_with_friendly_message(self, tmp_path, ext):
        db_path = self._seed_sqlite(tmp_path, f"archive.{ext}")
        result = run_arkiv("detect", str(db_path))
        assert result.returncode == 1
        # Friendly guidance, not a raw UTF-8 decode traceback.
        assert "SQLite database" in result.stderr
        assert "0x89" not in result.stderr


class TestStatus:
    def _make_archive(self, tmp_path):
        d = tmp_path / "arch"
        d.mkdir()
        (d / "data.jsonl").write_text('{"content": "a"}\n')
        (d / "README.md").write_text(
            "---\ncontents:\n- path: data.jsonl\n---\n"
        )
        return d

    def test_status_in_sync(self, tmp_path):
        d = self._make_archive(tmp_path)
        run_arkiv("convert", str(d))  # writes arkiv.db inside, fingerprints
        result = run_arkiv("status", str(d))
        assert result.returncode == 0, result.stderr
        out = json.loads(result.stdout)
        assert out["in_sync"] is True
        assert "in sync" in out["status"].lower()

    def test_status_directory_changed(self, tmp_path):
        d = self._make_archive(tmp_path)
        run_arkiv("convert", str(d))
        (d / "data.jsonl").write_text(
            '{"content": "a"}\n{"content": "b"}\n'
        )
        result = run_arkiv("status", str(d))
        out = json.loads(result.stdout)
        assert out["in_sync"] is False
        assert out["directory_changed"] is True

    def test_status_no_database(self, tmp_path):
        d = self._make_archive(tmp_path)  # never converted
        result = run_arkiv("status", str(d))
        assert result.returncode == 0
        out = json.loads(result.stdout)
        assert "no database" in out["status"].lower()


class TestAutoDbFreshness:
    def test_query_rebuilds_stale_autodb_after_edit(self, tmp_path):
        import os

        d = tmp_path / "arch"
        d.mkdir()
        (d / "data.jsonl").write_text('{"content": "original"}\n')
        (d / "README.md").write_text(
            "---\ncontents:\n- path: data.jsonl\n---\n"
        )
        # First query auto-creates arkiv.db.
        r1 = run_arkiv("query", str(d), "SELECT content FROM records")
        assert "original" in r1.stdout

        # Edit the authoritative JSONL and make it newer than the db.
        (d / "data.jsonl").write_text('{"content": "updated"}\n')
        db_file = d / "arkiv.db"
        future = db_file.stat().st_mtime + 100
        os.utime(d / "data.jsonl", (future, future))

        # Re-query: must reflect the edit (rebuilt), not the stale cache.
        r2 = run_arkiv("query", str(d), "SELECT content FROM records")
        assert "updated" in r2.stdout
        assert "original" not in r2.stdout

    def test_query_reuses_fresh_autodb(self, tmp_path):
        # If the directory is unchanged, the cached db is reused (the .db
        # mtime stays put, i.e. it was not rebuilt).
        d = tmp_path / "arch"
        d.mkdir()
        (d / "data.jsonl").write_text('{"content": "x"}\n')
        (d / "README.md").write_text(
            "---\ncontents:\n- path: data.jsonl\n---\n"
        )
        run_arkiv("query", str(d), "SELECT content FROM records")
        mtime1 = (d / "arkiv.db").stat().st_mtime
        run_arkiv("query", str(d), "SELECT content FROM records")
        mtime2 = (d / "arkiv.db").stat().st_mtime
        assert mtime1 == mtime2


class TestAutoDbSignature:
    """Spec 7 / C2: the auto-db is rebuilt whenever the stat signature of
    the source set differs, not only when a file is newer than the db."""

    @staticmethod
    def _archive(tmp_path):
        d = tmp_path / "arch"
        d.mkdir()
        (d / "a.jsonl").write_text('{"content": "alpha"}\n')
        (d / "b.jsonl").write_text('{"content": "beta"}\n')
        return d

    @staticmethod
    def _contents(d):
        r = run_arkiv("query", str(d), "SELECT content FROM records ORDER BY content")
        assert r.returncode == 0, r.stderr
        return [row["content"] for row in json.loads(r.stdout)]

    def test_query_rebuilds_after_delete(self, tmp_path):
        d = self._archive(tmp_path)
        assert self._contents(d) == ["alpha", "beta"]
        (d / "b.jsonl").unlink()
        assert self._contents(d) == ["alpha"]

    def test_query_rebuilds_after_replace_with_older_mtime(self, tmp_path):
        import os

        d = self._archive(tmp_path)
        assert self._contents(d) == ["alpha", "beta"]
        # Replace with different content, then set the mtime far in the past
        # (as `cp -p` or a restore from backup would).
        (d / "b.jsonl").write_text('{"content": "gamma"}\n')
        os.utime(d / "b.jsonl", (1_000_000_000, 1_000_000_000))
        assert self._contents(d) == ["alpha", "gamma"]

    def test_query_rebuilds_after_rename(self, tmp_path):
        d = self._archive(tmp_path)
        assert self._contents(d) == ["alpha", "beta"]
        (d / "b.jsonl").rename(d / "c.jsonl")
        r = run_arkiv(
            "query", str(d), "SELECT DISTINCT collection FROM records ORDER BY 1"
        )
        assert [row["collection"] for row in json.loads(r.stdout)] == ["a", "c"]

    def test_jsonl_query_rebuilds_when_file_changes(self, tmp_path):
        f = tmp_path / "notes.jsonl"
        f.write_text('{"content": "one"}\n')
        r = run_arkiv("query", str(f), "SELECT content FROM records")
        assert "one" in r.stdout
        f.write_text('{"content": "two"}\n')
        r = run_arkiv("query", str(f), "SELECT content FROM records")
        assert "two" in r.stdout and "one" not in r.stdout

    def test_jsonl_query_reuses_unchanged_db(self, tmp_path):
        f = tmp_path / "notes.jsonl"
        f.write_text('{"content": "one"}\n')
        run_arkiv("query", str(f), "SELECT content FROM records")
        mtime1 = (tmp_path / "notes.db").stat().st_mtime_ns
        run_arkiv("query", str(f), "SELECT content FROM records")
        assert (tmp_path / "notes.db").stat().st_mtime_ns == mtime1

    def test_old_db_without_signature_rebuilds_once(self, tmp_path):
        from arkiv.database import Database

        d = self._archive(tmp_path)
        assert self._contents(d) == ["alpha", "beta"]
        # Simulate an auto-db written by an older arkiv: no signature.
        db = Database(d / "arkiv.db")
        db.conn.execute("DELETE FROM _metadata WHERE key = 'source_signature'")
        db.conn.commit()
        db.close()
        ino_before = (d / "arkiv.db").stat().st_ino
        assert self._contents(d) == ["alpha", "beta"]
        db = Database(d / "arkiv.db", read_only=True)
        assert db.get_metadata_value("source_signature") is not None
        db.close()
        # Rebuilt once (a new file), then reused.
        ino_rebuilt = (d / "arkiv.db").stat().st_ino
        assert ino_rebuilt != ino_before
        assert self._contents(d) == ["alpha", "beta"]
        assert (d / "arkiv.db").stat().st_ino == ino_rebuilt

    @pytest.mark.parametrize("fingerprint", [True, False])
    def test_build_database_always_stores_signature(self, tmp_path, fingerprint):
        from arkiv.database import Database, _source_signature, build_database

        d = self._archive(tmp_path)
        out = tmp_path / "out.db"
        before = _source_signature(d)
        build_database(d, out, fingerprint=fingerprint)
        db = Database(out, read_only=True)
        try:
            assert db.get_metadata_value("source_signature") == before
            has_fp = db.get_metadata_value("source_fingerprint") is not None
        finally:
            db.close()
        assert has_fp is fingerprint

    def test_signature_ignores_fixity_and_site(self, tmp_path):
        from arkiv.database import _source_signature

        d = self._archive(tmp_path)
        before = _source_signature(d)
        (d / "FIXITY.sha256").write_text("x\n")
        (d / "site").mkdir()
        (d / "site" / "index.html").write_text("<html></html>")
        assert _source_signature(d) == before
        (d / "a.jsonl").write_text('{"content": "changed"}\n')
        assert _source_signature(d) != before

    def test_build_database_from_jsonl_file(self, tmp_path):
        from arkiv.database import Database, build_database

        f = tmp_path / "notes.jsonl"
        f.write_text('{"content": "one"}\n')
        out = tmp_path / "notes.db"
        assert build_database(f, out, fingerprint=False) == 1
        db = Database(out, read_only=True)
        try:
            rows = db.query("SELECT collection, content FROM records")
            assert [(r["collection"], r["content"]) for r in rows] == [
                ("notes", "one")
            ]
            assert db.get_metadata_value("source_signature")
        finally:
            db.close()


# --- Rebuilds from scratch, never over unexported writes (L1, L2, C1) ---


def contents_of(db_path):
    from arkiv.database import Database

    db = Database(db_path, read_only=True)
    try:
        return [r["content"] for r in db.query("SELECT content FROM records")]
    finally:
        db.close()


def collections_of(db_path):
    from arkiv.database import Database

    db = Database(db_path, read_only=True)
    try:
        rows = db.query("SELECT DISTINCT collection FROM records ORDER BY collection")
        return [r["collection"] for r in rows]
    finally:
        db.close()


def _converted_archive_with_write(tmp_path):
    from arkiv.database import Database

    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "c.jsonl").write_text('{"content": "original"}\n')
    (archive / "README.md").write_text("---\ncontents:\n- path: c.jsonl\n---\n")
    assert run_arkiv("convert", str(archive)).returncode == 0
    db = Database(archive / "arkiv.db")
    db.insert_record("c", "written")
    db.close()
    return archive


def test_convert_dir_refuses_unexported_writes(tmp_path):
    archive = _converted_archive_with_write(tmp_path)
    r = run_arkiv("convert", str(archive))
    assert r.returncode == 1 and "unexported write" in r.stderr
    assert f"arkiv convert {archive / 'arkiv.db'} <directory>" in r.stderr
    assert "written" in contents_of(archive / "arkiv.db")


def test_export_into_directory_clears_unexported_writes(tmp_path):
    archive = _converted_archive_with_write(tmp_path)
    r = run_arkiv("convert", str(archive / "arkiv.db"), str(archive))
    assert r.returncode == 0, r.stderr
    r = run_arkiv("convert", str(archive))
    assert r.returncode == 0, r.stderr
    assert "written" in contents_of(archive / "arkiv.db")


def test_sliced_export_keeps_unexported_guard(tmp_path):
    archive = _converted_archive_with_write(tmp_path)
    r = run_arkiv(
        "convert",
        str(archive / "arkiv.db"),
        str(tmp_path / "slice"),
        "--since",
        "2000-01-01",
    )
    assert r.returncode == 0, r.stderr
    r = run_arkiv("convert", str(archive))
    assert r.returncode == 1 and "unexported write" in r.stderr


def test_bundle_export_keeps_unexported_guard(tmp_path):
    archive = _converted_archive_with_write(tmp_path)
    r = run_arkiv("convert", str(archive / "arkiv.db"), str(tmp_path / "out.zip"))
    assert r.returncode == 0, r.stderr
    r = run_arkiv("convert", str(archive))
    assert r.returncode == 1 and "unexported write" in r.stderr


def test_convert_jsonl_refuses_unexported_writes(tmp_path):
    archive = _converted_archive_with_write(tmp_path)
    r = run_arkiv("convert", str(archive / "c.jsonl"), str(archive / "arkiv.db"))
    assert r.returncode == 1 and "unexported write" in r.stderr
    assert "written" in contents_of(archive / "arkiv.db")


def test_failed_rebuild_keeps_previous_database(tmp_path):
    from arkiv.database import build_database

    archive = tmp_path / "archive"
    (archive / "sub").mkdir(parents=True)
    (archive / "a.jsonl").write_text('{"content": "top"}\n')
    (archive / "b.jsonl").write_text('{"content": "bee"}\n')
    (archive / "sub" / "a.jsonl").write_text('{"content": "nested"}\n')
    (archive / "README.md").write_text(
        "---\ncontents:\n- path: a.jsonl\n- path: b.jsonl\n---\n"
    )
    assert run_arkiv("convert", str(archive)).returncode == 0
    original_collections = collections_of(archive / "arkiv.db")
    assert original_collections == ["a", "b"]

    (archive / "README.md").write_text(
        "---\ncontents:\n- path: a.jsonl\n- path: sub/a.jsonl\n---\n"
    )
    with pytest.raises(ValueError, match="collision"):
        build_database(archive, archive / "arkiv.db", fingerprint=True)
    assert collections_of(archive / "arkiv.db") == original_collections
    assert not list(archive.glob(".arkiv-*"))


def test_query_on_empty_directory_errors(tmp_path):
    (tmp_path / "empty").mkdir()
    r = run_arkiv("query", str(tmp_path / "empty"), "SELECT 1")
    assert r.returncode == 1 and "no README.md and no .jsonl" in r.stderr
    assert not (tmp_path / "empty" / "arkiv.db").exists()


def test_refuse_unexported_writes_on_non_database(tmp_path):
    from arkiv.database import refuse_unexported_writes

    bogus = tmp_path / "bogus.db"
    bogus.write_text("this is not sqlite")
    with pytest.raises(ValueError):
        refuse_unexported_writes(bogus)


def test_refuse_unexported_writes_without_metadata_table(tmp_path):
    import sqlite3

    from arkiv.database import refuse_unexported_writes

    old = tmp_path / "old.db"
    conn = sqlite3.connect(str(old))
    conn.execute("CREATE TABLE records (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    refuse_unexported_writes(old)  # missing counter counts as 0
    refuse_unexported_writes(tmp_path / "missing.db")  # absent db: nothing to lose


# --- Fix round 1: read-only export source, mode/symlink, foreign dbs ---


def _simple_archive(root, content="one"):
    root.mkdir(parents=True, exist_ok=True)
    (root / "c.jsonl").write_text('{"content": "%s"}\n' % content)
    (root / "README.md").write_text("---\ncontents:\n- path: c.jsonl\n---\n")
    return root


def test_export_from_read_only_db_warns_and_succeeds(tmp_path):
    import os
    import stat

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root ignores file permissions")
    archive = _converted_archive_with_write(tmp_path)
    src = tmp_path / "ro.db"
    src.write_bytes((archive / "arkiv.db").read_bytes())
    src.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)  # 0444
    try:
        out = tmp_path / "out"
        r = run_arkiv("convert", str(src), str(out))
        assert r.returncode == 0, r.stderr
        assert "Traceback" not in r.stderr
        assert (
            f"exported, but could not record the export in {src}; "
            "the unexported-writes guard stays set" in r.stderr
        )
        assert (out / "README.md").exists()
        assert "written" in (out / "c.jsonl").read_text()
    finally:
        src.chmod(0o644)


def test_fresh_convert_follows_umask(tmp_path):
    import os
    import stat

    archive = _simple_archive(tmp_path / "archive")
    old = os.umask(0o022)
    try:
        r = run_arkiv("convert", str(archive))
    finally:
        os.umask(old)
    assert r.returncode == 0, r.stderr
    assert stat.S_IMODE((archive / "arkiv.db").stat().st_mode) == 0o644


def test_rebuild_keeps_existing_db_mode(tmp_path):
    import stat

    archive = _simple_archive(tmp_path / "archive")
    assert run_arkiv("convert", str(archive)).returncode == 0
    (archive / "arkiv.db").chmod(0o640)
    _simple_archive(archive, content="two")
    r = run_arkiv("convert", str(archive))
    assert r.returncode == 0, r.stderr
    assert stat.S_IMODE((archive / "arkiv.db").stat().st_mode) == 0o640
    assert contents_of(archive / "arkiv.db") == ["two"]


def test_rebuild_through_symlinked_db_updates_target(tmp_path):
    import os

    archive = _simple_archive(tmp_path / "archive")
    assert run_arkiv("convert", str(archive)).returncode == 0
    store = tmp_path / "store"
    store.mkdir()
    real = store / "real.db"
    os.replace(archive / "arkiv.db", real)
    try:
        os.symlink(real, archive / "arkiv.db")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported on this platform")

    _simple_archive(archive, content="two")
    r = run_arkiv("convert", str(archive))
    assert r.returncode == 0, r.stderr
    link = archive / "arkiv.db"
    assert link.is_symlink()
    assert os.readlink(link) == str(real)
    assert contents_of(real) == ["two"]
    assert not list(archive.glob(".arkiv-*"))
    assert not list(store.glob(".arkiv-*"))


def _foreign_db(path):
    import sqlite3

    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE important (x TEXT)")
    conn.execute("INSERT INTO important VALUES ('keep me')")
    conn.commit()
    conn.close()


def _foreign_rows(path):
    import sqlite3

    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT x FROM important").fetchall()
    finally:
        conn.close()


def test_convert_dir_refuses_to_replace_foreign_database(tmp_path):
    archive = _simple_archive(tmp_path / "archive")
    foreign = tmp_path / "foreign.db"
    _foreign_db(foreign)
    r = run_arkiv("convert", str(archive), str(foreign))
    assert r.returncode == 1
    assert "Traceback" not in r.stderr
    assert f"{foreign} is not an arkiv database; refusing to replace it" in r.stderr
    assert _foreign_rows(foreign) == [("keep me",)]


def test_convert_jsonl_refuses_foreign_database(tmp_path):
    archive = _simple_archive(tmp_path / "archive")
    foreign = tmp_path / "foreign.db"
    _foreign_db(foreign)
    r = run_arkiv("convert", str(archive / "c.jsonl"), str(foreign))
    assert r.returncode == 1
    assert "not an arkiv database" in r.stderr
    assert _foreign_rows(foreign) == [("keep me",)]
    from arkiv.database import Database

    db = Database(foreign, read_only=True)
    try:
        tables = {r["name"] for r in db.query("SELECT name FROM sqlite_master")}
    finally:
        db.close()
    assert "records" not in tables


def test_convert_into_missing_output_directory_errors(tmp_path):
    archive = _simple_archive(tmp_path / "archive")
    missing = tmp_path / "nope"
    r = run_arkiv("convert", str(archive), str(missing / "out.db"))
    assert r.returncode == 1
    assert f"Output directory does not exist: {missing}" in r.stderr
    assert ".arkiv-" not in r.stderr


def test_convert_tolerates_wrongly_typed_fields(tmp_path):
    shapes = [
        {"metadata": None},
        {"metadata": [1, 2]},
        {"content": {"a": 1}},
        {"content": True},
        {"mimetype": ["x"]},
        {"timestamp": 1700000000},
        {"content": {"a": 1}, "metadata": {"content": "keep"}},
        {"content": "ok", "metadata": {"k": 1}},
    ]
    src = tmp_path / "x.jsonl"
    src.write_text("".join(json.dumps(s) + "\n" for s in shapes))
    out = tmp_path / "x.db"
    r = run_arkiv("convert", str(src), str(out))
    assert r.returncode == 0, r.stderr
    assert "(8 records)" in r.stdout
    from arkiv.database import Database

    db = Database(out, read_only=True)
    try:
        rows = db.query(
            "SELECT metadata FROM records WHERE json_extract(metadata, '$.timestamp')"
            " = 1700000000"
        )
    finally:
        db.close()
    assert len(rows) == 1


def test_query_multiple_statements_is_a_clean_error(tmp_path):
    f = tmp_path / "c.jsonl"
    f.write_text('{"content": "x"}\n')
    r = run_arkiv("convert", str(f), str(tmp_path / "x.db"))
    assert r.returncode == 0, r.stderr
    r = run_arkiv("query", str(tmp_path / "x.db"), "SELECT 1; SELECT 2")
    assert r.returncode == 1, r.stderr
    assert "Error:" in r.stderr
    assert "Traceback" not in r.stderr


def _assert_clean_error(r, needle):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr and needle in r.stderr, r.stderr
    assert "Traceback" not in r.stderr


def _archive(root, readme=None, schema=None):
    root.mkdir()
    (root / "c.jsonl").write_text('{"content": "x", "metadata": {"k": "v"}}\n')
    if readme is None:
        readme = "---\ncontents:\n- path: c.jsonl\n---\n"
    (root / "README.md").write_text(readme)
    if schema is not None:
        (root / "schema.yaml").write_text(schema)
    return root


def _crafted_db(path, statements):
    import sqlite3

    from arkiv.database import Database

    Database(path).close()
    conn = sqlite3.connect(str(path))
    for sql, params in statements:
        conn.execute(sql, params)
    conn.commit()
    conn.close()


class TestMalformedInputCleanErrors:
    """Hostile or broken archives must reach the user as `Error: ...`."""

    def test_bad_yaml_in_readme_frontmatter(self, tmp_path):
        a = _archive(tmp_path / "a", readme="---\ncontents: [unclosed\n---\n")
        _assert_clean_error(run_arkiv("convert", str(a)), "invalid YAML")

    def test_bad_yaml_in_schema_yaml(self, tmp_path):
        a = _archive(tmp_path / "a", schema="c: {metadata_keys: [\n")
        _assert_clean_error(run_arkiv("convert", str(a)), "invalid YAML")

    def test_bad_yaml_in_schema_yaml_on_detect(self, tmp_path):
        a = _archive(tmp_path / "a", schema="c: {metadata_keys: [\n")
        r = run_arkiv("detect", str(a / "c.jsonl"))
        _assert_clean_error(r, "invalid YAML")

    def test_bad_yaml_in_stored_frontmatter(self, tmp_path):
        db = tmp_path / "x.db"
        _crafted_db(
            db,
            [
                (
                    "INSERT INTO _metadata (key, value) VALUES (?, ?)",
                    ("readme_frontmatter", "contents: [unclosed\n"),
                )
            ],
        )
        r = run_arkiv("convert", str(db), str(tmp_path / "out"))
        _assert_clean_error(r, "invalid YAML")

    @pytest.mark.parametrize("contents", ["5", "path: c.jsonl", "'c.jsonl'"])
    def test_non_list_contents(self, tmp_path, contents):
        a = _archive(tmp_path / "a", readme=f"---\ncontents: {contents}\n---\n")
        _assert_clean_error(run_arkiv("convert", str(a)), "contents")

    def test_non_list_contents_in_nested_readme(self, tmp_path):
        a = _archive(tmp_path / "a", readme="---\ncontents:\n- path: sub/\n---\n")
        (a / "sub").mkdir()
        (a / "sub" / "README.md").write_text("---\ncontents: 5\n---\n")
        _assert_clean_error(run_arkiv("convert", str(a)), "contents")

    def test_null_contents_is_empty(self, tmp_path):
        a = _archive(tmp_path / "a", readme="---\ncontents:\nname: x\n---\n")
        r = run_arkiv("convert", str(a))
        assert r.returncode == 0, r.stderr
        assert "(0 records)" in r.stdout
        r = run_arkiv("convert", str(a / "arkiv.db"), str(tmp_path / "out"))
        assert r.returncode == 0, r.stderr
        from arkiv.server import ArkivServer

        srv = ArkivServer(a / "arkiv.db")
        assert srv.get_manifest()["collections"] == []
        srv.close()

    def test_schema_yaml_metadata_keys_without_value(self, tmp_path):
        a = _archive(tmp_path / "a", schema="c:\n  record_count: 1\n  metadata_keys:\n")
        r = run_arkiv("convert", str(a))
        assert r.returncode == 0, r.stderr

    def test_schema_yaml_badly_typed_fields_are_dropped(self, tmp_path):
        schema = (
            "c:\n"
            "  record_count: lots\n"
            "  metadata_keys:\n"
            "    k:\n"
            "      description: {a: 1}\n"
            "      type: [string]\n"
            "      count: many\n"
            "      values: notalist\n"
            "    gone:\n"
            "      description: [x]\n"
            "      type: {t: 1}\n"
            "      count: 1.5\n"
            "      values: [2024-01-01]\n"
            "    kept:\n"
            "      description: documented\n"
            "      type: {t: 1}\n"
            "      count: 1.5\n"
        )
        a = _archive(tmp_path / "a", schema=schema)
        r = run_arkiv("convert", str(a))
        assert r.returncode == 0, r.stderr
        r = run_arkiv("schema", str(a / "arkiv.db"))
        assert r.returncode == 0, r.stderr
        keys = json.loads(r.stdout)["c"]["metadata_keys"]
        assert "description" not in keys["k"]
        assert keys["k"]["type"] == "string"
        assert keys["k"]["values"] == ["v"]
        # Spec section 3 (plan decision 11): a curated-only key with no
        # valid description is undocumented, so it does not survive.
        assert "gone" not in keys
        assert keys["kept"]["type"] == "string"
        assert keys["kept"]["values"] == []
        assert keys["kept"]["description"] == "documented"

    def test_readme_md_directory_is_not_a_readme(self, tmp_path):
        a = tmp_path / "a"
        a.mkdir()
        (a / "c.jsonl").write_text('{"content": "x"}\n')
        (a / "README.md").mkdir()
        r = run_arkiv("convert", str(a))
        assert r.returncode == 0, r.stderr
        assert "(1 records)" in r.stdout

    def test_schema_yaml_directory_is_ignored(self, tmp_path):
        a = _archive(tmp_path / "a")
        (a / "schema.yaml").mkdir()
        r = run_arkiv("convert", str(a))
        assert r.returncode == 0, r.stderr

    def test_nested_readme_and_schema_directories_are_ignored(self, tmp_path):
        a = _archive(tmp_path / "a", readme="---\ncontents:\n- path: sub/\n---\n")
        (a / "sub" / "README.md").mkdir(parents=True)
        r = run_arkiv("convert", str(a))
        assert r.returncode == 0, r.stderr
        (a / "sub" / "README.md").rmdir()
        (a / "sub" / "README.md").write_text("---\ncontents:\n- path: s.jsonl\n---\n")
        (a / "sub" / "s.jsonl").write_text('{"content": "s"}\n')
        (a / "sub" / "schema.yaml").mkdir()
        r = run_arkiv("convert", str(a))
        assert r.returncode == 0, r.stderr
        assert "(1 records)" in r.stdout

    def test_schema_yaml_directory_inside_zip(self, tmp_path):
        import zipfile

        z = tmp_path / "b.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("README.md", "---\ncontents:\n- path: c.jsonl\n---\n")
            zf.writestr("c.jsonl", '{"content": "x"}\n')
            zf.writestr("schema.yaml/", "")
        r = run_arkiv("convert", str(z), str(tmp_path / "x.db"))
        assert r.returncode == 0, r.stderr

    def test_crafted_asset_rows_that_collide_on_export(self, tmp_path):
        db = tmp_path / "x.db"
        record = "INSERT INTO records (collection, content) VALUES (?, ?)"
        asset = "INSERT INTO _assets (path, content) VALUES (?, ?)"
        _crafted_db(
            db,
            [
                (record, ("c", "x")),
                (asset, ("media/a", b"1")),
                (asset, ("media/a/b", b"2")),
            ],
        )
        r = run_arkiv("convert", str(db), str(tmp_path / "out"))
        # Now refused by the member check every writer shares, before
        # anything is written (spec section 2); 0.4.1 said "cannot write
        # asset" halfway through the export.
        _assert_clean_error(r, "cannot write 'media/a'")
        assert not (tmp_path / "out").exists()


BOM = "\ufeff"


def test_detect_reads_bom_prefixed_jsonl(tmp_path):
    f = tmp_path / "c.jsonl"
    f.write_text(BOM + '{"content": "a"}\n{"content": "b"}\n', encoding="utf-8")
    r = run_arkiv("detect", str(f))
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["valid_jsonl"] is True
    assert out["total_records"] == 2
    assert out["warnings"] == []


def test_fix_reads_bom_prefixed_jsonl_and_keeps_the_bom(tmp_path):
    f = tmp_path / "c.jsonl"
    f.write_text(BOM + '{"url": "x://1"}\n{"url": "x://2"}\n', encoding="utf-8")
    r = run_arkiv("fix", str(f))
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["fixed"] == 2
    text = f.read_text(encoding="utf-8")
    assert text.startswith(BOM)
    first = json.loads(text[1:].splitlines()[0])
    assert first["uri"] == "x://1"


def test_fix_does_not_add_a_bom(tmp_path):
    f = tmp_path / "c.jsonl"
    f.write_text('{"url": "x://1"}\n', encoding="utf-8")
    r = run_arkiv("fix", str(f))
    assert r.returncode == 0, r.stderr
    assert not f.read_text(encoding="utf-8").startswith(BOM)


@pytest.mark.parametrize("ext", [".zip", ".tar.gz"])
def test_convert_to_bundle_in_missing_directory_creates_it(tmp_path, ext):
    import sqlite3

    # Spec section 1: export writes a bundle with write_bundle, through the
    # pipeline write_archive uses, which creates the bundle's directory as a
    # directory output always did (0.4.1 packed a tempdir and refused). A
    # failed write still removes the directories it created.
    archive = _simple_archive(tmp_path / "archive")
    assert run_arkiv("convert", str(archive)).returncode == 0
    missing = tmp_path / "nope"
    r = run_arkiv("convert", str(archive / "arkiv.db"), str(missing / f"b{ext}"))
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in missing.iterdir()) == [f"b{ext}"]
    assert ".arkiv-" not in r.stderr and "Traceback" not in r.stderr
    (tmp_path / "x.db").write_bytes(b"")
    conn = sqlite3.connect(str(tmp_path / "x.db"))
    conn.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, collection TEXT)")
    conn.execute("INSERT INTO records (collection) VALUES ('media')")
    conn.commit()
    conn.close()
    gone = tmp_path / "gone"
    r = run_arkiv("convert", str(tmp_path / "x.db"), str(gone / f"b{ext}"))
    assert r.returncode == 1 and "reserved" in r.stderr
    assert not gone.exists()


def _nested_archive_db(tmp_path):
    from arkiv import write_archive

    src = tmp_path / "src"
    write_archive(
        src,
        {"a": [{"content": "x"}], "b": [{"content": "y"}]},
        name="N",
        description="n",
        generator="g 1",
        nested=True,
        datetime="2026-10-21T12:00:00Z",
    )
    db_path = tmp_path / "n.db"
    r = run_arkiv("convert", str(src), str(db_path))
    assert r.returncode == 0, r.stderr
    return db_path


def test_convert_flat_flag(tmp_path):
    db_path = _nested_archive_db(tmp_path)
    out = tmp_path / "out"
    r = run_arkiv("convert", str(db_path), str(out), "--flat")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in out.iterdir()) == [
        "README.md",
        "a.jsonl",
        "b.jsonl",
        "schema.yaml",
    ]
    # No flag: the stored (nested) layout comes back.
    again = tmp_path / "again"
    r = run_arkiv("convert", str(db_path), str(again))
    assert r.returncode == 0, r.stderr
    assert (again / "a" / "a.jsonl").is_file() and (again / "a" / "README.md").is_file()


def test_nested_and_flat_conflict(tmp_path):
    db_path = _nested_archive_db(tmp_path)
    r = run_arkiv("convert", str(db_path), str(tmp_path / "o"), "--nested", "--flat")
    assert r.returncode == 2
    assert "not allowed with" in r.stderr
    assert not (tmp_path / "o").exists()
    # Into a database --flat is a hard error, like --nested.
    src = tmp_path / "s"
    src.mkdir()
    (src / "c.jsonl").write_text('{"content": "x"}\n')
    r = run_arkiv("convert", str(src), str(tmp_path / "x.db"), "--flat")
    assert r.returncode == 1
    assert "--flat" in r.stderr and "Traceback" not in r.stderr


@pytest.mark.parametrize("ext", [".zip", ".tar.gz"])
def test_convert_db_to_zip_without_tempdir(tmp_path, monkeypatch, ext):
    import tempfile

    from arkiv import cli
    from arkiv.bundle import iter_jsonl

    db_path = _nested_archive_db(tmp_path)
    real = tempfile.TemporaryDirectory

    def guarded(*args, **kwargs):
        if sys._getframe(1).f_globals.get("__name__") == "arkiv.cli":
            raise AssertionError("cmd_convert must not stage through a tempdir")
        return real(*args, **kwargs)

    monkeypatch.setattr(tempfile, "TemporaryDirectory", guarded)
    out = tmp_path / f"out{ext}"
    monkeypatch.setattr(sys, "argv", ["arkiv", "convert", str(db_path), str(out)])
    cli.main()
    assert [r["content"] for r in iter_jsonl(out, "a/a.jsonl")] == ["x"]
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".")) == []
