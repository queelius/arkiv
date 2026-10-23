"""Schema discovery for JSONL metadata, and the canonical schema.yaml model.

Every schema value is either *live* (recomputed from the data on each import
and export: counts, ``type``, ``values``, ``example``) or *curated* (written
by a person and kept: ``description``, ``uri``, ``value_descriptions``).
"""

import json
import warnings
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Tuple,
    Union,
)

import yaml

from .errors import ArkivWarning
from .record import _STRING_FIELDS, Record, parse_jsonl

MAX_ENUM_VALUES = 20


@dataclass
class SchemaEntry:
    """Discovered schema for a single metadata key."""

    type: str
    count: int
    values: Optional[List[Any]] = None
    example: Optional[Any] = None
    description: Optional[str] = None
    # Curated notes on individual values, keyed by ``value_key(value)``. A ``None``
    # text is a value that is named but not yet described (what a 0.2
    # ``values`` list migrates to); it is kept in memory, not rendered.
    value_descriptions: Optional[Dict[str, Optional[str]]] = None

    def __post_init__(self) -> None:
        self.value_descriptions = _normalize_value_descriptions(self.value_descriptions)

    def to_dict(self) -> Dict[str, Any]:
        d = {"type": self.type, "count": self.count}
        if self.values is not None:
            d["values"] = self.values
        if self.example is not None:
            d["example"] = self.example
        if self.description is not None:
            d["description"] = self.description
        if self.value_descriptions is not None:
            d["value_descriptions"] = self.value_descriptions
        return d


@dataclass
class FieldEntry:
    """A known record field (mimetype, uri, content, timestamp) in a
    collection: how many records carry it, and what it means there."""

    count: int = 0
    description: Optional[str] = None


@dataclass
class CollectionSchema:
    """Schema for an entire collection: record count, the known fields in
    use, metadata keys, and the collection's own description and URI
    template."""

    record_count: int = 0
    metadata_keys: Dict[str, SchemaEntry] = field(default_factory=dict)
    description: Optional[str] = None
    uri: Optional[str] = None
    fields: Dict[str, FieldEntry] = field(default_factory=dict)


def value_key(value: Any) -> str:
    """The one name of a scalar value (ruling 21): a string is itself, and
    anything else is its JSON text (``true``, ``1``, ``2.5``, ``null``).
    It names a value in ``value_descriptions`` and orders values within a
    type; discovery tells values apart by their JSON text instead
    (``json.dumps``), so ``"1"`` and ``1`` stay two values."""
    return value if isinstance(value, str) else json.dumps(value)


# Discovered values sort by JSON type rank, then by name (ruling 21).
_VALUE_RANK = {"boolean": 0, "number": 1, "string": 2}


def _value_order(value: Any) -> Tuple[int, str]:
    return (_VALUE_RANK[_json_type(value)], value_key(value))


def _normalize_value_descriptions(
    value: Optional[Mapping[Any, Optional[str]]],
) -> Optional[Dict[str, Optional[str]]]:
    """Name each key with :func:`value_key`; an empty mapping is the same as
    none."""
    if not value:
        return None
    return {value_key(k): v for k, v in value.items()}


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"


def _flatten_metadata(
    md: Dict[str, Any], prefix: str = ""
) -> Dict[str, Any]:
    """Flatten a metadata dict into dotted leaf keys.

    Nested dicts expand into dotted paths: ``{"a": {"b": 1}}`` becomes
    ``{"a.b": 1}``. Arrays are leaves, not traversed. Empty nested dicts
    vanish (they have no leaves). Scalars and arrays pass through.

    Caveat: source keys that contain literal dots (e.g. ``"user.name"``)
    become indistinguishable from nested paths in the flattened output.
    The schema is a description of what appears in the data, not a query
    grammar; consumers that need to disambiguate should inspect the
    underlying JSONL records directly.
    """
    out: Dict[str, Any] = {}
    for key, value in md.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            # Empty dicts have no leaves and contribute nothing to schema.
            if value:
                out.update(_flatten_metadata(value, prefix=f"{path}."))
        else:
            out[path] = value
    return out


