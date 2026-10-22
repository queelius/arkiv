"""SQLite database for arkiv records."""

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import yaml

from .archive import validate_collection_name
from .bundle import (
    _atomic_replace,
    _member_key,
    _within,
    iter_source_files,
    safe_relpath,
)
from .record import Record, normalize_timestamp, parse_jsonl
from .schema import (
    SchemaEntry,
    CollectionSchema,
    discover_schema,
    discover_schema_from_metadata,
    merge_schema,
)

# Conventional subdirectory for binary assets referenced by file://media/...
# URIs (SPEC 1.2). Its contents are carried through the database form as
# BLOBs in the _assets table so the two forms stay isomorphic.
_MEDIA_DIRNAME = "media"


def _source_fingerprint(source_dir: Union[str, Path]) -> str:
    """A content hash of the directory form, stable across re-conversions.

    SHA-256 over each source file's relative path and its own content hash,
    in sorted path order. Two directories with identical canonical files
    (regardless of the derived .db) produce the same fingerprint.
    """
    h = hashlib.sha256()
    for relposix, p in iter_source_files(source_dir):
        h.update(relposix.encode("utf-8"))
        h.update(b"\0")
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def _collection_name_from_path(path: str) -> str:
    """Extract collection name from a contents entry path.

    Handles both flat form ("conversations.jsonl") and nested form
    ("conversations/"). Python 3.8 compatible (no str.removesuffix).
    """
    name = path.rstrip("/")
    if name.endswith(".jsonl"):
        name = name[: -len(".jsonl")]
    return name


def _resolve_contents_entry(base_dir: Path, archive_root: Path, raw: Any) -> Path:
    """Resolve a README ``contents`` entry; refuse any that leave the archive.

    ``raw`` comes from untrusted frontmatter, so it may not even be a string.
    It must be a relative POSIX path with no ``..`` part, backslash or NUL, and
    the joined path must still resolve (following symlinks) inside
    ``archive_root``. Otherwise a hostile archive could pull any readable
    ``.jsonl`` on the machine into the database. Paths the filesystem cannot
    resolve (symlink loops, over-long names) fail closed as unsafe too.
    """
    unsafe = ValueError(f"unsafe contents path (must stay inside the archive): {raw!r}")
    if not isinstance(raw, str):
        raise unsafe
    # Normalize like a bundle member name (``./a`` and ``a//b`` as 0.4.1 read
    # them; ``a/`` is a directory entry), then validate. The bare ``.`` (from
    # "", "." or "./") is the base directory itself, which callers ignore.
    rel = _member_key(raw)
    if rel != ".":
        try:
            safe_relpath(rel)
        except ValueError:
            raise unsafe from None
    entry = base_dir / rel
    if not _within(entry, archive_root):
        raise unsafe
    try:
        # Callers probe the entry next; surface a probe failure here as unsafe
        # instead of letting an OSError escape as a traceback.
        entry.exists()
    except (OSError, RuntimeError):
        raise unsafe
    return entry


def _require_inside(path: Path, archive_root: Path) -> None:
    """Refuse a README or schema file that resolves outside the archive."""
    if not _within(path, archive_root):
        raise ValueError(
            "unsafe archive file path (must stay inside the archive): "
            f"{path.name!r} in {path.parent.name!r}"
        )


def _is_media_asset_path(rel: Any) -> bool:
    """True if ``rel`` is a canonical POSIX path naming a file under ``media/``.

    A structural check on the raw string, before any filesystem access: no
    backslash or NUL, and every component is a plain name (no empty, ``.`` or
    ``..`` component, so ``media/../x``, ``media//x`` and ``./media/x`` are
    refused). It must also name at least one file below ``media/``.
    """
    try:
        parts = safe_relpath(rel).parts
    except ValueError:
        return False
    return len(parts) >= 2 and parts[0] == _MEDIA_DIRNAME


