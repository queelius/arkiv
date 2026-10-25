"""SQLite database for arkiv records."""

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Union

import yaml

from .archive import (
    ArchiveLayout,
    ArchiveSpec,
    CollectionSource,
    CollectionSpec,
    StalePaths,
    _utc_stamp,
    check_media_path,
    collection_path,
    container_readme,
    discover_layout,
    plain_paragraph,
    planned_deletions,
    validate_collection_name,
)
from .bundle import (
    Member,
    _atomic_replace,
    is_fingerprinted,
    iter_media_files,
    iter_source_files,
)
from .readme import Readme
from .record import _STRING_FIELDS, Record, normalize_timestamp, parse_jsonl
from .schema import (
    SchemaAccumulator,
    SchemaEntry,
    CollectionSchema,
    FieldEntry,
    _is_curated_entry,
    discover_schema_from_metadata,
    merge_collection,
    merge_schema,
    overlay_curated,
)

def _fingerprinted_files(source: Path) -> Iterator[Any]:
    """Yield ``(relposix, path)`` for each file the freshness checks cover:
    the source files minus those longecho regenerates (``is_fingerprinted``).
    For a bare ``.jsonl`` file, that one file, named by its own file name."""
    if source.is_file():
        yield source.name, source
        return
    for relposix, p in iter_source_files(source):
        if is_fingerprinted(PurePosixPath(relposix)):
            yield relposix, p