class SchemaAccumulator:
    """Discover a collection's live schema from records, one at a time.

    The one schema discovery: ``add`` each record, then read ``result()``.
    The result holds live fields only (``record_count``, the count of each
    known string field that is present, and the metadata keys); curated
    fields stay ``None``/empty for ``merge_collection`` to fill in.

    Nested metadata objects are flattened into dotted leaf keys (see
    ``_flatten_metadata``). Arrays stay opaque.
    """

    def __init__(self) -> None:
        self._record_count = 0
        self._field_counts = {name: 0 for name in _STRING_FIELDS}
        self._key_counts: Dict[str, int] = {}
        self._key_types: Dict[str, str] = {}
        # Distinct scalar values by their JSON text (type-aware, so "1" and 1
        # are two values), or None once untracked.
        self._key_values: Dict[str, Optional[Dict[str, Any]]] = {}
        self._key_example: Dict[str, Any] = {}

    def add(self, record: Record) -> None:
        self._record_count += 1
        for name in _STRING_FIELDS:
            if getattr(record, name) is not None:
                self._field_counts[name] += 1
        self._add_metadata(record.metadata)

    def _add_metadata(self, metadata: Optional[Dict[str, Any]]) -> None:
        if not metadata:
            return
        for key, value in _flatten_metadata(metadata).items():
            self._key_counts[key] = self._key_counts.get(key, 0) + 1
            # type: first non-null occurrence (only "null" if every observed
            # value is null), keeping it consistent with the example field
            # below and with SPEC 2.3. Previously the LAST type won, so a
            # string-then-number key reported number while example stayed the
            # first string -- the two described different records.
            if key not in self._key_types or self._key_types[key] == "null":
                self._key_types[key] = _json_type(value)

            if value is not None and key not in self._key_example:
                self._key_example[key] = value

            # Track enumerable values; set to None for non-scalar types
            if key not in self._key_values:
                self._key_values[key] = {}
            values = self._key_values[key]
            if values is None:
                continue
            if isinstance(value, (str, int, float, bool)):
                values.setdefault(json.dumps(value), value)
                if len(values) > MAX_ENUM_VALUES:
                    self._key_values[key] = None
            else:
                self._key_values[key] = None

    def result(self) -> CollectionSchema:
        keys = {}
        for key, count in self._key_counts.items():
            tracked = self._key_values.get(key)
            if tracked is not None:
                # Same bytes in every process: no set or hash order (ruling 21).
                values = sorted(tracked.values(), key=_value_order)
                keys[key] = SchemaEntry(
                    type=self._key_types[key], count=count, values=values
                )
            else:
                keys[key] = SchemaEntry(
                    type=self._key_types[key],
                    count=count,
                    example=self._key_example.get(key),
                )
        return CollectionSchema(
            record_count=self._record_count,
            fields={
                name: FieldEntry(count=count)
                for name, count in self._field_counts.items()
                if count > 0
            },
            metadata_keys=keys,
        )


def discover_schema_from_metadata(
    metadata_iter: Iterable[Optional[Dict[str, Any]]],
) -> Dict[str, SchemaEntry]:
    """Discover metadata key schemas from an iterable of metadata dicts.

    A wrapper over ``SchemaAccumulator`` for callers that hold metadata
    only: ``Database.refresh_schema(collection)`` reads it from SQLite.
    """
    acc = SchemaAccumulator()
    for metadata in metadata_iter:
        acc._add_metadata(metadata)
    return acc.result().metadata_keys


def discover_schema(path: Union[str, Path]) -> Dict[str, SchemaEntry]:
    """Scan a JSONL file and discover metadata key schemas."""
    acc = SchemaAccumulator()
    for record in parse_jsonl(path):
        acc.add(record)
    return acc.result().metadata_keys


def _is_optional_str(value: Any) -> bool:
    return value is None or isinstance(value, str)


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_json(value: Any) -> bool:
    """True if ``value`` can be stored as JSON (YAML dates, anchors that
    make a list contain itself, and the like cannot)."""
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return False
    return True


def _is_optional_values(value: Any) -> bool:
    return value is None or (isinstance(value, list) and _is_json(value))


def _is_scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _is_optional_value_descriptions(value: Any) -> bool:
    return value is None or (
        isinstance(value, dict)
        and all(_is_scalar(k) and _is_optional_str(v) for k, v in value.items())
    )


Validators = Dict[str, Tuple[Callable[[Any], bool], Any]]

# Each curated field: (validator, value used when it is absent or fails the
# validator). schema.yaml is untrusted, curatable input, so a wrongly typed
# field is dropped rather than failing the import or reaching the database.
_CURATED_FIELDS: Validators = {
    "type": (_is_optional_str, "string"),
    "count": (_is_count, 0),
    "values": (_is_optional_values, None),
    "example": (_is_json, None),
    "description": (_is_optional_str, None),
    "value_descriptions": (_is_optional_value_descriptions, None),
}
_COLLECTION_FIELDS: Validators = {
    "description": (_is_optional_str, None),
    "uri": (_is_optional_str, None),
    "record_count": (_is_count, 0),
}
_FIELD_FIELDS: Validators = {
    "count": (_is_count, 0),
    "description": (_is_optional_str, None),
}
# The keys that make a top-level schema.yaml entry a collection.
_COLLECTION_KEYS = frozenset(_COLLECTION_FIELDS) | {"fields", "metadata_keys"}


