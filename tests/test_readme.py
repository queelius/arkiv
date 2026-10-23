"""Tests for arkiv.readme."""

import pytest
from arkiv.readme import (
    Readme,
    archive_identity,
    split_frontmatter,
    parse_readme,
    render_readme,
    save_readme,
)


class TestSplitFrontmatter:
    def test_with_frontmatter(self):
        text = "---\nname: Test\n---\n# Hello\n"
        fm, body = split_frontmatter(text)
        assert fm == "name: Test"
        assert body == "# Hello\n"

    def test_no_frontmatter(self):
        text = "# Just markdown\nSome content\n"
        fm, body = split_frontmatter(text)
        assert fm == ""
        assert body == text

    def test_empty_string(self):
        fm, body = split_frontmatter("")
        assert fm == ""
        assert body == ""

    def test_no_closing_delimiter(self):
        text = "---\nname: Test\nno closing\n"
        fm, body = split_frontmatter(text)
        assert fm == ""
        assert body == text

    def test_multiline_frontmatter(self):
        text = "---\nname: Test\ndescription: A test archive\n---\nBody here\n"
        fm, body = split_frontmatter(text)
        assert "name: Test" in fm
        assert "description: A test archive" in fm
        assert body == "Body here\n"

    def test_frontmatter_with_empty_body(self):
        text = "---\nname: Test\n---\n"
        fm, body = split_frontmatter(text)
        assert fm == "name: Test"
        assert body == ""


class TestReadme:
    def test_default_readme(self):
        r = Readme()
        assert r.frontmatter == {}
        assert r.body == ""

    def test_readme_with_data(self):
        r = Readme(
            frontmatter={"name": "My Archive", "description": "Test"},
            body="# My Archive\n\nSome content.\n",
        )
        assert r.frontmatter["name"] == "My Archive"
        assert "Some content" in r.body


