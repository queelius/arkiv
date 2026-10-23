"""arkiv CLI."""

import argparse
import codecs
import json
import sqlite3
import sys
from pathlib import Path
from typing import Optional

from . import __version__


_DB_EXTENSIONS = {".db", ".sqlite", ".sqlite3"}


def _is_db_path(path: Path) -> bool:
    """A path points at a database form if its extension says so."""
    return path.suffix.lower() in _DB_EXTENSIONS


def _source_changed_since(source, db_path) -> bool:
    """True if the source set no longer matches what the cached db was built
    from: the stored stat signature is missing or differs from the current
    one. Catches edits, deletions, renames and replacements with an older
    mtime. No file is read, so it is cheap enough for every query.
    """
    from .database import Database, _source_signature

    try:
        db = Database(db_path, read_only=True)
    except (OSError, sqlite3.Error):
        return True
    try:
        stored = db.get_metadata_value("source_signature")
    except sqlite3.Error:
        return True
    finally:
        db.close()
    return stored is None or stored != _source_signature(source)


def cmd_convert(args):
    """Convert between the two arkiv archive forms.

    Direction is auto-detected from the input:
      - ``.db`` / ``.sqlite`` / ``.sqlite3``   → produce a directory
      - directory, ``.jsonl``, ``.md``, bundle → produce a database

    Output is optional:
      - input directory, no output  → writes ``arkiv.db`` inside it
      - input .db, no output        → writes directory at ``./exported/``

    Output may be a bundle (``.zip`` / ``.tar.gz`` / ``.tgz``) when
    producing a directory; ``export`` writes it directly.

    Flags ``--nested`` / ``--flat`` / ``--since`` / ``--until`` apply only
    when producing a directory. With neither ``--nested`` nor ``--flat``,
    each collection goes back to its stored path.
    """
    import tempfile

    from .bundle import is_bundle, unpack_bundle
    from .database import Database, build_database, refuse_unexported_writes

    input_path = Path(args.input)

    # --nested and --flat force a layout (mutually exclusive); neither keeps
    # each collection's stored path.
    nested: Optional[bool] = None
    if getattr(args, "nested", False):
        nested = True
    elif getattr(args, "flat", False):
        nested = False
    since = getattr(args, "since", None)
    until = getattr(args, "until", None)

    # DB → directory
    if _is_db_path(input_path):
        if not input_path.exists():
            raise FileNotFoundError(f"Database not found: {input_path}")
        output = Path(args.output) if args.output else Path("./exported")

        db = Database(input_path, read_only=True)
        try:
            db.export(output, nested=nested, since=since, until=until)
        finally:
            db.close()
        if is_bundle(output):
            print(f"Converted {input_path.name} → {output}")
            return
        if not (since or until):
            # A full export means every write now exists in a directory form,
            # so a later rebuild loses nothing: record that directory and
            # reset the unexported-writes counter.
            import sqlite3

            try:
                db = Database(input_path)
                try:
                    db.store_source_fingerprint(output)
                finally:
                    db.close()
            except (sqlite3.OperationalError, PermissionError):
                # A read-only (or locked) source: the export itself is done,
                # only the bookkeeping failed, so warn instead of failing.
                print(
                    f"Warning: exported, but could not record the export in "
                    f"{input_path}; the unexported-writes guard stays set",
                    file=sys.stderr,
                )
        print(f"Converted {input_path.name} → {output}")
        return

    # Directory / JSONL / README / bundle → DB
    if nested is not None or since or until:
        raise ValueError(
            "--nested, --flat, --since, --until apply only when producing a "
            "directory (converting a database to directory form). They "
            "cannot be used when converting into a database."
        )

    # Decide output path
    if args.output:
        output = Path(args.output)
        if not _is_db_path(output):
            raise ValueError(
                f"When converting into a database, output must be a "
                f"database path (.db/.sqlite/.sqlite3), got: {output}"
            )
    elif input_path.is_dir():
        output = input_path / "arkiv.db"
    else:
        raise ValueError(
            "Output path is required when converting a file (JSONL, "
            "README.md, or bundle) into a database. Usage: "
            "arkiv convert INPUT OUTPUT.db"
        )

    # Bundle input: unpack to tempdir, import from there
    if is_bundle(input_path):
        with tempfile.TemporaryDirectory(prefix="arkiv-unpack-") as tmp:
            unpack_bundle(input_path, Path(tmp))
            count = build_database(Path(tmp), output, fingerprint=False)
        print(f"Converted {input_path.name} → {output} ({count} records)")
        return

    # Directory input
    if input_path.is_dir():
        # Record a fingerprint so `arkiv status` can detect later drift.
        count = build_database(input_path, output, fingerprint=True)
        print(f"Converted {input_path} → {output} ({count} records)")
        return

    # Single file: README.md or JSONL
    if input_path.suffix == ".md":
        count = build_database(input_path, output, fingerprint=False)
        print(f"Converted {input_path.name} → {output} ({count} records)")
        return

    # Treat as JSONL: replaces only its own collection in the database.
    refuse_unexported_writes(output)
    db = Database(output)
    try:
        count = db.import_jsonl(input_path)
    finally:
        db.close()
    print(f"Converted {input_path.name} → {output} ({count} records)")