def _validated(data: Mapping[str, Any], table: Validators) -> Dict[str, Any]:
    out = {}
    for name, (valid, default) in table.items():
        value = data.get(name, default)
        out[name] = value if valid(value) else default
    return out


def _curated_entry(key_data: Dict[str, Any]) -> SchemaEntry:
    fields = _validated(key_data, _CURATED_FIELDS)
    # A 0.2 schema.yaml curated `values`; they are live now, so the list
    # moves to value_descriptions keys (named, not yet described).
    descriptions = _normalize_value_descriptions(fields["value_descriptions"]) or {}
    for value in fields["values"] or []:
        if _is_scalar(value):
            descriptions.setdefault(value_key(value), None)
    fields["value_descriptions"] = descriptions
    return SchemaEntry(**fields)


def _curated_fields(raw: Any) -> Dict[str, FieldEntry]:
    if not isinstance(raw, dict):
        return {}
    return {
        name: FieldEntry(**_validated(raw[name], _FIELD_FIELDS))
        for name in _STRING_FIELDS
        if isinstance(raw.get(name), dict)
    }


def load_schema_yaml(path: Union[str, Path]) -> Dict[str, CollectionSchema]:
    """Load schema.yaml into collection schemas (the curated view).

    Returns a dict mapping collection name to CollectionSchema. Invalid YAML
    raises ``ValueError``. Permissive otherwise: a wrongly typed field is
    dropped as if absent, and a metadata key that is not a mapping is
    skipped. A top-level entry that is not a collection (not a mapping, or a
    mapping holding none of ``description``, ``uri``, ``record_count``,
    ``fields``, ``metadata_keys``) is skipped with an ``ArkivWarning``. A
    0.2 curated ``values`` list is read as ``value_descriptions`` keys.
    """
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ValueError(f"invalid YAML in {path}: {e}") from None
    if not isinstance(data, dict):
        return {}

    result = {}
    for coll_name, coll_data in data.items():
        if not isinstance(coll_data, dict) or not _COLLECTION_KEYS & set(coll_data):
            warnings.warn(
                f"schema.yaml: skipping {coll_name!r}: not a collection entry",
                ArkivWarning,
                stacklevel=2,
            )
            continue
        key_items = coll_data.get("metadata_keys")
        if not isinstance(key_items, dict):
            key_items = {}
        result[coll_name] = CollectionSchema(
            **_validated(coll_data, _COLLECTION_FIELDS),
            fields=_curated_fields(coll_data.get("fields")),
            metadata_keys={
                key_name: _curated_entry(key_data)
                for key_name, key_data in key_items.items()
                if isinstance(key_data, dict)
            },
        )

    return result


def _render_field(entry: FieldEntry) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if _has_text(entry.description):
        out["description"] = entry.description
    out["count"] = entry.count
    return out


def _render_key(entry: SchemaEntry) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if _has_text(entry.description):
        out["description"] = entry.description
    out["type"] = entry.type
    out["count"] = entry.count
    if entry.values is not None:
        out["values"] = entry.values
    texts = {k: v for k, v in (entry.value_descriptions or {}).items() if _has_text(v)}
    if texts:
        out["value_descriptions"] = texts
    if entry.example is not None:
        out["example"] = entry.example
    return out


def _render_collection(schema: CollectionSchema) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if _has_text(schema.description):
        out["description"] = schema.description
    if _has_text(schema.uri):
        out["uri"] = schema.uri
    out["record_count"] = schema.record_count
    # Record field order, whatever order the fields were collected in, so
    # the same schema always renders the same bytes.
    fields = {}
    for name in _STRING_FIELDS:
        entry = schema.fields.get(name)
        if entry is not None and (entry.count > 0 or _has_text(entry.description)):
            fields[name] = _render_field(entry)
    if fields:
        out["fields"] = fields
    out["metadata_keys"] = {
        name: _render_key(entry) for name, entry in schema.metadata_keys.items()
    }
    return out


def render_schema_yaml(schemas: Mapping[str, CollectionSchema]) -> str:
    """Render schema.yaml text in the canonical shape: top-level keys are
    collection names only; empty curated fields are omitted."""
    data = {name: _render_collection(schema) for name, schema in schemas.items()}
    header = "# Auto-generated by arkiv. Edit freely.\n"
    body = yaml.dump(
        data,
        default_flow_style=False,
        allow_unicode=True,
        sort_keys=False,
    )
    return header + body