def _source_fingerprint(source_dir: Union[str, Path]) -> str:
    """A content hash of the directory form, stable across re-conversions.

    SHA-256 over each fingerprinted source file's relative path and its own
    content hash, in sorted path order. Two directories with identical
    canonical files (regardless of the derived .db, ``FIXITY.sha256`` or
    ``site/``) produce the same fingerprint.
    """
    h = hashlib.sha256()
    for relposix, p in _fingerprinted_files(Path(source_dir)):
        h.update(relposix.encode("utf-8"))
        h.update(b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def _source_signature(source: Union[str, Path]) -> str:
    """A cheap stat signature of the source set, for auto-db freshness.

    SHA-256 over the sorted ``(relposix, size, mtime_ns)`` of the same files
    the content fingerprint covers (no file is read). Unlike an
    "any file newer than the db" check it also changes when a file is
    deleted, renamed, or replaced by one with an older mtime. For a bare
    ``.jsonl`` file it covers that one file.
    """
    entries = []
    for relposix, p in _fingerprinted_files(Path(source)):
        try:
            st = p.stat()
        except OSError:
            continue
        entries.append((relposix, st.st_size, st.st_mtime_ns))
    h = hashlib.sha256()
    for relposix, size, mtime_ns in sorted(entries):
        h.update(f"{relposix}\0{size}\0{mtime_ns}\n".encode("utf-8"))
    return h.hexdigest()


# Internal call sites keep the old name; the rule itself lives in archive.py.
_validate_collection_name = validate_collection_name


@dataclass
class CollectionRow:
    """One row of ``_collections``: a collection's stored layout and curation.

    ``path`` is the file path relative to the archive root as imported
    (``sub/data.jsonl``), or None when there is no stored layout (a bare
    ``.jsonl`` import). ``field_docs`` maps a known record field to its
    curated description.
    """

    name: str
    path: Optional[str] = None
    description: Optional[str] = None
    uri: Optional[str] = None
    field_docs: Dict[str, str] = field(default_factory=dict)


def _dump_frontmatter(frontmatter: Dict[str, Any]) -> str:
    """README frontmatter as stored YAML text (``_metadata`` and ``_readmes``)."""
    text: str = yaml.safe_dump(
        frontmatter,
        default_flow_style=False,
        allow_unicode=True,
        sort_keys=False,
    )
    return text


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and value != ""


def _first_text(*candidates: Optional[str]) -> Optional[str]:
    """The first candidate that is a non-empty string, else None."""
    for candidate in candidates:
        if _has_text(candidate):
            return candidate
    return None


def _curated_view(
    layout: ArchiveLayout, source: CollectionSource
) -> Optional[CollectionSchema]:
    """A collection's curated schema: its root ``schema.yaml`` entry, overlaid
    field by field by its container's (the container wins, spec section 3)."""
    root = layout.schemas.get(None, {}).get(source.name)
    container = (
        layout.schemas.get(source.container, {}).get(source.name)
        if source.container is not None
        else None
    )
    if root is not None and container is not None:
        return overlay_curated(root, container)
    return container if container is not None else root


def _export_path(row: CollectionRow, nested: Optional[bool]) -> str:
    """Where export writes a collection (spec section 3, "Layout on
    export"): its stored path, or ``<name>.jsonl`` with none; ``nested``
    True or False forces the layout (:func:`archive.collection_path`)."""
    if nested is None and row.path is not None:
        return row.path
    return collection_path(row.name, bool(nested))


def _listed_description(contents: Any, name: Any) -> Optional[str]:
    """The description of a collection with no ``_collections`` row (a 0.4
    database, or one made by ``write_record``), from the stored root
    ``contents`` entry naming it: ``<name>.jsonl`` first, then the 0.4
    nested-style ``<name>/``, as 0.4.1's export read it. A collection that
    has a row keeps the row's description, so this is never asked for it."""
    by_path: Dict[str, Any] = {}
    for item in contents if isinstance(contents, list) else []:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            by_path.setdefault(item["path"], item.get("description"))
    return _first_text(by_path.get(f"{name}.jsonl"), by_path.get(f"{name}/"))


def _stored_metadata(text: Any, where: str) -> Optional[Dict[str, Any]]:
    """A ``records.metadata`` cell as a dict: NULL, or JSON object text."""
    if text is None:
        return None
    if not isinstance(text, str):
        raise ValueError(f"{where}: metadata is {type(text).__name__}, not text")
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError(f"{where}: metadata is not valid JSON") from None
    if not isinstance(data, dict):
        raise ValueError(f"{where}: metadata is not a JSON object")
    return data


def _stored_text(value: Any, what: str) -> Optional[str]:
    """A stored text cell (README frontmatter or body): NULL or text."""
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{what} is {type(value).__name__}, not text")
    return value


def _json_object(text: Any, what: str) -> Dict[str, Any]:
    """A stored JSON column that must hold an object (``{}`` for NULL)."""
    if text is None:
        return {}
    try:
        data = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ValueError(f"{what} is not a JSON object: {text!r}")
    return data


def _allow_all(*_args: Any) -> int:
    """An authorizer that permits every action: equivalent to having none."""
    return sqlite3.SQLITE_OK


def _canonical_timestamp(value: Any) -> Any:
    """SQL function body: a stored timestamp in the canonical form, exactly
    as ``_migrate_timestamps`` would store it (other values unchanged)."""
    return normalize_timestamp(value)[0]


class Database:
    """SQLite query layer over arkiv records."""

    def __init__(self, path: Union[str, Path], read_only: bool = False):
        self.path = Path(path)
        if read_only:
            if not self.path.exists():
                raise FileNotFoundError(f"Database not found: {self.path}")
            self.conn = sqlite3.connect(
                self.path.resolve().as_uri() + "?mode=ro", uri=True
            )
        else:
            self.conn = sqlite3.connect(str(self.path))
            self._ensure_tables()
        self.conn.row_factory = sqlite3.Row

    def _ensure_tables(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS records (
                id INTEGER PRIMARY KEY,
                collection TEXT,
                mimetype TEXT,
                uri TEXT,
                content TEXT,
                timestamp TEXT,
                timestamp_original TEXT,
                metadata JSON
            );

            CREATE TABLE IF NOT EXISTS _schema (
                collection TEXT,
                key_path TEXT,
                type TEXT,
                count INTEGER,
                sample_values TEXT,
                description TEXT,
                example TEXT
            );

            CREATE TABLE IF NOT EXISTS _metadata (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE TABLE IF NOT EXISTS _assets (
                path TEXT PRIMARY KEY,
                content BLOB
            );

            CREATE TABLE IF NOT EXISTS _collections (
                collection TEXT PRIMARY KEY,
                path TEXT,
                description TEXT,
                uri TEXT,
                fields TEXT
            );

            CREATE TABLE IF NOT EXISTS _readmes (
                dir TEXT PRIMARY KEY,
                frontmatter TEXT,
                body TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_records_collection ON records(collection);
            CREATE INDEX IF NOT EXISTS idx_records_mimetype ON records(mimetype);
            CREATE INDEX IF NOT EXISTS idx_records_timestamp ON records(timestamp);
        """
        )
        # Migration: pre-existing databases predating timestamp_original get
        # the column added so the normalized/original split works on them too.
        cols = {row[1] for row in self.conn.execute("PRAGMA table_info(records)")}
        if "timestamp_original" not in cols:
            self.conn.execute("ALTER TABLE records ADD COLUMN timestamp_original TEXT")
            self.conn.commit()
        # Migration: _schema.example keeps a high-cardinality key's example
        # apart from enumerated values (sample_values used to hold both).
        if not self._has_column("_schema", "example"):
            self.conn.execute("ALTER TABLE _schema ADD COLUMN example TEXT")
            self.conn.commit()
        # Migration: _schema.value_descriptions holds a key's curated notes on
        # individual values (JSON, keyed by schema.value_key).
        if not self._has_column("_schema", "value_descriptions"):
            self.conn.execute("ALTER TABLE _schema ADD COLUMN value_descriptions TEXT")
            self.conn.commit()
        self._migrate_timestamps()

    def _migrate_timestamps(self) -> None:
        """Rewrite `timestamp` into the 0.3 canonical form (spec section 6).

        Runs once per database, on a writable open, marked by the `_metadata`
        key `timestamp_form`. Each row is recomputed from the exact input
        (`COALESCE(timestamp_original, timestamp)`), so the result matches a
        fresh import; `timestamp_original` keeps that input unless it already
        is the canonical form. A fresh database has no rows and is marked at
        once. Read-only opens never reach this, so an old database keeps its
        old order until the next convert or writable open.
        """
        if self.get_metadata_value("timestamp_form") is not None:
            return
        rows = self.conn.execute(
            "SELECT id, COALESCE(timestamp_original, timestamp) FROM records "
            "WHERE COALESCE(timestamp_original, timestamp) IS NOT NULL"
        ).fetchall()
        updates = []
        for row_id, source in rows:
            canonical, original = normalize_timestamp(source)
            updates.append((canonical, original, row_id))
        with self.conn:
            self.conn.executemany(
                "UPDATE records SET timestamp = ?, timestamp_original = ? "
                "WHERE id = ?",
                updates,
            )
            self.conn.execute(
                "INSERT OR REPLACE INTO _metadata (key, value) "
                "VALUES ('timestamp_form', '0.3')"
            )

    def import_jsonl(
        self, path: Union[str, Path], collection: Optional[str] = None
    ) -> int:
        """Import a JSONL file into the database.

        Replaces any existing records in the same collection. Curation already
        stored for the collection (its ``_collections`` row, and each key's
        description and ``value_descriptions``) survives the reimport; a new
        collection gets a ``_collections`` row with no stored path.
        Returns the number of records imported.
        """
        path = Path(path)
        if collection is None:
            collection = path.stem
        stored = self._load_collection_row(collection)
        curated = CollectionSchema(
            description=stored.description if stored else None,
            uri=stored.uri if stored else None,
            fields={
                name: FieldEntry(description=text)
                for name, text in (stored.field_docs if stored else {}).items()
            },
            metadata_keys=self._load_schema_entries(collection),
        )
        with self._transaction():
            return self._import_collection(
                collection,
                parse_jsonl(path),
                path=stored.path if stored else None,
                curated=curated,
            )

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """Commit the writes made inside once, at the end; roll every one of
        them back on any exception, so a failed import changes nothing.

        The helpers called inside (``_import_collection``,
        ``_save_schema_entries``, ``_store_readme_metadata``) never commit.
        """
        try:
            yield
        except BaseException:
            self.conn.rollback()
            raise
        self.conn.commit()

    def _import_collection(
        self,
        collection: str,
        records: Iterable[Record],
        *,
        path: Optional[str],
        curated: Optional[CollectionSchema],
        listed: Optional[str] = None,
    ) -> int:
        """Replace one collection: its records, ``_schema`` rows and
        ``_collections`` row.

        Records are streamed once, each inserted and fed to the one schema
        discovery. Live schema values come only from that discovery; from
        ``curated`` only the curated fields are taken (``merge_collection``).
        The collection description is the curated one, else ``listed`` (the
        description of the ``contents`` entry that lists the collection).
        Returns the number of records imported.
        """
        _validate_collection_name(collection)
        self.conn.execute("DELETE FROM records WHERE collection = ?", (collection,))
        acc = SchemaAccumulator()
        count = 0
        for record in records:
            ts_norm, ts_orig = normalize_timestamp(record.timestamp)
            self.conn.execute(
                "INSERT INTO records (collection, mimetype, uri, content, "
                "timestamp, timestamp_original, metadata) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    collection,
                    record.mimetype,
                    record.uri,
                    record.content,
                    ts_norm,
                    ts_orig,
                    json.dumps(record.metadata) if record.metadata else None,
                ),
            )
            acc.add(record)
            count += 1
        schema = merge_collection(acc.result(), curated)
        self._save_schema_entries(collection, schema.metadata_keys)
        field_docs = {
            name: entry.description
            for name, entry in schema.fields.items()
            if _has_text(entry.description)
        }
        values = (
            path,
            _first_text(schema.description, listed),
            schema.uri if _has_text(schema.uri) else None,
            json.dumps(field_docs) if field_docs else None,
            collection,
        )
        # Update in place when the row exists, so a reimported collection
        # keeps its rowid and with it its place in the collection order.
        updated = self.conn.execute(
            "UPDATE _collections SET path = ?, description = ?, uri = ?, "
            "fields = ? WHERE collection = ?",
            values,
        )
        if updated.rowcount == 0:
            self.conn.execute(
                "INSERT INTO _collections (path, description, uri, fields, "
                "collection) VALUES (?, ?, ?, ?, ?)",
                values,
            )
        return count

    def import_layout(self, layout: ArchiveLayout) -> int:
        """Import every collection of a discovered layout (the one import path).

        For each collection, in layout order: its records, its schema (live
        values from the data; curated fields from the root ``schema.yaml``
        entry overlaid by the container's), and its ``_collections`` row. The
        description is the first found of: container ``schema.yaml``, root
        ``schema.yaml``, then the ``contents`` entry that lists the collection
        (the container README's, or the root README's when the root lists it
        directly; spec section 3). A directory entry's description describes
        the container, never a collection. Then one ``_readmes`` row per
        container (all earlier rows are replaced) and the root README in
        ``_metadata``. Returns the number of records imported.

        The layout's ``_collections`` rows are deleted first and re-inserted
        in layout order, so a reordered directory reorders the collections
        (decision 4: rowid order is the collection order; the directory form
        is authoritative). Only a bare ``import_jsonl`` keeps a row in place.
        The whole import is one transaction: if any collection fails, the
        database is left exactly as it was.
        """
        with self._transaction():
            self.conn.executemany(
                "DELETE FROM _collections WHERE collection = ?",
                [(source.name,) for source in layout.collections],
            )
            total = 0
            for source in layout.collections:
                total += self._import_collection(
                    source.name,
                    parse_jsonl(source.file),
                    path=source.path,
                    curated=_curated_view(layout, source),
                    listed=source.listed_description,
                )
            self.conn.execute("DELETE FROM _readmes")
            for directory, readme in layout.containers.items():
                self.conn.execute(
                    "INSERT INTO _readmes (dir, frontmatter, body) VALUES (?, ?, ?)",
                    (
                        directory,
                        (
                            None
                            if readme is None
                            else _dump_frontmatter(readme.frontmatter)
                        ),
                        None if readme is None else readme.body,
                    ),
                )
            if layout.readme is not None:
                self._store_readme_metadata(layout.readme)
        return total

    def load_collections(self) -> List[CollectionRow]:
        """The ``_collections`` rows in import (rowid) order: the one reader.

        A NULL ``fields`` column (no curated field descriptions) reads as
        ``{}``. A database without the table (0.4, opened read-only) yields
        ``[]``.
        """
        return self._select_collections("ORDER BY rowid", ())

    def collection_rows(self) -> List[CollectionRow]:
        """Every collection, in collection order (decision 4): the
        ``_collections`` rows, then the collections only ``records`` holds
        (a 0.4 database, or ``write_record``), by name, each described by
        the stored root ``contents`` entry naming it
        (:func:`_listed_description`). The one list export and the MCP
        manifest share."""
        rows = self.load_collections()
        known = {row.name for row in rows}
        stored = self._load_readme_metadata()
        contents = stored.frontmatter.get("contents") if stored is not None else None
        rows.extend(
            CollectionRow(name=r[0], description=_listed_description(contents, r[0]))
            for r in self.conn.execute(
                "SELECT DISTINCT collection FROM records ORDER BY collection"
            )
            if r[0] not in known
        )
        return rows

    def _load_collection_row(self, collection: str) -> Optional[CollectionRow]:
        rows = self._select_collections("WHERE collection = ?", (collection,))
        return rows[0] if rows else None

    def _select_collections(self, clause: str, params: tuple) -> List[CollectionRow]:
        try:
            rows = self.conn.execute(
                "SELECT collection, path, description, uri, fields "
                f"FROM _collections {clause}",
                params,
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        return [
            CollectionRow(
                name=row[0],
                path=row[1],
                description=row[2],
                uri=row[3],
                field_docs=_json_object(
                    row[4], f"_collections.fields of {row[0]!r}"
                ),
            )
            for row in rows
        ]

    def load_readmes(self) -> Dict[str, Optional[Readme]]:
        """Container READMEs by directory, in import order: the one reader of
        ``_readmes``. A container with no README (both columns NULL) maps to
        None. A database without the table yields ``{}``."""
        try:
            rows = self.conn.execute(
                "SELECT dir, frontmatter, body FROM _readmes ORDER BY rowid"
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
        readmes: Dict[str, Optional[Readme]] = {}
        for directory, frontmatter, body in rows:
            if frontmatter is None and body is None:
                readmes[directory] = None
            else:
                readmes[directory] = Readme(
                    frontmatter=self._parse_stored_frontmatter(frontmatter),
                    body=_stored_text(body, f"the stored README of {directory!r}")
                    or "",
                )
        return readmes

    def _parse_stored_frontmatter(self, text: Optional[str]) -> Dict[str, Any]:
        """Stored YAML frontmatter text as a dict (``{}`` if absent or not a
        mapping); invalid YAML raises ``ValueError`` naming the database."""
        if _stored_text(text, "stored README frontmatter") is None:
            return {}
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise ValueError(
                f"invalid YAML in the README frontmatter stored in {self.path}: {e}"
            ) from None
        return data if isinstance(data, dict) else {}

    def insert_record(
        self,
        collection: str,
        content: str,
        mimetype: str = "text/plain",
        timestamp: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Insert a single record. Append semantics (does not delete existing records).

        Returns dict with id, collection, and timestamp of the inserted record.

        Note: the pre-computed schema in `_schema` is NOT updated by this
        method. New metadata keys from inserted records are invisible to
        `get_schema()` until `refresh_schema(collection)` is called or
        the collection is reimported. This is a deliberate trade-off:
        per-insert schema recomputation would make the write path O(n).
        """
        _validate_collection_name(collection)
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError(
                f"metadata must be a dict or None, got {type(metadata).__name__}"
            )
        if timestamp is None:
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc)
            timestamp = (
                f"{now.year:04d}-{now.month:02d}-{now.day:02d}"
                f"T{now.hour:02d}:{now.minute:02d}:{now.second:02d}"
                f".{now.microsecond:06d}Z"
            )
        ts_norm, ts_orig = normalize_timestamp(timestamp)
        metadata_json = json.dumps(metadata) if metadata else None
        cursor = self.conn.execute(
            "INSERT INTO records (collection, mimetype, uri, content, timestamp, timestamp_original, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (collection, mimetype, None, content, ts_norm, ts_orig, metadata_json),
        )
        # Track that the database has diverged from the directory form since
        # the last conversion, so `arkiv status` can surface unexported writes.
        self._bump_inserts_counter()
        self.conn.commit()
        return {
            "id": cursor.lastrowid,
            "collection": collection,
            "timestamp": ts_norm,
        }

    def get_metadata_value(self, key: str) -> Optional[str]:
        """Read a single value from the _metadata KV table, or None."""
        try:
            row = self.conn.execute(
                "SELECT value FROM _metadata WHERE key = ?", (key,)
            ).fetchone()
        except sqlite3.OperationalError:
            return None
        return row[0] if row else None

    def get_unexported_writes(self) -> int:
        """How many records were inserted since the last conversion."""
        try:
            return int(self.get_metadata_value("inserts_since_convert") or 0)
        except (TypeError, ValueError):
            return 0

    def _bump_inserts_counter(self) -> None:
        """Increment the insert-since-convert counter (caller commits)."""
        self.conn.execute(
            "INSERT OR REPLACE INTO _metadata (key, value) "
            "VALUES ('inserts_since_convert', ?)",
            (str(self.get_unexported_writes() + 1),),
        )

    def store_source_fingerprint(self, source_dir: Union[str, Path]) -> str:
        """Record a content fingerprint of the source directory.

        Called when converting a directory into this database. Stores the
        fingerprint in _metadata and resets the insert-since-convert counter,
        marking the two forms as in sync as of now. Returns the fingerprint.
        """
        fp = _source_fingerprint(Path(source_dir))
        upsert = "INSERT OR REPLACE INTO _metadata (key, value) VALUES (?, ?)"
        self.conn.execute(upsert, ("source_fingerprint", fp))
        self.conn.execute(upsert, ("inserts_since_convert", "0"))
        self.conn.commit()
        return fp

    def store_source_signature(self, signature: str) -> None:
        """Record the stat signature of the source set this database was
        built from (see :func:`_source_signature`). ``arkiv query`` and
        ``arkiv mcp`` compare it to decide whether the auto-db is stale."""
        self.conn.execute(
            "INSERT OR REPLACE INTO _metadata (key, value) VALUES (?, ?)",
            ("source_signature", signature),
        )
        self.conn.commit()

    def sync_status(self, source_dir: Union[str, Path]) -> Dict[str, Any]:
        """Report whether this database is in sync with *source_dir*.

        Compares the directory's current content fingerprint against the one
        stored at the last conversion, and reads the insert-since-convert
        counter. ``in_sync`` is true only when a fingerprint was recorded, the
        directory is unchanged, and no records were written since.
        """
        stored = self.get_metadata_value("source_fingerprint")
        inserts = self.get_unexported_writes()
        has_fp = stored is not None
        directory_changed = bool(
            has_fp and _source_fingerprint(Path(source_dir)) != stored
        )
        in_sync = bool(has_fp and not directory_changed and inserts == 0)
        return {
            "has_fingerprint": has_fp,
            "directory_changed": directory_changed,
            "unexported_writes": inserts,
            "in_sync": in_sync,
        }

    def refresh_schema(self, collection: str) -> None:
        """Recompute and persist the schema for a collection.

        Scans all records in the given collection, rebuilds the `_schema`
        rows from scratch, and preserves the existing curated fields (each
        key's description and ``value_descriptions``).
        Call this after a batch of `insert_record()` writes to bring the
        pre-computed schema back in sync with the data.
        """
        _validate_collection_name(collection)

        def _metadata_iter():
            for row in self.conn.execute(
                "SELECT metadata FROM records WHERE collection = ?",
                (collection,),
            ):
                if row[0] is None:
                    continue
                yield json.loads(row[0])

        schema = discover_schema_from_metadata(_metadata_iter())
        stored = self._load_schema_entries(collection)
        with self._transaction():
            self._save_schema_entries(collection, merge_schema(schema, stored))

    def _load_schema_entries(self, collection: str) -> Dict[str, SchemaEntry]:
        """Load the stored ``_schema`` rows for a collection, in stored order.

        The one reader of ``_schema``. A database without the table yields
        ``{}``; one from before the ``example`` or ``value_descriptions``
        column (opened read-only, so never migrated) reads it as NULL.
        """
        if not self._has_column("_schema", "key_path"):
            return {}
        optional = ", ".join(
            col if self._has_column("_schema", col) else "NULL"
            for col in ("example", "value_descriptions")
        )
        rows = self.conn.execute(
            "SELECT key_path, type, count, sample_values, description, "
            f"{optional} FROM _schema WHERE collection = ? ORDER BY rowid",
            (collection,),
        ).fetchall()
        return {
            row[0]: SchemaEntry(
                type=row[1],
                count=row[2],
                values=json.loads(row[3]) if row[3] is not None else None,
                example=json.loads(row[5]) if row[5] is not None else None,
                description=row[4],
                value_descriptions=(
                    _json_object(
                        row[6], f"_schema.value_descriptions of {collection}.{row[0]}"
                    )
                    if row[6] is not None
                    else None
                ),
            )
            for row in rows
        }

    def _save_schema_entries(
        self, collection: str, entries: Dict[str, SchemaEntry]
    ) -> None:
        """Replace _schema rows for a collection with the given entries.

        Does not commit: the caller owns the transaction."""
        self.conn.execute(
            "DELETE FROM _schema WHERE collection = ?", (collection,)
        )
        for key, entry in entries.items():
            self.conn.execute(
                "INSERT INTO _schema (collection, key_path, type, count, "
                "sample_values, description, example, value_descriptions) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    collection,
                    key,
                    entry.type,
                    entry.count,
                    json.dumps(entry.values) if entry.values is not None else None,
                    entry.description,
                    json.dumps(entry.example) if entry.example is not None else None,
                    (
                        json.dumps(entry.value_descriptions)
                        if entry.value_descriptions is not None
                        else None
                    ),
                ),
            )

    @staticmethod
    def _read_only_authorizer(action, *_args):
        """SQLite authorizer that allows only read operations."""
        allowed = {
            sqlite3.SQLITE_SELECT,
            sqlite3.SQLITE_READ,
            sqlite3.SQLITE_FUNCTION,
            # SQLITE_RECURSIVE (action 33): authorizes the recursion step
            # inside a WITH RECURSIVE CTE. It is a read-only operation, and
            # query() already admits the WITH prefix, so without this the
            # authorizer would deny every recursive CTE. getattr keeps the
            # 3.8 floor honest in case the constant name is unavailable; the
            # numeric action code is stable across SQLite versions.
            getattr(sqlite3, "SQLITE_RECURSIVE", 33),
        }
        return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY

    def query(self, sql: str) -> List[Dict[str, Any]]:
        """Run a read-only SQL query. Returns list of dicts (unbounded)."""
        rows, _ = self._run_query(sql, max_rows=None)
        return rows

    def query_bounded(
        self, sql: str, max_rows: int, timeout_s: Optional[float] = None
    ) -> "tuple[List[Dict[str, Any]], bool]":
        """Run a read-only query, returning at most *max_rows* rows.

        Returns ``(rows, truncated)`` and fetches at most ``max_rows + 1``
        rows internally, so a broad query cannot materialize an unbounded
        result. With *timeout_s*, a statement still running after that many
        seconds is aborted and ``ValueError`` is raised. Used by the MCP
        server to cap what an LLM can pull at once.
        """
        return self._run_query(sql, max_rows=max_rows, timeout_s=timeout_s)

    # How many SQLite VM steps pass between deadline checks.
    _PROGRESS_INTERVAL = 10_000

    def _run_query(self, sql, max_rows, timeout_s=None):
        normalized = sql.strip().upper()
        if not normalized.startswith(("SELECT", "WITH")):
            raise ValueError("Only SELECT queries are allowed")

        timed_out = False
        try:
            if timeout_s is not None:
                deadline = time.monotonic() + timeout_s

                def _past_deadline() -> int:
                    nonlocal timed_out
                    if time.monotonic() > deadline:
                        timed_out = True
                        return 1  # nonzero aborts the statement
                    return 0

                self.conn.set_progress_handler(_past_deadline, self._PROGRESS_INTERVAL)
            self.conn.set_authorizer(self._read_only_authorizer)
            cursor = self.conn.execute(sql)

            if cursor.description is None:
                raise ValueError("Only SELECT queries are allowed")

            columns = [desc[0] for desc in cursor.description]
            if max_rows is None:
                rows = cursor.fetchall()
                return ([dict(zip(columns, row)) for row in rows], False)
            fetched = cursor.fetchmany(max_rows + 1)
            truncated = len(fetched) > max_rows
            rows = fetched[:max_rows]
            return ([dict(zip(columns, row)) for row in rows], truncated)
        except (sqlite3.Error, sqlite3.Warning) as e:
            if timed_out:
                raise ValueError(
                    f"query exceeded the {timeout_s:g} second time limit"
                ) from None
            raise ValueError(str(e)) from None
        finally:
            # set_authorizer(None) clears the hook only on Python 3.11+; on
            # 3.8-3.10 it installs None as the callback and SQLite then denies
            # every later statement on this connection. Allow-all is
            # equivalent on every version.
            self.conn.set_authorizer(_allow_all)
            if timeout_s is not None:
                self.conn.set_progress_handler(None, 0)

    def get_info(self) -> Dict[str, Any]:
        """Get database info: total records, collections, counts."""
        total = self.conn.execute("SELECT COUNT(*) FROM records").fetchone()[0]

        collections = {}
        for row in self.conn.execute(
            "SELECT collection, COUNT(*) as cnt FROM records GROUP BY collection"
        ):
            collections[row[0]] = {"record_count": row[1]}

        return {"total_records": total, "collections": collections}

    def get_readme(self) -> Optional["Readme"]:
        """Get stored README metadata, or None if not present."""
        return self._load_readme_metadata()

    def get_schema(self, collection: Optional[str] = None) -> Dict[str, Any]:
        """Get pre-computed schema for one or all collections."""
        if collection:
            entries = self._load_schema_entries(collection)
            record_count = self.conn.execute(
                "SELECT COUNT(*) FROM records WHERE collection = ?",
                (collection,),
            ).fetchone()[0]
            result: Dict[str, Any] = {
                "collection": collection,
                "record_count": record_count,
            }
            row = self._load_collection_row(collection)
            if row is not None and row.description is not None:
                result["description"] = row.description
            if row is not None and row.uri is not None:
                result["uri"] = row.uri
            result["metadata_keys"] = {}
            for key, schema_entry in entries.items():
                entry = {
                    "type": schema_entry.type,
                    "count": schema_entry.count,
                    "values": (
                        schema_entry.values if schema_entry.values is not None else []
                    ),
                }
                if schema_entry.example is not None:
                    entry["example"] = schema_entry.example
                if schema_entry.description is not None:
                    entry["description"] = schema_entry.description
                texts = {
                    value: text
                    for value, text in (schema_entry.value_descriptions or {}).items()
                    if text is not None
                }
                if texts:
                    entry["value_descriptions"] = texts
                result["metadata_keys"][key] = entry
            return result
        else:
            result = {}
            for row in self.conn.execute(
                "SELECT DISTINCT collection FROM _schema"
            ):
                result[row[0]] = self.get_schema(row[0])
            return result

    def merge_curated_schema(
        self, collection: str, curated_keys: Dict[str, SchemaEntry]
    ) -> None:
        """Merge curated keys into a collection's stored ``_schema`` rows
        (``merge_schema``: curated descriptions and ``value_descriptions``;
        documented keys absent from the data are added with count 0).

        A library helper; directory import no longer calls it, since
        ``import_layout`` merges curation while it imports.
        """
        existing = self._load_schema_entries(collection)
        merged = merge_schema(existing, curated_keys)
        with self._transaction():
            self._save_schema_entries(collection, merged)

    def _store_readme_metadata(self, readme: "Readme") -> None:
        """Store README frontmatter and body in _metadata KV table.

        Does not commit: the caller owns the transaction."""
        upsert = "INSERT OR REPLACE INTO _metadata (key, value) VALUES (?, ?)"
        if readme.frontmatter:
            self.conn.execute(
                upsert, ("readme_frontmatter", _dump_frontmatter(readme.frontmatter))
            )
        if readme.body:
            self.conn.execute(upsert, ("readme_body", readme.body))

    def _load_readme_metadata(self) -> Optional["Readme"]:
        """Load README data from _metadata table. Returns Readme or None."""
        try:
            rows = self.conn.execute(
                "SELECT key, value FROM _metadata"
            ).fetchall()
        except sqlite3.OperationalError:
            return None

        meta = {row[0]: row[1] for row in rows}
        # Other keys (fingerprint, counters, timestamp_form) are bookkeeping,
        # not README text: without a README key there is no stored README.
        if "readme_frontmatter" not in meta and "readme_body" not in meta:
            return None

        return Readme(
            frontmatter=self._parse_stored_frontmatter(meta.get("readme_frontmatter")),
            body=_stored_text(meta.get("readme_body"), "stored README body") or "",
        )

    def _has_column(self, table: str, column: str) -> bool:
        """True if *table* has *column* (table name is internal, not input)."""
        try:
            cols = {
                row[1] for row in self.conn.execute(f"PRAGMA table_info({table})")
            }
        except sqlite3.OperationalError:
            return False
        return column in cols

    def export(
        self,
        output_dir: Union[str, Path],
        nested: Optional[bool] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
    ) -> None:
        """Export the database as an archive: JSONL, README.md, schema.yaml
        and ``media/``, through the member builder ``write_archive`` uses, so
        the same data gives the same bytes (spec sections 1, 2).

        Args:
            output_dir: The archive to write: a directory, or a ``.zip`` /
                ``.tar.gz`` / ``.tgz`` bundle (form by extension).
            nested: None (the default) puts each collection at its stored
                path, re-creating the imported layout; True forces
                ``<name>/<name>.jsonl`` with a README per collection; False
                forces every collection to the root.
            since: Include records with timestamp >= this ISO 8601 date.
            until: Include records through this ISO 8601 date. With either
                bound, a collection left with no records is not written.

        The stored root README keeps its frontmatter, ``generator`` and
        ``datetime`` included; each is stamped only when absent (spec
        section 5). Writing over an existing archive directory prunes it
        (spec section 2), but refuses to delete media files when the
        directory changed since this database last saw it. A crafted
        database (wrongly typed columns, an asset path outside ``media/``)
        raises ``ValueError``.
        """
        from .archive import write_spec

        target = Path(output_dir)
        spec = self._archive_spec(target, nested, since, until)
        guard = self._prune_guard(
            target, stored_layout=bool(self.load_collections()), nested=nested
        )
        write_spec(target, spec, before_write=guard)

    def _archive_spec(
        self,
        target: Path,
        nested: Optional[bool],
        since: Optional[str],
        until: Optional[str],
    ) -> ArchiveSpec:
        """The archive this database holds, as :func:`archive.build_members`
        takes it: stored README, collections in collection order (decision
        4), their layout, curation and lazily read records, and media."""
        from . import __version__
        from .timefilter import build_time_filter

        time_clause, time_params = build_time_filter(
            since, until, self._timestamp_filter_sql()
        )
        stored = self._load_readme_metadata()
        frontmatter = dict(stored.frontmatter) if stored is not None else {}
        if frontmatter.get("generator") is None:
            frontmatter["generator"] = f"arkiv {__version__}"
        if frontmatter.get("datetime") is None:
            frontmatter["datetime"] = _utc_stamp()
        body = stored.body if stored is not None else ""
        if not body.strip():
            # Decision 13: only an empty body gets the opening paragraph, so a
            # round trip of a write_archive archive does not add a second.
            name = frontmatter.get("name")
            if not isinstance(name, str):
                name = target.resolve().name
            body = plain_paragraph(name, str(frontmatter["generator"]))

        rows = self.collection_rows()
        for row in rows:  # before any path is built from a name, or counted
            validate_collection_name(row.name)
        if time_clause:
            rows = [
                row
                for row in rows
                if self._filtered_count(row.name, time_clause, time_params) > 0
            ]

        collections = [
            CollectionSpec(
                name=row.name,
                path=_export_path(row, nested),
                records=self._export_records(row.name, time_clause, time_params),
                description=row.description,
                uri=row.uri,
                field_docs=dict(row.field_docs),
                key_docs={
                    key: entry
                    for key, entry in self._load_schema_entries(row.name).items()
                    if _is_curated_entry(entry)
                },
            )
            for row in rows
        ]
        stored_readmes = self.load_readmes()
        if nested is None:
            containers = stored_readmes
        elif nested:
            containers = {
                row.name: stored_readmes.get(row.name)
                or container_readme(row.name, row.description)
                for row in rows
            }
        else:
            containers = {}
        return ArchiveSpec(
            frontmatter=frontmatter,
            body=body,
            collections=collections,
            contents=frontmatter.get("contents"),
            containers=containers,
            media=self._export_media(),
            forced_layout=nested is not None,
        )

    def _timestamp_input_sql(self) -> str:
        """The exact timestamp input of a row: ``timestamp_original`` when
        set, else ``timestamp``; a pre-migration database without the
        ``timestamp_original`` column (opened read-only) has only the latter."""
        if self._has_column("records", "timestamp_original"):
            return "COALESCE(timestamp_original, timestamp)"
        return "timestamp"

    def _timestamp_filter_sql(self) -> str:
        """The expression ``--since``/``--until`` compare: the canonical form
        of each row's timestamp (spec section 6). A migrated database stores
        it in ``timestamp`` (and its index serves the filter). An unmigrated
        one, which a read-only open leaves as it is, may hold whole seconds
        as ``...SSZ``, which sorts after a canonical ``...SS.000000Z`` bound,
        so each row's input is canonicalized as the migration would."""
        if self.get_metadata_value("timestamp_form") is not None:
            return "timestamp"
        self.conn.create_function("arkiv_canonical_timestamp", 1, _canonical_timestamp)
        return f"arkiv_canonical_timestamp({self._timestamp_input_sql()})"

    def _filtered_count(self, collection: Any, clause: str, params: List[str]) -> int:
        count: int = self.conn.execute(
            f"SELECT COUNT(*) FROM records WHERE collection = ? AND {clause}",
            [collection, *params],
        ).fetchone()[0]
        return count

    def _export_records(
        self, collection: str, clause: str, params: List[str]
    ) -> Iterator[Record]:
        """A collection's records in id order, read lazily, each column
        type-checked. The timestamp is the exact input
        (``COALESCE(timestamp_original, timestamp)``), so the directory form
        is lossless, while the filter compares the normalized column; a
        pre-migration database without ``timestamp_original`` (opened
        read-only) emits ``timestamp``."""
        ts_expr = self._timestamp_input_sql()
        columns = ", ".join(ts_expr if f == "timestamp" else f for f in _STRING_FIELDS)
        sql = (
            f"SELECT id, {columns}, metadata FROM records WHERE collection = ?"
            + (f" AND {clause}" if clause else "")
            + " ORDER BY id"
        )
        for row in self.conn.execute(sql, [collection, *params]):
            where = f"collection {collection!r}, record id {row[0]}"
            text = dict(zip(_STRING_FIELDS, row[1:-1]))
            for column, value in text.items():
                if value is not None and not isinstance(value, str):
                    raise ValueError(
                        f"{where}: {column} is {type(value).__name__}, not text"
                    )
            yield Record(**text, metadata=_stored_metadata(row[-1], where))

    def _export_media(self) -> Dict[str, Member]:
        """The ``_assets`` rows as ``media/`` members. Each path must be a
        canonical path under ``media/`` (:func:`archive.check_media_path`), so a
        crafted row cannot name ``README.md`` or a JSONL file. A database
        from before the table has no media."""
        try:
            rows = self.conn.execute(
                "SELECT path, content FROM _assets ORDER BY path"
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
        media: Dict[str, Member] = {}
        for rel, content in rows:
            try:
                check_media_path(rel)
            except ValueError:
                raise ValueError(
                    f"unsafe asset path (outside media/): {rel!r}"
                ) from None
            if content is None:
                content = b""
            if not isinstance(content, bytes):
                raise ValueError(
                    f"asset {rel!r}: content is {type(content).__name__}, not a BLOB"
                )
            media[rel] = content
        return media

    def _prune_guard(
        self, target: Path, *, stored_layout: bool, nested: Optional[bool]
    ) -> Callable[[StalePaths], None]:
        """The pre-write hook of a directory export (spec section 2).

        Pruning deletes files: stale collection files, media files, and the
        README.md and schema.yaml of a container left empty
        (:func:`archive.planned_deletions`). It is allowed only when
        ``target`` is the directory this database last saw (its stored
        source fingerprint); otherwise a file added by hand since (a listed
        ``journal.jsonl``, a file in ``media/``) would be lost, so it
        refuses, naming the files. The mirror of
        :func:`refuse_unexported_writes`.

        A database with no stored layout (no ``_collections`` rows: 0.4, or
        only ``write_record`` collections) cannot tell where its collections
        lived, so under the default layout (``nested`` None) it refuses to
        move or delete anything at all, and asks for a rebuild or an
        explicit layout.
        """

        def guard(stale: StalePaths) -> None:
            stale_any = stale.files or stale.containers
            if not stored_layout and nested is None and stale_any:
                moved = [*stale.files, *(f"{d}/" for d in stale.containers)]
                raise ValueError(
                    f"{self.path} has no stored layout (it was built by an "
                    f"older arkiv), so exporting it over {target} would move "
                    f"or delete {', '.join(moved)}. Rebuild the database from "
                    f"the directory with this arkiv (`arkiv convert {target} "
                    f"{self.path}`), or choose a layout explicitly with --flat "
                    "or --nested (nested=False or nested=True)."
                )
            doomed = planned_deletions(target, stale)
            if not doomed:
                return
            stored = self.get_metadata_value("source_fingerprint")
            if stored is not None and stored == _source_fingerprint(target):
                return
            raise ValueError(
                f"{target} has files that {self.path} does not hold: "
                f"{', '.join(doomed)}. The directory is not the one the "
                "database last saw, so exporting would delete files it never "
                "had. Convert the directory into the database first "
                f"(`arkiv convert {target} {self.path}`), or remove the files, "
                "then export again."
            )

        return guard

    def import_assets(self, source_dir: Union[str, Path]) -> int:
        """Slurp an archive's ``media/`` subtree into the ``_assets`` table.

        Binary assets referenced by ``file://media/...`` URIs are stored as
        BLOBs keyed by their archive-relative POSIX path, so the database
        form is a complete peer of the directory form and a db -> dir export
        can reconstruct them byte-for-byte. Replace semantics: existing rows
        are cleared first, keeping re-import idempotent. Returns the number
        of asset files stored.
        """
        self.conn.execute("DELETE FROM _assets")
        count = 0
        for rel, path in iter_media_files(source_dir):
            self.conn.execute(
                "INSERT OR REPLACE INTO _assets (path, content) VALUES (?, ?)",
                (rel, path.read_bytes()),
            )
            count += 1
        self.conn.commit()
        return count

    def import_directory(self, source_dir: Union[str, Path]) -> int:
        """Import a whole archive directory into this database.

        ``import_layout(discover_layout(source_dir))``, then the ``media/``
        subtree. Raises ``ValueError`` when the directory has neither a
        ``README.md`` nor a root-level ``*.jsonl`` file. Returns the number of
        records imported.
        """
        source_dir = Path(source_dir)
        layout = discover_layout(source_dir)
        if layout.readme is None and not layout.collections:
            raise ValueError(
                f"Directory has no README.md and no .jsonl files: {source_dir}"
            )
        count = self.import_layout(layout)
        self.import_assets(source_dir)
        return count

    def import_readme(self, readme_path: Union[str, Path]) -> int:
        """Import the archive a README describes, as ``import_directory``
        does, reading this README (whatever its name) as the root one.

        Raises ``FileNotFoundError`` when ``readme_path`` is not a file.
        Returns total records imported.
        """
        readme_path = Path(readme_path)
        if not readme_path.is_file():
            raise FileNotFoundError(f"README not found: {readme_path}")
        count = self.import_layout(discover_layout(readme_path.parent, readme_path))
        self.import_assets(readme_path.parent)
        return count

    def close(self) -> None:
        self.conn.close()


def refuse_unexported_writes(db_path: Union[str, Path]) -> None:
    """Refuse to replace a database that holds unexported writes.

    Records added through ``insert_record`` (the MCP ``write_record`` tool)
    exist only in the database form until it is exported into a directory.
    Rebuilding the database from its directory would silently destroy them,
    so raise a ``ValueError`` naming the export command instead. A missing
    (or zero-byte) database has nothing to lose; one from an older arkiv
    without the counter counts as zero writes. A SQLite file with no
    ``records`` table is not an arkiv database at all, so it is refused
    rather than replaced or written into.
    """
    db_path = Path(db_path)
    if not db_path.exists() or db_path.stat().st_size == 0:
        return
    try:
        db = Database(db_path, read_only=True)
        try:
            is_arkiv = (
                db.conn.execute(
                    "SELECT 1 FROM sqlite_master "
                    "WHERE type = 'table' AND name = 'records'"
                ).fetchone()
                is not None
            )
            pending = db.get_unexported_writes()
        finally:
            db.close()
    except sqlite3.DatabaseError as e:
        raise ValueError(f"{db_path} is not a readable arkiv database: {e}") from e
    if not is_arkiv:
        raise ValueError(f"{db_path} is not an arkiv database; refusing to replace it")
    if pending > 0:
        raise ValueError(
            f"{db_path} holds {pending} unexported write(s) that a rebuild "
            f"would destroy. Export them first with "
            f"`arkiv convert {db_path} <directory>`, or delete {db_path} to "
            f"discard them, then retry."
        )


def build_database(
    source: Union[str, Path], output: Union[str, Path], *, fingerprint: bool
) -> int:
    """Build ``output`` from scratch from a directory, a ``README.md`` or a
    bare ``.jsonl`` file (one collection, as ``arkiv query`` auto-creates
    beside it).

    The database is populated in a dot-prefixed temp file beside ``output``
    (so no source walk or fingerprint ever sees it) and atomically moved over
    ``output`` only once the import succeeded. A failed build leaves any
    previous ``output`` untouched and no temp file behind. Because nothing
    from the old database survives, collections, README text and schema
    descriptions removed from the directory are gone from the result too.
    Refuses (via :func:`refuse_unexported_writes`) to replace a database
    holding unexported writes. With ``fingerprint``, records the source
    directory's fingerprint so ``arkiv status`` can detect later drift.
    Always records the source's stat signature (taken before the import) in
    ``_metadata['source_signature']``, which ``arkiv query`` uses to tell
    whether the auto-db is stale. The result keeps the mode of the database
    it replaces; a new database follows the umask, as sqlite itself would
    create it. When ``output`` is a symlink, its target is replaced and the
    link is left in place. The temp and replace step is
    :func:`arkiv.bundle._atomic_replace`, the policy bundle writes share.

    Returns the number of records imported.
    """
    source = Path(source)
    output = Path(output)
    refuse_unexported_writes(output)
    is_jsonl = source.suffix.lower() == ".jsonl" and not source.is_dir()
    # What the freshness checks cover: the directory, or the one file.
    scope = source if is_jsonl or source.is_dir() else source.parent
    # Taken before the import, so a file edited while it runs makes the next
    # check see a difference rather than hide it.
    signature = _source_signature(scope)
    with _atomic_replace(output, ".db") as tmp:
        db = Database(tmp)
        try:
            if is_jsonl:
                count = db.import_jsonl(source)
            elif source.is_dir():
                count = db.import_directory(source)
            else:
                count = db.import_readme(source)
            if fingerprint:
                db.store_source_fingerprint(scope)
            db.store_source_signature(signature)
        finally:
            db.close()
    return count