def cmd_schema(args):
    """Show schema from a JSONL file or SQLite database."""
    input_path = Path(args.input)

    if _is_db_path(input_path):
        from .database import Database

        db = Database(input_path, read_only=True)
        output = db.get_schema()
        db.close()
    else:
        from .schema import discover_schema

        schema = discover_schema(input_path)
        output = {key: entry.to_dict() for key, entry in schema.items()}

    print(json.dumps(output, indent=2))


def _resolve_db(path_str, writable=False):
    """Resolve a path to a Database.

    - ``.db``         → open directly
    - directory       → auto-create ``arkiv.db`` by importing README.md or
      any ``*.jsonl`` found inside
    - ``.jsonl``      → auto-create sibling ``.db`` importing from the file

    Bundles (``.zip`` / ``.tar.gz`` / ``.tgz``) are NOT auto-extracted.
    Bundles are transport containers; to operate on them, unpack first via
    ``arkiv convert bundle.zip ./archive/`` (or ``arkiv convert bundle.zip
    archive.db`` to go straight to a database).
    """
    from .bundle import is_bundle
    from .database import Database, build_database

    path = Path(path_str)

    if is_bundle(path):
        raise ValueError(
            f"{path.name} is a packed bundle, not a working archive.\n"
            f"Bundles are transport containers. To work with the contents, unpack first:\n"
            f"  arkiv convert {path.name} archive.db\n"
            f"Then query archive.db, or convert to a directory and work with that."
        )

    if path.is_dir():
        db_path = path / "arkiv.db"
        if not db_path.exists() or _source_changed_since(path, db_path):
            # Missing, or the authoritative directory changed since this cache
            # was built: rebuild so reads never return stale records.
            # build_database refuses to destroy unexported --writable writes.
            build_database(path, db_path, fingerprint=True)
        return Database(db_path, read_only=not writable)
    elif path.suffix == ".jsonl":
        db_path = path.with_suffix(".db")
        if not db_path.exists() or _source_changed_since(path, db_path):
            build_database(path, db_path, fingerprint=False)
        return Database(db_path, read_only=not writable)
    else:
        return Database(path, read_only=not writable)


def cmd_query(args):
    """Run a SQL query against the database."""
    db = _resolve_db(args.db)
    results = db.query(args.sql)
    db.close()
    print(json.dumps(results, indent=2, default=str))


def _status_text(st) -> str:
    """Human-readable summary line from a sync_status() dict."""
    n = st["unexported_writes"]
    if not st["has_fingerprint"]:
        return (
            "unknown (no recorded source fingerprint; run "
            "`arkiv convert` on the directory to record one)"
        )
    if st["directory_changed"] and n:
        return (
            f"diverged (directory modified AND {n} database write(s) "
            "not yet exported)"
        )
    if st["directory_changed"]:
        return (
            "directory modified since last convert (the directory form is "
            "authoritative; run `arkiv convert <dir>` to rebuild the database)"
        )
    if n:
        return (
            f"{n} database record(s) written since last convert, not yet "
            "exported (run `arkiv convert <db> <dir>` to write them back)"
        )
    return "in sync"