def _contents_entries(frontmatter: Dict[str, Any], readme_path: Path) -> List[Any]:
    """The ``contents`` list of a README's frontmatter.

    Absent or null is an empty list; anything else that is not a list (a
    number, a mapping, a bare string) is refused rather than iterated.
    """
    contents = frontmatter.get("contents")
    if contents is None:
        return []
    if not isinstance(contents, list):
        raise ValueError(
            f"README contents must be a list, not {type(contents).__name__}: "
            f"{readme_path}"
        )
    return contents


# Internal call sites keep the old name; the rule itself lives in archive.py.
_validate_collection_name = validate_collection_name


def _allow_all(*_args: Any) -> int:
    """An authorizer that permits every action: equivalent to having none."""
    return sqlite3.SQLITE_OK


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

        Replaces any existing records in the same collection.
        Returns the number of records imported.
        """
        path = Path(path)
        if collection is None:
            collection = path.stem
        _validate_collection_name(collection)

        # Replace semantics: clear existing records for this collection
        self.conn.execute(
            "DELETE FROM records WHERE collection = ?", (collection,)
        )

        count = 0
        for record in parse_jsonl(path):
            ts_norm, ts_orig = normalize_timestamp(record.timestamp)
            self.conn.execute(
                "INSERT INTO records (collection, mimetype, uri, content, timestamp, timestamp_original, metadata) VALUES (?, ?, ?, ?, ?, ?, ?)",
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
            count += 1
        self.conn.commit()

        # Pre-compute schema (preserve existing descriptions)
        schema = discover_schema(path)
        existing_desc = self._load_schema_descriptions(collection)
        for key, entry in schema.items():
            if key in existing_desc:
                entry.description = existing_desc[key]
        self._save_schema_entries(collection, schema)

        return count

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
        rows from scratch, and preserves existing curated descriptions.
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
        existing_desc = self._load_schema_descriptions(collection)
        for key, entry in schema.items():
            if key in existing_desc:
                entry.description = existing_desc[key]
        self._save_schema_entries(collection, schema)

    def _load_schema_descriptions(self, collection: str) -> Dict[str, str]:
        """Load existing schema descriptions for a collection."""
        return {
            key: entry.description
            for key, entry in self._load_schema_entries(collection).items()
            if entry.description is not None
        }

    def _load_schema_entries(self, collection: str) -> Dict[str, SchemaEntry]:
        """Load the stored ``_schema`` rows for a collection, in stored order.

        The one reader of ``_schema``. A database without the table yields
        ``{}``; one from before the ``example`` column (opened read-only, so
        never migrated) reads ``example`` as NULL.
        """
        if not self._has_column("_schema", "key_path"):
            return {}
        example_col = "example" if self._has_column("_schema", "example") else "NULL"
        rows = self.conn.execute(
            "SELECT key_path, type, count, sample_values, description, "
            f"{example_col} FROM _schema WHERE collection = ? ORDER BY rowid",
            (collection,),
        ).fetchall()
        return {
            row[0]: SchemaEntry(
                type=row[1],
                count=row[2],
                values=json.loads(row[3]) if row[3] is not None else None,
                example=json.loads(row[5]) if row[5] is not None else None,
                description=row[4],
            )
            for row in rows
        }

    def _save_schema_entries(
        self, collection: str, entries: Dict[str, SchemaEntry]
    ) -> None:
        """Replace _schema rows for a collection with the given entries."""
        self.conn.execute(
            "DELETE FROM _schema WHERE collection = ?", (collection,)
        )
        for key, entry in entries.items():
            self.conn.execute(
                "INSERT INTO _schema (collection, key_path, type, count, "
                "sample_values, description, example) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    collection,
                    key,
                    entry.type,
                    entry.count,
                    json.dumps(entry.values) if entry.values is not None else None,
                    entry.description,
                    json.dumps(entry.example) if entry.example is not None else None,
                ),
            )
        self.conn.commit()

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
            result = {
                "collection": collection,
                "record_count": record_count,
                "metadata_keys": {},
            }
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
        """Update _schema rows with curated descriptions and values.

        Keys in curated but not in data are added with count=0.
        """
        existing = self._load_schema_entries(collection)
        merged = merge_schema(existing, curated_keys)
        self._save_schema_entries(collection, merged)

    def _store_readme_metadata(self, readme: "Readme") -> None:
        """Store README frontmatter and body in _metadata KV table."""
        upsert = "INSERT OR REPLACE INTO _metadata (key, value) VALUES (?, ?)"
        if readme.frontmatter:
            self.conn.execute(
                upsert,
                ("readme_frontmatter", yaml.dump(
                    readme.frontmatter,
                    default_flow_style=False,
                    allow_unicode=True,
                    sort_keys=False,
                )),
            )
        if readme.body:
            self.conn.execute(upsert, ("readme_body", readme.body))
        self.conn.commit()

    def _load_readme_metadata(self) -> Optional["Readme"]:
        """Load README data from _metadata table. Returns Readme or None."""
        from .readme import Readme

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

        frontmatter = {}
        if "readme_frontmatter" in meta:
            try:
                fm = yaml.safe_load(meta["readme_frontmatter"])
            except yaml.YAMLError as e:
                raise ValueError(
                    f"invalid YAML in the README frontmatter stored in "
                    f"{self.path}: {e}"
                ) from None
            if isinstance(fm, dict):
                frontmatter = fm

        return Readme(
            frontmatter=frontmatter,
            body=meta.get("readme_body", ""),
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
        nested: bool = False,
        since: Optional[str] = None,
        until: Optional[str] = None,
    ) -> None:
        """Export database to JSONL files + README.md + schema.yaml.

        Args:
            output_dir: Directory to write exported files.
            nested: Create a subdirectory per collection with its own README
                and schema.yaml.
            since: Include records with timestamp >= this ISO 8601 date.
            until: Include records through this ISO 8601 date.
        """
        from . import __version__
        from .readme import Readme, save_readme
        from .render import render_schema_detail, render_schema_summary, inject_schema_block
        from .schema import CollectionSchema, save_schema_yaml
        from .timefilter import build_time_filter

        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        time_clause, time_params = build_time_filter(since, until)

        schemas = {}
        contents = []

        # Get stored README for collection ordering and descriptions
        stored_readme = self._load_readme_metadata()
        stored_contents_map = {}
        stored_order = []
        if stored_readme:
            # A null contents imports as empty, so it can be stored that way.
            for item in stored_readme.frontmatter.get("contents") or []:
                if isinstance(item, dict) and "path" in item:
                    stored_contents_map[item["path"]] = item
                    # Extract collection name from stored path (strip .jsonl or trailing /)
                    p = item["path"]
                    if p.endswith(".jsonl"):
                        stored_order.append(p[:-6])
                    elif p.endswith("/"):
                        stored_order.append(p[:-1])

        for row in self.conn.execute(
            "SELECT DISTINCT collection FROM records"
        ):
            coll_name = row[0]
            _validate_collection_name(coll_name)

            if nested:
                coll_dir = output_dir / coll_name
                coll_dir.mkdir(parents=True, exist_ok=True)
                jsonl_path = coll_dir / f"{coll_name}.jsonl"
            else:
                jsonl_path = output_dir / f"{coll_name}.jsonl"

            # Emit the original (pre-normalization) timestamp so the
            # directory form is lossless, while the WHERE clause still filters
            # on the normalized UTC `timestamp`. Pre-migration databases
            # without the column fall back to `timestamp`.
            ts_expr = (
                "COALESCE(timestamp_original, timestamp)"
                if self._has_column("records", "timestamp_original")
                else "timestamp"
            )
            base_sql = (
                f"SELECT mimetype, uri, content, {ts_expr}, metadata "
                "FROM records WHERE collection = ?"
            )
            params: list = [coll_name]
            if time_clause:
                base_sql += f" AND {time_clause}"
                params.extend(time_params)
            base_sql += " ORDER BY id"

            count = 0
            with open(jsonl_path, "w", encoding="utf-8") as f:
                for rec_row in self.conn.execute(base_sql, params):
                    record = Record(
                        mimetype=rec_row[0],
                        uri=rec_row[1],
                        content=rec_row[2],
                        timestamp=rec_row[3],
                        metadata=json.loads(rec_row[4])
                        if rec_row[4]
                        else None,
                    )
                    f.write(record.to_json() + "\n")
                    count += 1

            # Skip empty collections after filtering
            if count == 0:
                jsonl_path.unlink()
                if nested:
                    try:
                        coll_dir.rmdir()
                    except OSError:
                        pass
                continue

            # Build collection schema
            if since or until:
                # Two-pass: recompute schema from the filtered JSONL
                auto_schema = discover_schema(jsonl_path)
                descs = self._load_schema_descriptions(coll_name)
                for key, entry in auto_schema.items():
                    if key in descs:
                        entry.description = descs[key]
                metadata_keys_dict = auto_schema
            else:
                # Existing behavior: read from _schema table
                metadata_keys_dict = self._load_schema_entries(coll_name)
            coll_schema = CollectionSchema(
                record_count=count,
                metadata_keys=metadata_keys_dict,
            )
            schemas[coll_name] = coll_schema

            if nested:
                # Write per-collection schema.yaml
                save_schema_yaml({coll_name: coll_schema}, coll_dir / "schema.yaml")

                # Write per-collection README
                coll_readme = Readme(
                    frontmatter={
                        "name": coll_name,
                        "record_count": count,
                        "generator": f"arkiv v{__version__}",
                        "arkiv_format": "0.2",
                        "contents": [{"path": f"{coll_name}.jsonl"}],
                    },
                )
                detail_block = render_schema_detail(
                    coll_schema, heading="## Metadata Keys"
                )
                coll_readme.body = inject_schema_block("", detail_block)
                save_readme(coll_readme, coll_dir / "README.md")

                contents.append({"path": f"{coll_name}/"})
            else:
                contents.append({"path": f"{coll_name}.jsonl"})

        # Apply collection ordering from stored README
        if stored_order:
            def _sort_key(item):
                name = _collection_name_from_path(item["path"])
                if name in stored_order:
                    return (0, stored_order.index(name))
                return (1, name)
            contents.sort(key=_sort_key)

        # Restore README metadata from _metadata table
        readme = stored_readme if stored_readme else Readme()

        # Ensure contents list in frontmatter reflects actual collections
        # Preserve existing descriptions from stored frontmatter
        updated_contents = []
        for item in contents:
            # Look up stored description using both flat and nested path forms
            coll_name = _collection_name_from_path(item["path"])
            stored = stored_contents_map.get(f"{coll_name}.jsonl", {})
            if not stored.get("description"):
                stored = stored_contents_map.get(f"{coll_name}/", {})
            entry = {"path": item["path"]}
            if "description" in stored:
                entry["description"] = stored["description"]
            updated_contents.append(entry)

        readme.frontmatter["contents"] = updated_contents
        readme.frontmatter["arkiv_format"] = "0.2"
        # Stamp the tool/version and the most-recent-export time (SPEC 1.3),
        # so a fresh export is self-describing even when the database carried
        # no stored README frontmatter.
        from datetime import datetime, timezone

        readme.frontmatter["generator"] = f"arkiv v{__version__}"
        readme.frontmatter["datetime"] = datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

        summary = render_schema_summary(schemas, heading="## Collections")
        readme.body = inject_schema_block(readme.body, summary)

        save_readme(readme, output_dir / "README.md")

        # Write schema.yaml
        save_schema_yaml(schemas, output_dir / "schema.yaml")

        # Reconstruct binary assets (media/) from the _assets table. Assets
        # are not timestamped, so a temporal slice still writes all of them
        # rather than risk leaving a referenced resource dangling.
        self._export_assets(output_dir)

    def _export_assets(self, output_dir: Path) -> None:
        """Write every row of _assets back to ``output_dir/<path>``.

        Each path must be a canonical path under ``media/`` (see
        ``_is_media_asset_path``), and its resolved location must stay inside
        the resolved ``media/`` directory. This defends against a crafted
        database whose asset rows name files elsewhere in the archive or
        escape it. Databases created before the _assets table existed simply
        have nothing to write.
        """
        try:
            rows = self.conn.execute("SELECT path, content FROM _assets").fetchall()
        except sqlite3.OperationalError:
            return  # pre-_assets database: no assets to reconstruct

        media_root = output_dir.resolve() / _MEDIA_DIRNAME
        for row in rows:
            rel, content = row[0], row[1]
            if not _is_media_asset_path(rel):
                raise ValueError(
                    f"unsafe asset path (outside {_MEDIA_DIRNAME}/): {rel!r}"
                )
            dest = output_dir / rel
            if not _within(dest, media_root):
                raise ValueError(
                    f"unsafe asset path (escapes {_MEDIA_DIRNAME}/): {rel!r}"
                )
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content if content is not None else b"")
            except OSError as e:
                # Rows like media/a and media/a/b cannot both be written.
                raise ValueError(f"cannot write asset {rel!r}: {e}") from None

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
        prefix = _MEDIA_DIRNAME + "/"
        for rel, path in iter_source_files(source_dir):
            if rel.startswith(prefix):
                self.conn.execute(
                    "INSERT OR REPLACE INTO _assets (path, content) VALUES (?, ?)",
                    (rel, path.read_bytes()),
                )
                count += 1
        self.conn.commit()
        return count

    def import_directory(self, source_dir: Union[str, Path]) -> int:
        """Import a whole archive directory into this database.

        Uses ``README.md`` when the directory has one. Otherwise every
        root-level ``*.jsonl`` source file is imported as its own collection,
        in sorted order, followed by the ``media/`` subtree. Raises
        ``ValueError`` when the directory has neither. Returns the number of
        records imported.
        """
        source_dir = Path(source_dir)
        readme = source_dir / "README.md"
        if readme.is_file():
            return self.import_readme(readme)
        jsonls = sorted(
            (rel, path)
            for rel, path in iter_source_files(source_dir)
            if "/" not in rel and rel.endswith(".jsonl")
        )
        if not jsonls:
            raise ValueError(
                f"Directory has no README.md and no .jsonl files: {source_dir}"
            )
        count = sum(self.import_jsonl(path) for _rel, path in jsonls)
        self.import_assets(source_dir)
        return count

    def import_readme(self, readme_path: Union[str, Path]) -> int:
        """Import all collections described in a README.md.

        1. Parse README.md frontmatter → store in _metadata
        2. For each contents entry, import the JSONL file
        3. If sibling schema.yaml exists, merge curated schema
        4. Slurp the media/ subtree into _assets

        Returns total records imported.
        """
        from .readme import parse_readme
        from .schema import load_schema_yaml

        readme_path = Path(readme_path)
        # The README itself can be a symlink to a host file; its text would
        # land in _metadata and travel on in every export.
        _require_inside(readme_path, readme_path.parent)
        readme = parse_readme(readme_path)
        base_dir = readme_path.parent

        # Store README metadata
        self._store_readme_metadata(readme)

        # Track which collection each source path claims, so two contents
        # entries that resolve to the same collection name raise instead of
        # silently destroying the first via import_jsonl's replace semantics.
        # A fresh map per top-level import keeps legitimate re-imports (the
        # same archive converted twice) idempotent rather than self-colliding.
        seen: Dict[str, Path] = {}

        total = 0
        for item in _contents_entries(readme.frontmatter, readme_path):
            if not isinstance(item, dict) or "path" not in item:
                continue
            entry_path = _resolve_contents_entry(base_dir, base_dir, item["path"])
            if entry_path.is_dir():
                sub_readme = entry_path / "README.md"
                if sub_readme.is_file():
                    _require_inside(sub_readme, base_dir)
                    total += self._import_nested_readme(sub_readme, seen, base_dir)
            elif entry_path.suffix == ".jsonl" and entry_path.exists():
                total += self._import_collection_checked(entry_path, seen, base_dir)

        # Merge curated schema if schema.yaml exists
        schema_yaml_path = base_dir / "schema.yaml"
        if schema_yaml_path.is_file():
            _require_inside(schema_yaml_path, base_dir)
            curated = load_schema_yaml(schema_yaml_path)
            for coll_name, coll_schema in curated.items():
                self.merge_curated_schema(coll_name, coll_schema.metadata_keys)

        # Carry binary assets (media/) into the database form.
        self.import_assets(base_dir)

        return total

    def _import_collection_checked(
        self,
        entry_path: Path,
        seen: Dict[str, Path],
        archive_root: Path,
    ) -> int:
        """Import one JSONL collection, raising on a name collision.

        Collection identity is the filename stem (SPEC 1.2), so two contents
        entries at different paths can resolve to the same collection. Because
        import_jsonl uses replace semantics, importing the second would
        silently delete the first. Detect that here and raise a clear error
        naming both sources (relative to the archive root) so the user can
        rename one.
        """
        name = entry_path.stem
        resolved = entry_path.resolve()
        if name in seen and seen[name] != resolved:

            def _rel(p: Path) -> Path:
                try:
                    return p.relative_to(archive_root.resolve())
                except ValueError:
                    return p

            raise ValueError(
                f"collection name collision: {name!r}\n"
                f"  {_rel(seen[name])}  and  {_rel(resolved)}\n"
                f"  both map to collection {name!r}. Rename one so each "
                f"collection is unique within the archive."
            )
        seen[name] = resolved
        return self.import_jsonl(entry_path, collection=name)

    def _import_nested_readme(
        self,
        readme_path: Union[str, Path],
        seen: Dict[str, Path],
        archive_root: Path,
    ) -> int:
        """Import contents of a nested README without storing its metadata."""
        from .readme import parse_readme
        from .schema import load_schema_yaml

        readme_path = Path(readme_path)
        sub_readme = parse_readme(readme_path)
        base_dir = readme_path.parent
        total = 0

        for item in _contents_entries(sub_readme.frontmatter, readme_path):
            if not isinstance(item, dict) or "path" not in item:
                continue
            entry_path = _resolve_contents_entry(base_dir, archive_root, item["path"])
            if entry_path.suffix == ".jsonl" and entry_path.exists():
                total += self._import_collection_checked(entry_path, seen, archive_root)

        # Merge per-collection schema.yaml if present
        schema_yaml_path = base_dir / "schema.yaml"
        if schema_yaml_path.is_file():
            _require_inside(schema_yaml_path, archive_root)
            curated = load_schema_yaml(schema_yaml_path)
            for coll_name, coll_schema in curated.items():
                self.merge_curated_schema(coll_name, coll_schema.metadata_keys)

        return total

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
    """Build ``output`` from scratch from a directory or a ``README.md``.

    The database is populated in a dot-prefixed temp file beside ``output``
    (so no source walk or fingerprint ever sees it) and atomically moved over
    ``output`` only once the import succeeded. A failed build leaves any
    previous ``output`` untouched and no temp file behind. Because nothing
    from the old database survives, collections, README text and schema
    descriptions removed from the directory are gone from the result too.
    Refuses (via :func:`refuse_unexported_writes`) to replace a database
    holding unexported writes. With ``fingerprint``, records the source
    directory's fingerprint so ``arkiv status`` can detect later drift.
    The result keeps the mode of the database it replaces; a new database
    follows the umask, as sqlite itself would create it. When ``output`` is
    a symlink, its target is replaced and the link is left in place. The
    temp and replace step is :func:`arkiv.bundle._atomic_replace`, the
    policy bundle writes share.

    Returns the number of records imported.
    """
    source = Path(source)
    output = Path(output)
    refuse_unexported_writes(output)
    with _atomic_replace(output, ".db") as tmp:
        db = Database(tmp)
        try:
            if source.is_dir():
                directory = source
                count = db.import_directory(source)
            else:
                directory = source.parent
                count = db.import_readme(source)
            if fingerprint:
                db.store_source_fingerprint(directory)
        finally:
            db.close()
    return count