class TestParseReadme:
    def test_parse_full(self, tmp_path):
        f = tmp_path / "README.md"
        f.write_text(
            "---\nname: Test Archive\ndescription: A test\n---\n\n# Test Archive\n\nDetails here.\n"
        )
        readme = parse_readme(f)
        assert readme.frontmatter["name"] == "Test Archive"
        assert readme.frontmatter["description"] == "A test"
        assert "# Test Archive" in readme.body

    def test_parse_no_frontmatter(self, tmp_path):
        f = tmp_path / "README.md"
        f.write_text("# Just Markdown\n\nNo frontmatter.\n")
        readme = parse_readme(f)
        assert readme.frontmatter == {}
        assert "# Just Markdown" in readme.body

    def test_parse_preserves_unknown_keys(self, tmp_path):
        f = tmp_path / "README.md"
        f.write_text("---\nname: Test\ncustom_field: value\ntags: [a, b]\n---\n")
        readme = parse_readme(f)
        assert readme.frontmatter["name"] == "Test"
        assert readme.frontmatter["custom_field"] == "value"
        assert readme.frontmatter["tags"] == ["a", "b"]

    def test_parse_with_contents_list(self, tmp_path):
        f = tmp_path / "README.md"
        f.write_text(
            "---\nname: Archive\ncontents:\n- path: conversations.jsonl\n  description: AI chats\n- path: bookmarks.jsonl\n---\nBody\n"
        )
        readme = parse_readme(f)
        assert len(readme.frontmatter["contents"]) == 2
        assert readme.frontmatter["contents"][0]["path"] == "conversations.jsonl"
        assert readme.frontmatter["contents"][0]["description"] == "AI chats"
        assert readme.frontmatter["contents"][1]["path"] == "bookmarks.jsonl"

    def test_parse_nonexistent(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            parse_readme(tmp_path / "nope.md")

    def test_parse_empty_frontmatter(self, tmp_path):
        f = tmp_path / "README.md"
        f.write_text("---\n---\nJust body\n")
        readme = parse_readme(f)
        assert readme.frontmatter == {}
        assert "Just body" in readme.body


class TestSaveReadme:
    def test_save_full(self, tmp_path):
        r = Readme(
            frontmatter={"name": "Test", "description": "A test archive"},
            body="# Test\n\nDetails.\n",
        )
        path = tmp_path / "README.md"
        save_readme(r, path)
        text = path.read_text()
        assert text.startswith("---\n")
        assert "name: Test" in text
        assert "description: A test archive" in text
        assert "---" in text
        assert "# Test" in text
        assert "Details." in text

    def test_save_no_frontmatter(self, tmp_path):
        r = Readme(body="# Just markdown\n")
        path = tmp_path / "README.md"
        save_readme(r, path)
        text = path.read_text()
        assert not text.startswith("---")
        assert "# Just markdown" in text

    def test_save_no_body(self, tmp_path):
        r = Readme(frontmatter={"name": "Test"})
        path = tmp_path / "README.md"
        save_readme(r, path)
        text = path.read_text()
        assert "---" in text
        assert "name: Test" in text

    def test_roundtrip(self, tmp_path):
        original = Readme(
            frontmatter={
                "name": "My Archive",
                "description": "Personal data",
                "datetime": "2024-06-15",
                "generator": "arkiv v0.1.0",
                "contents": [
                    {"path": "conversations.jsonl", "description": "AI chats"},
                    {"path": "bookmarks.jsonl"},
                ],
            },
            body="# My Archive\n\nPersonal data archive.\n",
        )
        path = tmp_path / "README.md"
        save_readme(original, path)
        loaded = parse_readme(path)
        assert loaded.frontmatter["name"] == original.frontmatter["name"]
        assert loaded.frontmatter["description"] == original.frontmatter["description"]
        assert loaded.frontmatter["datetime"] == original.frontmatter["datetime"]
        assert loaded.frontmatter["contents"] == original.frontmatter["contents"]
        assert "# My Archive" in loaded.body
        assert "Personal data archive." in loaded.body

    def test_roundtrip_preserves_unknown_keys(self, tmp_path):
        original = Readme(
            frontmatter={"name": "Test", "custom": "value", "tags": [1, 2, 3]},
            body="Body\n",
        )
        path = tmp_path / "README.md"
        save_readme(original, path)
        loaded = parse_readme(path)
        assert loaded.frontmatter["custom"] == "value"
        assert loaded.frontmatter["tags"] == [1, 2, 3]

    def test_ends_with_newline(self, tmp_path):
        r = Readme(frontmatter={"name": "Test"}, body="Content")
        path = tmp_path / "README.md"
        save_readme(r, path)
        assert path.read_text().endswith("\n")


class TestRenderReadme:
    @pytest.mark.parametrize(
        "readme",
        [
            Readme(
                frontmatter={"name": "T", "contents": [{"path": "a.jsonl"}]}, body="B"
            ),
            Readme(frontmatter={"name": "T"}, body=""),
            Readme(frontmatter={}, body="Only body\n"),
            Readme(),
        ],
    )
    def test_render_readme_matches_save_readme(self, tmp_path, readme):
        path = tmp_path / "README.md"
        save_readme(readme, path)
        assert path.read_bytes() == render_readme(readme).encode("utf-8")

    def test_render_roundtrips_through_split(self):
        r = Readme(frontmatter={"name": "T", "n": 1}, body="Body text\n")
        fm, body = split_frontmatter(render_readme(r))
        assert "name: T" in fm
        assert body == "Body text\n"


def test_render_readme_uses_safe_dump_and_matches_old_bytes():
    """The switch from yaml.dump to yaml.safe_dump changes no byte for plain
    data, and arkiv can no longer write a tag its own safe_load rejects."""
    import yaml
    from pathlib import Path

    from arkiv.database import _dump_frontmatter
    from arkiv.readme import Readme, render_readme

    fm = {
        "name": "Ünï",
        "tags": ["a", "b"],
        "meta": {"n": 1, "ok": True},
        "contents": [{"path": "x.jsonl", "description": "d"}],
    }
    old = yaml.dump(
        fm, default_flow_style=False, allow_unicode=True, sort_keys=False
    )
    assert render_readme(Readme(fm, "body")) == f"---\n{old.rstrip()}\n---\n\nbody\n"
    assert _dump_frontmatter(fm) == old
    with pytest.raises(yaml.YAMLError):
        render_readme(Readme({"p": Path("x")}, ""))
    with pytest.raises(yaml.YAMLError):
        _dump_frontmatter({"p": Path("x")})


class TestArchiveIdentity:
    """Spec section 5: one name and description cascade."""

    def test_identity_cascade(self):
        full = Readme(
            frontmatter={"name": "FM name", "description": "FM desc"},
            body="# Heading\n\nFirst paragraph.\n",
        )
        assert archive_identity(full, "dir") == ("FM name", "FM desc")

        # name falls to the first level-one heading, description to the paragraph
        body_only = Readme(body="Preamble line.\n\n# Heading\n\nLater.\n")
        assert archive_identity(body_only, "dir") == ("Heading", "Preamble line.")

        # empty and non-string frontmatter values do not count
        weak = Readme(frontmatter={"name": "", "description": 3}, body="# H\n\nText\n")
        assert archive_identity(weak, "dir") == ("H", "Text")

        # no heading: the directory name; no paragraph: no description
        assert archive_identity(Readme(body="## Sub only\n"), "dir") == ("dir", None)
        assert archive_identity(None, "dir") == ("dir", None)

    def test_identity_paragraph_rules(self):
        readme = Readme(body="## Sub\n\nline one\n  line two  \n\nsecond paragraph\n")
        assert archive_identity(readme, "d")[1] == "line one line two"
        # a heading ends a running paragraph
        assert archive_identity(Readme(body="para\n# H\nmore\n"), "d") == (
            "H",
            "para",
        )
        # "#hashtag" is a heading line for paragraphs; "## x" is not level one
        assert archive_identity(Readme(body="## x\n#tag\n\nreal\n"), "d") == (
            "d",
            "real",
        )

    def test_identity_skips_schema_block(self):
        body = (
            "<!-- arkiv:schema:begin -->\n"
            "# Schema heading\n\nGenerated text.\n"
            "<!-- arkiv:schema:end -->\n\n"
            "# Real\n\nProse.\n"
        )
        assert archive_identity(Readme(body=body), "d") == ("Real", "Prose.")

    def test_identity_block_only_body(self):
        body = "<!-- arkiv:schema:begin -->\nGenerated.\n<!-- arkiv:schema:end -->\n"
        assert archive_identity(Readme(body=body), "d") == ("d", None)

    def test_identity_unterminated_sentinel_is_prose(self):
        # no end sentinel: inject_schema_block would not see a block either
        body = "<!-- arkiv:schema:begin -->\n# Title\n"
        assert archive_identity(Readme(body=body), "d")[0] == "Title"
