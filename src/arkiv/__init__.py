"""arkiv: Universal personal data format."""

__version__ = "0.4.1"

from .record import Record, normalize_timestamp, parse_record, parse_jsonl
from .schema import (
    SchemaEntry,
    CollectionSchema,
    discover_schema,
    load_schema_yaml,
    save_schema_yaml,
)
from .readme import Readme, parse_readme, save_readme
from .bundle import (
    bundle_format,
    is_bundle,
    iter_jsonl,
    open_member,
    pack_bundle,
    peek_jsonl,
    records_to_jsonl,
    unpack_bundle,
    write_bundle,
)
from .database import Database
from .archive import ArchiveResult, Collection, write_archive
from .errors import ArkivWarning

__all__ = [
    "Record",
    "normalize_timestamp",
    "parse_record",
    "parse_jsonl",
    "SchemaEntry",
    "CollectionSchema",
    "discover_schema",
    "load_schema_yaml",
    "save_schema_yaml",
    "Readme",
    "parse_readme",
    "save_readme",
    "Database",
    "write_archive",
    "Collection",
    "ArchiveResult",
    "ArkivWarning",
    "bundle_format",
    "is_bundle",
    "iter_jsonl",
    "open_member",
    "pack_bundle",
    "peek_jsonl",
    "records_to_jsonl",
    "unpack_bundle",
    "write_bundle",
]
