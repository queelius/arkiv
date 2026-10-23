"""Tests for arkiv.schema."""

import json
import warnings
from pathlib import Path

import pytest
import yaml

from arkiv.errors import ArkivWarning
from arkiv.record import parse_jsonl
from arkiv.schema import (
    discover_schema,
    SchemaEntry,
    CollectionSchema,
    FieldEntry,
    SchemaAccumulator,
    load_schema_yaml,
    save_schema_yaml,
    render_schema_yaml,
    merge_schema,
    merge_collection,
    overlay_curated,
)


class TestDiscoverSchema:
    def test_simple_metadata(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"content": "a", "metadata": {"role": "user"}}\n'
            '{"content": "b", "metadata": {"role": "assistant"}}\n'
            '{"content": "c", "metadata": {"role": "user"}}\n'
        )
        schema = discover_schema(f)
        assert "role" in schema
        assert schema["role"].type == "string"
        assert schema["role"].count == 3
        assert set(schema["role"].values) == {"user", "assistant"}

    def test_mixed_types(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"metadata": {"count": 5}}\n' '{"metadata": {"count": 10}}\n'
        )
        schema = discover_schema(f)
        assert schema["count"].type == "number"
        assert schema["count"].count == 2

    def test_high_cardinality_uses_example(self, tmp_path):
        f = tmp_path / "test.jsonl"
        lines = [
            json.dumps({"metadata": {"id": f"id-{i}"}}) for i in range(30)
        ]
        f.write_text("\n".join(lines) + "\n")
        schema = discover_schema(f)
        assert schema["id"].values is None
        assert schema["id"].example is not None

    def test_array_type(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"tags": ["a", "b"]}}\n')
        schema = discover_schema(f)
        assert schema["tags"].type == "array"

    def test_boolean_type(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"active": true}}\n')
        schema = discover_schema(f)
        assert schema["active"].type == "boolean"

    def test_no_metadata(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"content": "hello"}\n')
        schema = discover_schema(f)
        assert schema == {}

    def test_empty_file(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text("")
        schema = discover_schema(f)
        assert schema == {}

    def test_to_dict(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"role": "user"}}\n')
        schema = discover_schema(f)
        d = schema["role"].to_dict()
        assert d["type"] == "string"
        assert d["count"] == 1
        assert d["values"] == ["user"]


class TestDottedSchemaPaths:
    """Nested metadata objects are flattened into dotted keys in schema."""

    def test_single_level_nesting_flattened(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"metadata": {"conv": {"model": "gpt-4", "turn": 1}}}\n'
            '{"metadata": {"conv": {"model": "claude", "turn": 2}}}\n'
        )
        schema = discover_schema(f)
        assert "conv.model" in schema
        assert "conv.turn" in schema
        # The container key itself should not appear
        assert "conv" not in schema
        assert schema["conv.model"].type == "string"
        assert set(schema["conv.model"].values) == {"gpt-4", "claude"}
        assert schema["conv.turn"].type == "number"

    def test_deep_nesting_fully_flattened(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"a": {"b": {"c": "leaf"}}}}\n')
        schema = discover_schema(f)
        assert "a.b.c" in schema
        assert "a" not in schema
        assert "a.b" not in schema
        assert schema["a.b.c"].values == ["leaf"]

    def test_arrays_stay_opaque(self, tmp_path):
        """Arrays are leaves, not flattened into indexed paths."""
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"tags": ["a", "b"], "info": {"n": 1}}}\n')
        schema = discover_schema(f)
        assert "tags" in schema
        assert schema["tags"].type == "array"
        # Array indices do not become keys
        assert "tags.0" not in schema
        assert "tags[0]" not in schema
        # Sibling nested dict still flattens
        assert "info.n" in schema

    def test_mixed_flat_and_nested(self, tmp_path):
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"metadata": {"role": "user", "conv": {"model": "gpt-4"}}}\n'
        )
        schema = discover_schema(f)
        assert "role" in schema
        assert "conv.model" in schema
        assert "conv" not in schema

    def test_empty_nested_dict_produces_no_keys(self, tmp_path):
        """An empty dict value has no leaves, so it should produce no entries."""
        f = tmp_path / "test.jsonl"
        f.write_text(
            '{"metadata": {"empty": {}, "role": "user"}}\n'
        )
        schema = discover_schema(f)
        assert "role" in schema
        assert "empty" not in schema

    def test_dotted_keys_in_source_alias_to_nested(self, tmp_path):
        """Documented caveat: a literal dotted key in source JSON is
        indistinguishable from a nested path in the resulting schema."""
        f = tmp_path / "test.jsonl"
        f.write_text('{"metadata": {"user.name": "alice"}}\n')
        schema = discover_schema(f)
        # Whatever the source key looked like, it shows up as "user.name".
        assert "user.name" in schema
        assert schema["user.name"].values == ["alice"]


