"""Tests for importing via README.md."""

import json
import pytest
from arkiv.database import Database
from arkiv.readme import Readme, save_readme


class TestReadmeImport:
    def test_import_from_readme(self, tmp_path):
        # Create JSONL files
        (tmp_path / "a.jsonl").write_text('{"content": "from a"}\n')
        (tmp_path / "b.jsonl").write_text('{"content": "from b"}\n')

        # Create README.md
        readme = Readme(
            frontmatter={
                "name": "Test archive",
                "contents": [
                    {"path": "a.jsonl"},
                    {"path": "b.jsonl"},
                ],
            },
        )
        save_readme(readme, tmp_path / "README.md")

        # Import
        db = Database(tmp_path / "test.db")
        db.import_readme(tmp_path / "README.md")

        info = db.get_info()
        assert info["total_records"] == 2
        assert "a" in info["collections"]
        assert "b" in info["collections"]
        db.close()

    def test_import_readme_resolves_relative_paths(self, tmp_path):
        subdir = tmp_path / "data"
        subdir.mkdir()
        (subdir / "test.jsonl").write_text('{"content": "hello"}\n')
        readme = Readme(
            frontmatter={"contents": [{"path": "test.jsonl"}]},
        )
        save_readme(readme, subdir / "README.md")

        db = Database(tmp_path / "test.db")
        db.import_readme(subdir / "README.md")

        results = db.query("SELECT content FROM records")
        assert results[0]["content"] == "hello"
        db.close()

    def test_import_readme_stores_frontmatter(self, tmp_path):
        (tmp_path / "data.jsonl").write_text('{"content": "hello"}\n')
        readme = Readme(
            frontmatter={
                "name": "My Archive",
                "description": "Personal data",
                "datetime": "2024-06-15",
                "contents": [{"path": "data.jsonl", "description": "Test data"}],
            },
            body="# My Archive\n\nDetails here.\n",
        )
        save_readme(readme, tmp_path / "README.md")

        db = Database(tmp_path / "test.db")
        db.import_readme(tmp_path / "README.md")

        loaded = db._load_readme_metadata()
        assert loaded.frontmatter["name"] == "My Archive"
        assert loaded.frontmatter["description"] == "Personal data"
        assert "# My Archive" in loaded.body
        db.close()

    def test_import_readme_with_schema_yaml(self, tmp_path):
        (tmp_path / "convos.jsonl").write_text(
            '{"metadata": {"role": "user"}}\n'
            '{"metadata": {"role": "assistant"}}\n'
        )
        readme = Readme(
            frontmatter={"contents": [{"path": "convos.jsonl"}]},
        )
        save_readme(readme, tmp_path / "README.md")

        schema_yaml = (
            "convos:\n  record_count: 2\n  metadata_keys:\n"
            "    role:\n      description: Speaker identity\n"
            "      type: string\n      count: 2\n"
            "      values: [user, assistant]\n"
        )
        (tmp_path / "schema.yaml").write_text(schema_yaml)

        db = Database(tmp_path / "test.db")
        db.import_readme(tmp_path / "README.md")

        schema = db.get_schema("convos")
        assert schema["metadata_keys"]["role"]["description"] == "Speaker identity"
        db.close()

    def test_import_readme_skips_missing_files(self, tmp_path):
        readme = Readme(
            frontmatter={
                "contents": [
                    {"path": "exists.jsonl"},
                    {"path": "missing.jsonl"},
                ],
            },
        )
        (tmp_path / "exists.jsonl").write_text('{"content": "hello"}\n')
        save_readme(readme, tmp_path / "README.md")

        db = Database(tmp_path / "test.db")
        count = db.import_readme(tmp_path / "README.md")
        assert count == 1
        db.close()

    def test_roundtrip_readme_import_export(self, tmp_path):
        """Import README.md → export → README.md metadata survives."""
        (tmp_path / "data.jsonl").write_text(
            '{"content": "hello", "metadata": {"role": "user"}}\n'
        )
        readme = Readme(
            frontmatter={
                "name": "Test Archive",
                "description": "A test",
                "contents": [{"path": "data.jsonl", "description": "Test data"}],
            },
            body="# Test Archive\n",
        )
        save_readme(readme, tmp_path / "README.md")

        # Import
        db = Database(tmp_path / "test.db")
        db.import_readme(tmp_path / "README.md")

        # Export
        out = tmp_path / "exported"
        db.export(out)
        db.close()

        from arkiv.readme import parse_readme

        exported_readme = parse_readme(out / "README.md")
        assert exported_readme.frontmatter["name"] == "Test Archive"
        assert exported_readme.frontmatter["description"] == "A test"
        assert "# Test Archive" in exported_readme.body

        # Content descriptions survive
        coll_by_path = {
            c["path"]: c for c in exported_readme.frontmatter.get("contents", [])
        }
        assert coll_by_path["data.jsonl"]["description"] == "Test data"