def save_schema_yaml(
    schemas: Mapping[str, CollectionSchema], path: Union[str, Path]
) -> None:
    """Write schema.yaml from collection schemas."""
    Path(path).write_text(render_schema_yaml(schemas), encoding="utf-8")


def _is_curated_entry(entry: SchemaEntry) -> bool:
    """True if a person documented this key: a description, or at least one
    value with text."""
    return _has_text(entry.description) or any(
        _has_text(text) for text in (entry.value_descriptions or {}).values()
    )


def merge_schema(
    auto: Dict[str, SchemaEntry],
    curated: Dict[str, SchemaEntry],
) -> Dict[str, SchemaEntry]:
    """Merge auto-discovered schema with curated schema.

    Live fields (type, count, values, example) always come from auto:
    ``values`` describe the data, and a curated list would only go stale.
    Curated fields (``description``, ``value_descriptions``) come from
    curated; the description falls back to the discovered one. A key in
    curated but not in auto survives (count 0) only if it is documented, with
    a description or a ``value_descriptions`` entry with text; otherwise it
    is a leftover of a discovered-then-exported key and is dropped.
    """
    result = {}

    # Start with all auto-discovered keys
    for key, auto_entry in auto.items():
        curated_entry = curated.get(key)
        if curated_entry:
            result[key] = SchemaEntry(
                type=auto_entry.type,
                count=auto_entry.count,
                values=auto_entry.values,
                example=auto_entry.example,
                description=(
                    curated_entry.description
                    if _has_text(curated_entry.description)
                    else auto_entry.description
                ),
                value_descriptions=curated_entry.value_descriptions
                or auto_entry.value_descriptions,
            )
        else:
            result[key] = auto_entry

    # Preserve documented curated-only keys (not found in data)
    for key, curated_entry in curated.items():
        if key not in result and _is_curated_entry(curated_entry):
            result[key] = SchemaEntry(
                type=curated_entry.type or "string",
                count=0,
                description=curated_entry.description,
                value_descriptions=curated_entry.value_descriptions,
            )

    return result


def merge_collection(
    live: CollectionSchema, curated: Optional[CollectionSchema]
) -> CollectionSchema:
    """Combine a collection's live schema with its curated one: live counts,
    curated ``description``, ``uri`` and field descriptions, and
    ``merge_schema`` for the metadata keys."""
    if curated is None:
        return live
    fields = {}
    for name in _STRING_FIELDS:
        live_field = live.fields.get(name)
        curated_field = curated.fields.get(name)
        description = (
            curated_field.description
            if curated_field and _has_text(curated_field.description)
            else live_field.description if live_field else None
        )
        count = live_field.count if live_field else 0
        if live_field or _has_text(description):
            fields[name] = FieldEntry(count=count, description=description)
    return CollectionSchema(
        record_count=live.record_count,
        description=(
            curated.description if _has_text(curated.description) else live.description
        ),
        uri=curated.uri if _has_text(curated.uri) else live.uri,
        fields=fields,
        metadata_keys=merge_schema(live.metadata_keys, curated.metadata_keys),
    )


def _overlay_entry(base: SchemaEntry, over: SchemaEntry) -> SchemaEntry:
    texts = dict(base.value_descriptions or {})
    for value, text in (over.value_descriptions or {}).items():
        # An unnamed-but-undescribed value never erases a description.
        if text is not None or value not in texts:
            texts[value] = text
    return replace(
        base,
        description=(
            over.description if _has_text(over.description) else base.description
        ),
        value_descriptions=texts,
    )


def overlay_curated(base: CollectionSchema, over: CollectionSchema) -> CollectionSchema:
    """Lay ``over``'s curated fields on ``base``, field by field: the
    collection ``description`` and ``uri``, each field's ``description``, and
    each metadata key's ``description`` and ``value_descriptions`` entries.
    Live fields (counts, types, values) stay ``base``'s. Neither input is
    changed."""
    fields = dict(base.fields)
    for name, field_over in over.fields.items():
        if name in fields:
            if _has_text(field_over.description):
                fields[name] = replace(fields[name], description=field_over.description)
        else:
            fields[name] = replace(field_over)
    keys = dict(base.metadata_keys)
    for name, key_over in over.metadata_keys.items():
        keys[name] = (
            _overlay_entry(keys[name], key_over) if name in keys else replace(key_over)
        )
    return replace(
        base,
        description=(
            over.description if _has_text(over.description) else base.description
        ),
        uri=over.uri if _has_text(over.uri) else base.uri,
        fields=fields,
        metadata_keys=keys,
    )