def cmd_status(args):
    """Report whether a directory and its arkiv.db are in sync."""
    from .database import Database

    input_path = Path(args.input)

    if _is_db_path(input_path):
        if not input_path.exists():
            raise FileNotFoundError(f"Database not found: {input_path}")
        db = Database(input_path, read_only=True)
        writes = db.get_unexported_writes()
        has_fp = db.get_metadata_value("source_fingerprint") is not None
        db.close()
        out = {
            "database": str(input_path),
            "source": None,
            "directory_changed": None,
            "unexported_writes": writes,
            "in_sync": None,
            "status": (
                f"{writes} database record(s) written since last convert"
                if writes
                else "no writes since last convert (source directory "
                "unknown; cannot verify directory drift)"
            ),
        }
        print(json.dumps(out, indent=2))
        return

    if not input_path.is_dir():
        raise ValueError(
            f"status expects a directory or a database path, got: {input_path}"
        )

    db_path = input_path / "arkiv.db"
    if not db_path.exists():
        out = {
            "database": None,
            "source": str(input_path),
            "in_sync": None,
            "status": "no database (run `arkiv convert <dir>` to create one)",
        }
        print(json.dumps(out, indent=2))
        return

    db = Database(db_path, read_only=True)
    st = db.sync_status(input_path)
    db.close()
    out = {
        "database": str(db_path),
        "source": str(input_path),
        "directory_changed": st["directory_changed"],
        "unexported_writes": st["unexported_writes"],
        "in_sync": st["in_sync"],
        "status": _status_text(st),
    }
    print(json.dumps(out, indent=2))


def cmd_info(args):
    """Print info about a JSONL file or SQLite database."""
    input_path = Path(args.input)

    if _is_db_path(input_path):
        from .database import Database

        db = Database(input_path, read_only=True)
        info = db.get_info()
        db.close()
    else:
        from .record import parse_jsonl
        from .schema import discover_schema

        collection = input_path.stem
        records = list(parse_jsonl(input_path))
        schema = discover_schema(input_path)
        metadata_keys = {key: entry.to_dict() for key, entry in schema.items()}

        coll_info = {"record_count": len(records)}
        if metadata_keys:
            coll_info["metadata_keys"] = metadata_keys

        info = {
            "total_records": len(records),
            "collections": {collection: coll_info},
        }

    print(json.dumps(info, indent=2))


def _require_jsonl(path, suggestion):
    """Check that path is a JSONL file, not a database."""
    p = Path(path)
    if _is_db_path(p):
        print(
            f"Error: {p.name} is a SQLite database, not a JSONL file.\n"
            f"Try: arkiv {suggestion} {p.name}",
            file=sys.stderr,
        )
        sys.exit(1)