class TestSchemaEntryDescription:
    def test_description_default_none(self):
        e = SchemaEntry(type="string", count=1)
        assert e.description is None

    def test_description_in_to_dict(self):
        e = SchemaEntry(type="string", count=1, description="Speaker identity")
        d = e.to_dict()
        assert d["description"] == "Speaker identity"

    def test_description_excluded_when_none(self):
        e = SchemaEntry(type="string", count=1)
        d = e.to_dict()
        assert "description" not in d


class TestCollectionSchema:
    def test_default(self):
        cs = CollectionSchema()
        assert cs.record_count == 0
        assert cs.metadata_keys == {}

    def test_with_data(self):
        cs = CollectionSchema(
            record_count=100,
            metadata_keys={
                "role": SchemaEntry(type="string", count=100, values=["user", "assistant"])
            },
        )
        assert cs.record_count == 100
        assert cs.metadata_keys["role"].count == 100


class TestSchemaYamlIO:
    def test_save_and_load_roundtrip(self, tmp_path):
        schemas = {
            "conversations": CollectionSchema(
                record_count=150,
                metadata_keys={
                    "role": SchemaEntry(
                        type="string",
                        count=150,
                        values=["user", "assistant"],
                        description="Speaker identity",
                    ),
                    "source": SchemaEntry(
                        type="string",
                        count=150,
                        values=["chatgpt", "claude"],
                    ),
                },
            ),
        }
        path = tmp_path / "schema.yaml"
        save_schema_yaml(schemas, path)
        loaded = load_schema_yaml(path)

        assert "conversations" in loaded
        cs = loaded["conversations"]
        assert cs.record_count == 150
        assert cs.metadata_keys["role"].description == "Speaker identity"
        assert cs.metadata_keys["role"].type == "string"
        assert cs.metadata_keys["role"].values == ["user", "assistant"]
        assert cs.metadata_keys["source"].description is None

    def test_save_includes_header_comment(self, tmp_path):
        schemas = {"test": CollectionSchema(record_count=1)}
        path = tmp_path / "schema.yaml"
        save_schema_yaml(schemas, path)
        text = path.read_text()
        assert text.startswith("# Auto-generated by arkiv")

    def test_load_empty_file(self, tmp_path):
        path = tmp_path / "schema.yaml"
        path.write_text("")
        result = load_schema_yaml(path)
        assert result == {}

    def test_load_nonexistent(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_schema_yaml(tmp_path / "nope.yaml")

    def test_description_preserved_in_yaml(self, tmp_path):
        schemas = {
            "data": CollectionSchema(
                record_count=10,
                metadata_keys={
                    "lang": SchemaEntry(
                        type="string",
                        count=10,
                        description="Language code",
                    ),
                },
            ),
        }
        path = tmp_path / "schema.yaml"
        save_schema_yaml(schemas, path)
        text = path.read_text()
        assert "description: Language code" in text

        loaded = load_schema_yaml(path)
        assert loaded["data"].metadata_keys["lang"].description == "Language code"

    def test_multiple_collections(self, tmp_path):
        schemas = {
            "convos": CollectionSchema(record_count=10),
            "bookmarks": CollectionSchema(record_count=5),
        }
        path = tmp_path / "schema.yaml"
        save_schema_yaml(schemas, path)
        loaded = load_schema_yaml(path)
        assert "convos" in loaded
        assert "bookmarks" in loaded


class TestMergeSchema:
    def test_auto_only(self):
        auto = {"role": SchemaEntry(type="string", count=100, values=["user"])}
        result = merge_schema(auto, {})
        assert result["role"].type == "string"
        assert result["role"].count == 100

    def test_curated_description_applied(self):
        auto = {"role": SchemaEntry(type="string", count=100)}
        curated = {
            "role": SchemaEntry(type="string", count=0, description="Speaker identity")
        }
        result = merge_schema(auto, curated)
        assert result["role"].description == "Speaker identity"
        # Live fields from auto
        assert result["role"].count == 100
        assert result["role"].type == "string"

    def test_curated_values_do_not_override_auto(self):
        # Spec section 3 (call 1): values are live data, never curated.
        auto = {
            "role": SchemaEntry(
                type="string", count=100, values=["user", "assistant", "system"]
            )
        }
        curated = {
            "role": SchemaEntry(type="string", count=0, values=["user", "assistant"])
        }
        result = merge_schema(auto, curated)
        assert result["role"].values == ["user", "assistant", "system"]

    def test_auto_values_used_when_curated_has_none(self):
        auto = {"role": SchemaEntry(type="string", count=100, values=["user"])}
        curated = {"role": SchemaEntry(type="string", count=0, description="Speaker")}
        result = merge_schema(auto, curated)
        assert result["role"].values == ["user"]

    def test_curated_only_keys_preserved(self):
        auto = {"role": SchemaEntry(type="string", count=100)}
        curated = {
            "old_key": SchemaEntry(
                type="string", count=50, description="Deprecated key"
            )
        }
        result = merge_schema(auto, curated)
        assert "old_key" in result
        assert result["old_key"].count == 0
        assert result["old_key"].description == "Deprecated key"

    def test_merge_empty(self):
        result = merge_schema({}, {})
        assert result == {}

    def test_merge_ignores_curated_values_on_high_cardinality_key(self):
        auto = {"id": SchemaEntry(type="string", count=30, values=None, example="id-0")}
        curated = {"id": SchemaEntry(type="string", count=30, values=["id-0"])}
        r = merge_schema(auto, curated)["id"]
        assert r.values is None and r.example == "id-0"

    def test_merge_keeps_discovered_description_when_curated_has_none(self):
        auto = {
            "k": SchemaEntry(type="string", count=1, values=["a"], description="kept")
        }
        curated = {"k": SchemaEntry(type="string", count=0)}
        assert merge_schema(auto, curated)["k"].description == "kept"

    def test_merge_carries_auto_example(self):
        auto = {"id": SchemaEntry(type="string", count=30, example="id-0")}
        curated = {"id": SchemaEntry(type="string", count=0, description="d")}
        r = merge_schema(auto, curated)["id"]
        assert r.example == "id-0" and r.description == "d"

    def test_curated_only_key_with_description_is_kept_without_values(self):
        # Spec section 3 (call 1): a curated-only key has no data, so its
        # curated `values` are not carried; the description keeps it alive.
        curated = {
            "gone": SchemaEntry(
                type="string", count=5, values=["x"], description="Old."
            )
        }
        r = merge_schema({}, curated)["gone"]
        assert r.values is None and r.count == 0 and r.description == "Old."


class TestTypeFromFirstOccurrence:
    """SPEC 2.3: type is the first occurrence, and it must agree with the
    example field (also first). Previously the code recorded the LAST type,
    so a string-then-number key reported type=number while example='...'."""

    def test_type_is_first_not_last(self, tmp_path):
        f = tmp_path / "t.jsonl"
        f.write_text(
            '{"metadata": {"x": "str-first"}}\n'
            '{"metadata": {"x": 999}}\n'
        )
        schema = discover_schema(f)
        assert schema["x"].type == "string"

    def test_type_and_example_agree(self, tmp_path):
        f = tmp_path / "t.jsonl"
        f.write_text(
            '{"metadata": {"x": "hello"}}\n'
            '{"metadata": {"x": 5}}\n'
            '{"metadata": {"x": [1, 2]}}\n'
        )
        schema = discover_schema(f)
        # Both describe the first record.
        assert schema["x"].type == "string"
        assert schema["x"].example == "hello"

    def test_first_value_null_falls_through_to_real_type(self, tmp_path):
        # A leading null must not lock the type to 'null' when a real value
        # follows; report the first NON-null type.
        f = tmp_path / "t.jsonl"
        f.write_text(
            '{"metadata": {"x": null}}\n'
            '{"metadata": {"x": "real"}}\n'
        )
        schema = discover_schema(f)
        assert schema["x"].type == "string"
        assert schema["x"].example == "real"

    def test_all_null_is_null(self, tmp_path):
        f = tmp_path / "t.jsonl"
        f.write_text('{"metadata": {"x": null}}\n')
        schema = discover_schema(f)
        assert schema["x"].type == "null"


def _yaml_file(tmp_path, text):
    path = tmp_path / "schema.yaml"
    path.write_text(text, encoding="utf-8")
    return path


class TestCanonicalSchemaYaml:
    def test_render_canonical_shape(self):
        schemas = {
            "email": CollectionSchema(
                description="An RFC 2822 email message.",
                uri="mail-memex://email/<message_id>",
                record_count=2,
                fields={"content": FieldEntry(count=2, description="Plain body.")},
                metadata_keys={
                    "folder": SchemaEntry(
                        type="string",
                        count=2,
                        values=["inbox", "sent"],
                        value_descriptions={"sent": "Sent by me.", "x": None},
                    ),
                    "message_id": SchemaEntry(type="string", count=2, example="<a@b>"),
                },
            )
        }
        loaded = yaml.safe_load(render_schema_yaml(schemas))
        assert list(loaded) == ["email"]
        assert loaded == {
            "email": {
                "description": "An RFC 2822 email message.",
                "uri": "mail-memex://email/<message_id>",
                "record_count": 2,
                "fields": {"content": {"description": "Plain body.", "count": 2}},
                "metadata_keys": {
                    "folder": {
                        "type": "string",
                        "count": 2,
                        "values": ["inbox", "sent"],
                        "value_descriptions": {"sent": "Sent by me."},
                    },
                    "message_id": {
                        "type": "string",
                        "count": 2,
                        "example": "<a@b>",
                    },
                },
            }
        }
        assert list(loaded["email"]) == [
            "description",
            "uri",
            "record_count",
            "fields",
            "metadata_keys",
        ]

    def test_render_omits_empty_curated_fields(self):
        schemas = {
            "c": CollectionSchema(
                record_count=1,
                description="",
                fields={"uri": FieldEntry(count=0)},
                metadata_keys={
                    "k": SchemaEntry(
                        type="string", count=1, value_descriptions={"a": None}
                    )
                },
            )
        }
        loaded = yaml.safe_load(render_schema_yaml(schemas))
        assert loaded == {
            "c": {
                "record_count": 1,
                "metadata_keys": {"k": {"type": "string", "count": 1}},
            }
        }

    def test_save_writes_rendered_text(self, tmp_path):
        schemas = {"c": CollectionSchema(record_count=3, description="D")}
        path = tmp_path / "schema.yaml"
        save_schema_yaml(schemas, path)
        assert path.read_text(encoding="utf-8") == render_schema_yaml(schemas)

    def test_canonical_roundtrip(self, tmp_path):
        schemas = {
            "email": CollectionSchema(
                description="D",
                uri="u://x",
                record_count=2,
                fields={"content": FieldEntry(count=2, description="Body.")},
                metadata_keys={
                    "folder": SchemaEntry(
                        type="string",
                        count=2,
                        values=["a"],
                        description="Where.",
                        value_descriptions={"a": "Alpha."},
                    )
                },
            )
        }
        path = _yaml_file(tmp_path, render_schema_yaml(schemas))
        got = load_schema_yaml(path)["email"]
        assert got.description == "D" and got.uri == "u://x"
        assert got.fields == {"content": FieldEntry(count=2, description="Body.")}
        key = got.metadata_keys["folder"]
        assert key.description == "Where."
        assert key.value_descriptions == {"a": "Alpha."}

    def test_values_are_live_not_curated(self):
        auto = {"k": SchemaEntry(type="string", count=2, values=["a", "b"])}
        curated = {"k": SchemaEntry(type="string", count=0, values=["x"])}
        assert merge_schema(auto, curated)["k"].values == ["a", "b"]

    def test_merge_carries_value_descriptions(self):
        auto = {"k": SchemaEntry(type="string", count=2, values=["a"])}
        curated = {
            "k": SchemaEntry(
                type="string", count=0, value_descriptions={"a": "A.", "gone": "G."}
            )
        }
        assert merge_schema(auto, curated)["k"].value_descriptions == {
            "a": "A.",
            "gone": "G.",
        }

    def test_v02_values_migrate_to_value_descriptions(self, tmp_path):
        path = _yaml_file(
            tmp_path,
            "c:\n  record_count: 2\n  metadata_keys:\n"
            "    folder:\n      values: [inbox, sent]\n      description: D\n",
        )
        key = load_schema_yaml(path)["c"].metadata_keys["folder"]
        assert key.value_descriptions == {"inbox": None, "sent": None}
        assert key.description == "D"

    def test_migration_keeps_existing_value_descriptions(self, tmp_path):
        path = _yaml_file(
            tmp_path,
            "c:\n  metadata_keys:\n    k:\n      values: [1, a]\n"
            "      value_descriptions: {a: Alpha.}\n",
        )
        key = load_schema_yaml(path)["c"].metadata_keys["k"]
        assert key.value_descriptions == {"a": "Alpha.", "1": None}

    def test_curated_only_key_needs_curation(self):
        curated = {
            "bare": SchemaEntry(type="string", count=3, values=["x"]),
            "migrated": SchemaEntry(
                type="string", count=3, value_descriptions={"x": None}
            ),
            "described": SchemaEntry(type="string", count=3, description="D"),
            "valued": SchemaEntry(
                type="string", count=3, value_descriptions={"x": "X."}
            ),
        }
        merged = merge_schema({}, curated)
        assert set(merged) == {"described", "valued"}
        assert merged["described"].count == 0
        assert merged["valued"].count == 0

    def test_unrecognized_entry_warns(self, tmp_path):
        path = _yaml_file(
            tmp_path,
            "scheme: mail-memex\ncounts: {email: 2}\n"
            "kinds:\n  email: {uri: 'mail-memex://x'}\n",
        )
        with pytest.warns(ArkivWarning) as caught:
            assert load_schema_yaml(path) == {}
        messages = [str(w.message) for w in caught]
        assert len(messages) == 3
        for name in ("scheme", "counts", "kinds"):
            assert any(repr(name) in m for m in messages)

    def test_non_mapping_entry_warns(self, tmp_path):
        path = _yaml_file(tmp_path, "good: {record_count: 1}\nbad: [1, 2]\n")
        with pytest.warns(ArkivWarning, match="bad"):
            loaded = load_schema_yaml(path)
        assert list(loaded) == ["good"]

    def test_recognized_entries_do_not_warn(self, tmp_path):
        path = _yaml_file(tmp_path, "c: {description: D}\nd: {metadata_keys: {}}\n")
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert set(load_schema_yaml(path)) == {"c", "d"}

    @pytest.mark.parametrize(
        "body",
        [
            "uri: 3",
            "fields: [1]",
            "fields: {content: {description: 5}}",
            "fields: {content: 7, bogus: {description: x}}",
            "metadata_keys: {k: {value_descriptions: [a]}}",
            "metadata_keys: {k: {value_descriptions: {a: 5}}}",
        ],
    )
    def test_wrongly_typed_new_fields_dropped(self, tmp_path, body):
        path = _yaml_file(tmp_path, "c:\n  record_count: 1\n  " + body + "\n")
        c = load_schema_yaml(path)["c"]
        assert c.uri is None
        assert all(f.description is None for f in c.fields.values())
        assert set(c.fields) <= {"content"}
        assert all(not k.value_descriptions for k in c.metadata_keys.values())

    def test_value_description_keys_are_strings(self, tmp_path):
        path = _yaml_file(
            tmp_path,
            "c:\n  metadata_keys:\n    k:\n      value_descriptions: {1: One., 2.5: Half.}\n",
        )
        key = load_schema_yaml(path)["c"].metadata_keys["k"]
        assert key.value_descriptions == {"1": "One.", "2.5": "Half."}


class TestSchemaAccumulator:
    def test_matches_discover_on_example_archive(self):
        jsonl = Path(__file__).parent.parent / "examples" / "repos" / "repos.jsonl"
        records = list(parse_jsonl(jsonl))
        acc = SchemaAccumulator()
        for r in records:
            acc.add(r)
        result = acc.result()
        assert result.metadata_keys == discover_schema(jsonl)
        assert result.record_count == len(records)
        for name in ("mimetype", "uri", "content", "timestamp"):
            expected = sum(1 for r in records if getattr(r, name) is not None)
            got = result.fields[name].count if name in result.fields else 0
            assert got == expected
        # live only: nothing curated
        assert result.description is None and result.uri is None

    def test_fields_count_only_present_string_fields(self):
        from arkiv.record import Record

        acc = SchemaAccumulator()
        acc.add(Record(content="a", timestamp="2024-01-01T00:00:00Z"))
        acc.add(Record(content="b", metadata={"k": 1}))
        acc.add(Record())
        r = acc.result()
        assert r.record_count == 3
        assert {n: f.count for n, f in r.fields.items()} == {
            "content": 2,
            "timestamp": 1,
        }
        assert list(r.metadata_keys) == ["k"]

    def test_result_is_repeatable(self):
        from arkiv.record import Record

        acc = SchemaAccumulator()
        acc.add(Record(metadata={"k": "a"}))
        first = acc.result()
        acc.add(Record(metadata={"k": "b"}))
        assert first.metadata_keys["k"].count == 1
        assert acc.result().metadata_keys["k"].count == 2


class TestMergeCollection:
    def test_live_counts_curated_docs(self):
        live = CollectionSchema(
            record_count=5,
            fields={"content": FieldEntry(count=5)},
            metadata_keys={"k": SchemaEntry(type="string", count=5, values=["a"])},
        )
        curated = CollectionSchema(
            record_count=99,
            description="D",
            uri="u://x",
            fields={
                "content": FieldEntry(count=99, description="Body."),
                "mimetype": FieldEntry(count=0, description="Type."),
                "uri": FieldEntry(count=0),
            },
            metadata_keys={
                "k": SchemaEntry(
                    type="string",
                    count=99,
                    values=["z"],
                    description="K.",
                    value_descriptions={"a": "A."},
                )
            },
        )
        m = merge_collection(live, curated)
        assert m.record_count == 5
        assert m.description == "D" and m.uri == "u://x"
        assert m.fields == {
            "mimetype": FieldEntry(count=0, description="Type."),
            "content": FieldEntry(count=5, description="Body."),
        }
        assert m.metadata_keys["k"].values == ["a"]
        assert m.metadata_keys["k"].count == 5
        assert m.metadata_keys["k"].value_descriptions == {"a": "A."}

    def test_no_curated_returns_live_content(self):
        live = CollectionSchema(record_count=2, fields={"uri": FieldEntry(count=2)})
        m = merge_collection(live, None)
        assert m.record_count == 2 and m.fields == live.fields
        assert m.description is None and m.uri is None


class TestOverlayCurated:
    def test_overlay_container_wins_field_by_field(self):
        base = CollectionSchema(
            record_count=4,
            description="root desc",
            uri="root://u",
            fields={
                "content": FieldEntry(count=4, description="root body"),
                "uri": FieldEntry(count=4, description="root uri"),
            },
            metadata_keys={
                "a": SchemaEntry(
                    type="string",
                    count=4,
                    description="root a",
                    value_descriptions={"x": "root x", "y": "root y"},
                ),
                "b": SchemaEntry(type="string", count=4, description="root b"),
            },
        )
        over = CollectionSchema(
            record_count=1,
            description="container desc",
            fields={
                "content": FieldEntry(count=1, description="container body"),
                "mimetype": FieldEntry(count=1, description="container mime"),
            },
            metadata_keys={
                "a": SchemaEntry(
                    type="number",
                    count=1,
                    value_descriptions={"x": "container x", "z": None},
                ),
                "c": SchemaEntry(type="string", count=1, description="container c"),
            },
        )
        out = overlay_curated(base, over)
        assert out.description == "container desc"
        assert out.uri == "root://u"  # over has none: base kept
        assert out.record_count == 4  # live fields stay with base
        assert out.fields["content"].description == "container body"
        assert out.fields["content"].count == 4
        assert out.fields["uri"].description == "root uri"
        assert out.fields["mimetype"].description == "container mime"
        a = out.metadata_keys["a"]
        assert a.description == "root a"  # over has none: base kept
        assert a.type == "string" and a.count == 4  # live from base
        assert a.value_descriptions == {
            "x": "container x",
            "y": "root y",
            "z": None,
        }
        assert out.metadata_keys["b"].description == "root b"
        assert out.metadata_keys["c"].description == "container c"

    def test_overlay_none_text_does_not_erase_text(self):
        base = CollectionSchema(
            metadata_keys={
                "a": SchemaEntry(
                    type="string", count=1, value_descriptions={"x": "text"}
                )
            }
        )
        over = CollectionSchema(
            metadata_keys={
                "a": SchemaEntry(type="string", count=0, value_descriptions={"x": None})
            }
        )
        out = overlay_curated(base, over)
        assert out.metadata_keys["a"].value_descriptions == {"x": "text"}

    def test_overlay_does_not_mutate_inputs(self):
        base = CollectionSchema(
            description="b", metadata_keys={"a": SchemaEntry("string", 1)}
        )
        over = CollectionSchema(
            description="o",
            metadata_keys={"a": SchemaEntry("string", 0, description="d")},
        )
        overlay_curated(base, over)
        assert base.description == "b"
        assert base.metadata_keys["a"].description is None


def test_render_schema_yaml_fields_in_record_field_order():
    from arkiv.schema import FieldEntry, render_schema_yaml

    schema = CollectionSchema(
        record_count=1,
        fields={"timestamp": FieldEntry(count=1), "mimetype": FieldEntry(count=1)},
    )
    data = yaml.safe_load(render_schema_yaml({"c": schema}))
    assert list(data["c"]["fields"]) == ["mimetype", "timestamp"]


class TestValueIdentity:
    """Ruling 21: a value's identity and order are its JSON text."""

    def _values(self, *values):
        acc = SchemaAccumulator()
        for v in values:
            acc._add_metadata({"k": v})
        return acc.result().metadata_keys["k"].values

    def test_one_true_and_one_point_oh_stay_distinct(self):
        values = self._values(1, 1.0, True, 1)
        assert len(values) == 3
        assert [json.dumps(v) for v in values] == ["true", "1", "1.0"]

    def test_order_is_boolean_number_string_then_json_text(self):
        values = self._values("beta", 10, False, "alpha", 2.5, True, 2)
        assert values == [False, True, 10, 2, 2.5, "alpha", "beta"]

    def test_all_string_order_unchanged(self):
        # Code point order on the string itself, exactly as before.
        assert self._values("b", "B", "a", "é", "a b") == [
            "B",
            "a",
            "a b",
            "b",
            "é",
        ]

    def test_string_and_non_string_of_same_text_stay_distinct(self):
        # Fix round 2: dedup is by type-aware JSON text, so "1" is not 1 and
        # "true" is not true; the result does not depend on record order.
        mixed = ["1", 1, "true", True, 1.0]
        expected = [True, 1, 1.0, "1", "true"]
        assert self._values(*mixed) == expected
        assert self._values(*reversed(mixed)) == expected
        values = self._values(*reversed(mixed))
        assert [type(v) for v in values] == [bool, int, float, str, str]

    def test_cardinality_counts_distinct_json_values(self):
        # 0..9 and 0.0..9.0 are 20 distinct values; one more is too many.
        twenty = list(range(10)) + [float(i) for i in range(10)]
        assert len(self._values(*twenty)) == 20
        acc = SchemaAccumulator()
        for v in twenty + [True]:
            acc._add_metadata({"k": v})
        entry = acc.result().metadata_keys["k"]
        assert entry.values is None
        assert entry.example == 0

    def test_value_description_keys_are_json_text(self, tmp_path):
        path = tmp_path / "schema.yaml"
        path.write_text(
            "c:\n  metadata_keys:\n    k:\n"
            "      value_descriptions: {true: Yes., false: No., null: None., x: X.}\n"
        )
        key = load_schema_yaml(path)["c"].metadata_keys["k"]
        assert key.value_descriptions == {
            "true": "Yes.",
            "false": "No.",
            "null": "None.",
            "x": "X.",
        }
        # The rendered file reads back to the same keys.
        out = tmp_path / "out.yaml"
        save_schema_yaml({"c": CollectionSchema(metadata_keys={"k": key})}, out)
        again = load_schema_yaml(out)["c"].metadata_keys["k"]
        assert again.value_descriptions == key.value_descriptions

    def test_v02_values_migrate_with_json_text_keys(self, tmp_path):
        path = tmp_path / "schema.yaml"
        path.write_text(
            "c:\n  metadata_keys:\n    k:\n      values: [true, 1, 2.5, x]\n"
        )
        key = load_schema_yaml(path)["c"].metadata_keys["k"]
        assert key.value_descriptions == {
            "true": None,
            "1": None,
            "2.5": None,
            "x": None,
        }


_MIXED_SCRIPT = """
import sys
from arkiv import write_archive
records = [{"metadata": {"k": v}} for v in
           ["alpha", 1, "beta", 2.5, True, "gamma", 0, False, "delta", 1.0]]
write_archive(sys.argv[1], {"c": records}, name="n", description="d",
              generator="g", datetime="2026-10-23T00:00:00Z")
"""


def test_mixed_values_byte_identical_across_hash_seeds(tmp_path):
    """Ruling 21: schema.yaml bytes do not depend on PYTHONHASHSEED."""
    import os
    import subprocess
    import sys

    outputs = set()
    for seed in ("0", "1", "2", "3", "4", "5"):
        out = tmp_path / f"seed{seed}"
        env = dict(os.environ, PYTHONHASHSEED=seed)
        subprocess.run(
            [sys.executable, "-c", _MIXED_SCRIPT, str(out)], env=env, check=True
        )
        outputs.add((out / "schema.yaml").read_bytes())
    assert len(outputs) == 1
    values = yaml.safe_load(outputs.pop())["c"]["metadata_keys"]["k"]["values"]
    assert values == [False, True, 0, 1, 1.0, 2.5, "alpha", "beta", "delta", "gamma"]