class TestNestedImport:
    def test_import_nested_archive(self, tmp_path):
        """Import a nested archive (directory entries in contents)."""
        (tmp_path / "convos").mkdir()
        (tmp_path / "convos" / "convos.jsonl").write_text(
            '{"content": "hello", "metadata": {"role": "user"}}\n'
        )
        (tmp_path / "convos" / "README.md").write_text(
            "---\nname: convos\ncontents:\n- path: convos.jsonl\n---\n"
        )
        (tmp_path / "README.md").write_text(
            "---\nname: Test\ncontents:\n- path: convos/\n---\n"
        )
        db = Database(tmp_path / "test.db")
        count = db.import_readme(tmp_path / "README.md")
        assert count == 1
        result = db.query("SELECT content FROM records WHERE collection = 'convos'")
        assert len(result) == 1
        assert result[0]["content"] == "hello"
        # Only top-level README stored
        readme = db.get_readme()
        assert readme.frontmatter["name"] == "Test"
        db.close()

    def test_roundtrip_nested_export_import(self, tmp_path):
        """Database -> nested export -> import -> database is lossless."""
        db1 = Database(tmp_path / "db1.db")
        f = tmp_path / "data.jsonl"
        f.write_text('{"content": "hello", "metadata": {"x": 1}}\n')
        db1.import_jsonl(f, collection="data")
        out = tmp_path / "out"
        db1.export(out, nested=True)
        db1.close()
        # Import from nested export
        db2 = Database(tmp_path / "db2.db")
        db2.import_readme(out / "README.md")
        result = db2.query("SELECT content FROM records WHERE collection = 'data'")
        assert len(result) == 1
        assert result[0]["content"] == "hello"
        db2.close()

    def test_nested_import_merges_per_collection_schema(self, tmp_path):
        """Per-collection schema.yaml descriptions are merged on nested import."""
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "data.jsonl").write_text(
            '{"metadata": {"role": "user"}}\n'
        )
        (tmp_path / "data" / "schema.yaml").write_text(
            "data:\n  record_count: 1\n  metadata_keys:\n    role:\n      type: string\n      count: 1\n      description: Speaker identity\n"
        )
        (tmp_path / "data" / "README.md").write_text(
            "---\nname: data\ncontents:\n- path: data.jsonl\n---\n"
        )
        (tmp_path / "README.md").write_text(
            "---\nname: Test\ncontents:\n- path: data/\n---\n"
        )
        db = Database(tmp_path / "test.db")
        db.import_readme(tmp_path / "README.md")
        schema = db.get_schema("data")
        assert schema["metadata_keys"]["role"]["description"] == "Speaker identity"
        db.close()