def cmd_detect(args):
    """Check if a JSONL file is valid arkiv format."""
    from .record import KNOWN_FIELDS

    input_path = Path(args.input)
    _require_jsonl(input_path, "info")
    field_suggestions = {
        "url": "uri", "link": "uri", "href": "uri",
        "type": "mimetype", "mime": "mimetype",
    }

    total = 0
    errors = 0
    fields_used = set()
    unknown_fields = set()
    metadata_keys = set()
    collisions = set()
    warnings = []

    # utf-8-sig: a leading byte order mark is not part of the first record.
    with open(input_path, encoding="utf-8-sig") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                warnings.append(f"Line {lineno}: invalid JSON")
                errors += 1
                continue
            if not isinstance(obj, dict):
                warnings.append(f"Line {lineno}: not a JSON object")
                errors += 1
                continue

            total += 1
            md = obj.get("metadata")
            md_keys = set(md.keys()) if isinstance(md, dict) else set()
            for key in obj:
                if key in KNOWN_FIELDS:
                    fields_used.add(key)
                else:
                    unknown_fields.add(key)
                    if key in md_keys:
                        collisions.add(key)
            metadata_keys.update(md_keys)

    for field in sorted(unknown_fields):
        suggestion = field_suggestions.get(field)
        if suggestion:
            warnings.append(
                f"Unknown field '{field}' — did you mean '{suggestion}'?"
            )
        else:
            warnings.append(
                f"Unknown field '{field}' (will be merged into metadata on import)"
            )

    for field in sorted(collisions):
        warnings.append(
            f"Top-level field '{field}' collides with metadata.{field}; "
            f"the metadata value is kept on import (the top-level value is "
            f"dropped)"
        )

    # Schema validation: check sibling schema.yaml if present
    schema_checks = []
    schema_yaml_path = input_path.parent / "schema.yaml"
    if schema_yaml_path.is_file():
        from .schema import discover_schema, load_schema_yaml, value_key

        curated = load_schema_yaml(schema_yaml_path)
        collection = input_path.stem
        if collection in curated:
            coll_schema = curated[collection]
            curated_key_names = set(coll_schema.metadata_keys.keys())

            # Keys in schema.yaml but not in data
            for key in sorted(curated_key_names - metadata_keys):
                warnings.append(
                    f"Schema key '{key}' not found in data"
                )

            # Keys in data but not in schema.yaml
            for key in sorted(metadata_keys - curated_key_names):
                schema_checks.append(
                    f"Undocumented key '{key}' (in data but not schema.yaml)"
                )

            # Type and value mismatches
            auto_schema = discover_schema(input_path)
            for key in sorted(curated_key_names & metadata_keys):
                curated_entry = coll_schema.metadata_keys[key]
                if key in auto_schema and auto_schema[key].type != curated_entry.type:
                    warnings.append(
                        f"Type mismatch for '{key}': schema says {curated_entry.type}, data has {auto_schema[key].type}"
                    )

                if curated_entry.values and key in auto_schema and auto_schema[key].values:
                    missing_vals = set(map(value_key, curated_entry.values)) - set(
                        map(value_key, auto_schema[key].values)
                    )
                    if missing_vals:
                        schema_checks.append(
                            f"Curated values for '{key}' not in data: {sorted(missing_vals)}"
                        )

    result = {
        "valid_jsonl": errors == 0,
        "total_records": total,
        "collection": input_path.stem,
        "fields_used": sorted(fields_used),
        "unknown_fields": sorted(unknown_fields),
        "metadata_keys": sorted(metadata_keys),
        "warnings": warnings,
    }
    if schema_checks:
        result["schema_info"] = schema_checks
    print(json.dumps(result, indent=2))

    if args.strict and warnings:
        sys.exit(1)


def cmd_fix(args):
    """Fix known field misspellings in a JSONL file."""
    input_path = Path(args.input)
    _require_jsonl(input_path, "info")
    fix_map = {"url": "uri", "link": "uri", "href": "uri"}

    raw = input_path.read_bytes()
    # A leading byte order mark is not part of the first record; keep it in
    # the rewritten file, which is otherwise changed only where fixed.
    encoding = "utf-8-sig" if raw.startswith(codecs.BOM_UTF8) else "utf-8"
    lines = raw.decode(encoding).splitlines(keepends=True)
    fixed_count = 0
    out_lines = []

    for line in lines:
        stripped = line.strip()
        if not stripped:
            out_lines.append(line)
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            out_lines.append(line)
            continue
        if not isinstance(obj, dict):
            out_lines.append(line)
            continue

        changed = False
        for unknown_field, target_field in fix_map.items():
            if unknown_field in obj and target_field not in obj:
                obj[target_field] = obj[unknown_field]
                changed = True
                fixed_count += 1

        if changed:
            out_lines.append(json.dumps(obj, ensure_ascii=False) + "\n")
        else:
            out_lines.append(line)

    input_path.write_text("".join(out_lines), encoding=encoding)
    print(json.dumps({"fixed": fixed_count, "file": str(input_path)}, indent=2))


def cmd_mcp(args):
    """Start the MCP server."""
    from .server import run_mcp_server

    writable = getattr(args, 'writable', False)
    db = _resolve_db(args.db, writable=writable)
    run_mcp_server(db_path=str(db.path), writable=writable)
    db.close()