class TestCollisionDetection:
    """Two contents entries that resolve to the same collection name must
    raise rather than silently destroy the first via replace-semantics."""

    def test_flat_and_nested_same_stem_raises(self, tmp_path):
        # Flat data.jsonl AND a nested data/ both map to collection "data".
        (tmp_path / "data.jsonl").write_text('{"content": "flat record"}\n')
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "data.jsonl").write_text(
            '{"content": "nested record"}\n'
        )
        (tmp_path / "data" / "README.md").write_text(
            "---\nname: data\ncontents:\n- path: data.jsonl\n---\n"
        )
        (tmp_path / "README.md").write_text(
            "---\nname: Test\ncontents:\n- path: data.jsonl\n- path: data/\n---\n"
        )
        db = Database(tmp_path / "test.db")
        with pytest.raises(ValueError, match="collision"):
            db.import_readme(tmp_path / "README.md")
        db.close()

    def test_collision_error_names_both_paths(self, tmp_path):
        (tmp_path / "data.jsonl").write_text('{"content": "flat"}\n')
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "data.jsonl").write_text('{"content": "nested"}\n')
        (tmp_path / "data" / "README.md").write_text(
            "---\ncontents:\n- path: data.jsonl\n---\n"
        )
        (tmp_path / "README.md").write_text(
            "---\ncontents:\n- path: data.jsonl\n- path: data/\n---\n"
        )
        db = Database(tmp_path / "test.db")
        with pytest.raises(ValueError) as exc:
            db.import_readme(tmp_path / "README.md")
        db.close()
        msg = str(exc.value)
        assert "data" in msg
        # Both colliding sources should be named so the user can rename one.
        assert "data.jsonl" in msg and "data/data.jsonl" in msg

    def test_two_subdir_entries_same_stem_raises(self, tmp_path):
        # contents lists a/data.jsonl and b/data.jsonl, both -> "data".
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        (tmp_path / "a" / "data.jsonl").write_text('{"content": "a"}\n')
        (tmp_path / "b" / "data.jsonl").write_text('{"content": "b"}\n')
        (tmp_path / "README.md").write_text(
            "---\ncontents:\n- path: a/data.jsonl\n- path: b/data.jsonl\n---\n"
        )
        db = Database(tmp_path / "test.db")
        with pytest.raises(ValueError, match="collision"):
            db.import_readme(tmp_path / "README.md")
        db.close()

    def test_same_file_listed_twice_raises(self, tmp_path):
        # C10 (spec section 4): 0.4.1 imported a repeated entry once, silently.
        (tmp_path / "conv.jsonl").write_text('{"content": "c"}\n')
        (tmp_path / "README.md").write_text(
            "---\ncontents:\n- path: conv.jsonl\n- path: conv.jsonl\n---\n"
        )
        db = Database(tmp_path / "test.db")
        with pytest.raises(ValueError, match="listed more than once"):
            db.import_readme(tmp_path / "README.md")
        db.close()

    def test_distinct_collections_do_not_collide(self, tmp_path):
        # Sanity: distinct stems import fine, no false positive.
        (tmp_path / "conv.jsonl").write_text('{"content": "c"}\n')
        (tmp_path / "notes.jsonl").write_text('{"content": "n"}\n')
        (tmp_path / "README.md").write_text(
            "---\ncontents:\n- path: conv.jsonl\n- path: notes.jsonl\n---\n"
        )
        db = Database(tmp_path / "test.db")
        count = db.import_readme(tmp_path / "README.md")
        assert count == 2
        db.close()

    def test_reimport_same_archive_no_false_collision(self, tmp_path):
        # Re-importing the same archive must NOT be flagged as a collision
        # and must stay idempotent (replace-semantics, no duplication).
        (tmp_path / "conv.jsonl").write_text(
            '{"content": "a"}\n{"content": "b"}\n'
        )
        (tmp_path / "README.md").write_text(
            "---\ncontents:\n- path: conv.jsonl\n---\n"
        )
        db = Database(tmp_path / "test.db")
        db.import_readme(tmp_path / "README.md")
        db.import_readme(tmp_path / "README.md")  # second pass: no raise
        result = db.query("SELECT COUNT(*) AS n FROM records")
        assert result[0]["n"] == 2  # not duplicated to 4
        db.close()