def main():
    parser = argparse.ArgumentParser(
        prog="arkiv",
        description="Universal personal data format. JSONL in, SQL out, MCP to LLMs.",
    )
    parser.add_argument(
        "--version", action="version", version=f"arkiv {__version__}"
    )

    subparsers = parser.add_subparsers(dest="command")

    # convert
    p_convert = subparsers.add_parser(
        "convert",
        help=(
            "Convert between arkiv forms. Direction is auto-detected: "
            ".db input produces a directory (or bundle); any other input "
            "produces a database."
        ),
    )
    p_convert.add_argument(
        "input",
        help=(
            "Input path: directory, .jsonl, README.md, "
            ".db/.sqlite/.sqlite3, or .zip/.tar.gz/.tgz bundle"
        ),
    )
    p_convert.add_argument(
        "output",
        nargs="?",
        help=(
            "Output path. Defaults: input dir → INPUT/arkiv.db; "
            "input .db → ./exported/"
        ),
    )
    layout = p_convert.add_mutually_exclusive_group()
    layout.add_argument(
        "--nested",
        action="store_true",
        help="When producing a directory: one subdirectory per collection",
    )
    layout.add_argument(
        "--flat",
        action="store_true",
        help=(
            "When producing a directory: every collection at the root "
            "(default: each collection at its stored path)"
        ),
    )
    p_convert.add_argument(
        "--since",
        help="When producing a directory: include records from this ISO 8601 date",
    )
    p_convert.add_argument(
        "--until",
        help="When producing a directory: include records through this ISO 8601 date",
    )
    p_convert.set_defaults(func=cmd_convert)

    # schema
    p_schema = subparsers.add_parser(
        "schema", help="Show schema from JSONL file or database"
    )
    p_schema.add_argument("input", help="JSONL file or SQLite database")
    p_schema.set_defaults(func=cmd_schema)

    # query
    p_query = subparsers.add_parser("query", help="Run SQL query")
    p_query.add_argument(
        "db",
        help="Database, archive directory, or .jsonl file "
        "(directories/JSONL auto-create arkiv.db on demand)",
    )
    p_query.add_argument("sql", help="SQL query")
    p_query.set_defaults(func=cmd_query)

    # info
    p_info = subparsers.add_parser(
        "info", help="Show info about JSONL file or database"
    )
    p_info.add_argument("input", help="JSONL file or SQLite database")
    p_info.set_defaults(func=cmd_info)

    # status
    p_status = subparsers.add_parser(
        "status",
        help="Report whether a directory and its arkiv.db are in sync",
    )
    p_status.add_argument(
        "input", help="Archive directory (checks its arkiv.db) or a .db path"
    )
    p_status.set_defaults(func=cmd_status)

    # detect
    p_detect = subparsers.add_parser(
        "detect", help="Check if a JSONL file is valid arkiv format"
    )
    p_detect.add_argument("input", help="JSONL file to check")
    p_detect.add_argument(
        "--strict", action="store_true", help="Exit 1 if any warnings"
    )
    p_detect.set_defaults(func=cmd_detect)

    # fix
    p_fix = subparsers.add_parser(
        "fix", help="Fix known field misspellings in JSONL (e.g. url -> uri)"
    )
    p_fix.add_argument("input", help="JSONL file to fix")
    p_fix.set_defaults(func=cmd_fix)

    # mcp
    p_mcp = subparsers.add_parser("mcp", help="Start MCP server")
    p_mcp.add_argument(
        "db",
        help="Database, archive directory, or .jsonl file "
        "(directories/JSONL auto-create arkiv.db on demand)",
    )
    p_mcp.add_argument("--writable", action="store_true",
                        help="Enable write_record tool (default: read-only)")
    p_mcp.set_defaults(func=cmd_mcp)

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)

    try:
        args.func(args)
    except (FileNotFoundError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except UnicodeDecodeError:
        print("Error: File is not valid UTF-8 text (is it a binary file?)", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
