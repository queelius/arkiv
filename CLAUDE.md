# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What arkiv Is

Universal personal data format: a directory form, a database form derived from it, a producer library, and an MCP server.

- **Directory form** is README.md + schema.yaml + *.jsonl + `media/` (human-readable, portable, git-friendly). It is the archive, and it is authoritative on divergence.
- **Database form** is a single SQLite file (queryable, efficient, JSON1 extension). It is a derived, regenerable view of the directory form; `arkiv convert` goes either way, losslessly. The one exception is `arkiv mcp --writable`: `write_record` writes exist only in the database until exported, and nothing may rebuild over them.
- **Bundles** (`.zip`, `.tar.gz`) are the directory form packed for transport, not a third form (see `docs/PHILOSOPHY.md`). `arkiv convert` reads and writes them directly. `arkiv query` and `arkiv mcp` reject bundles with a clear error (unpack first).
- **Producer library**: `write_archive()` writes a complete, longecho-compliant archive in one call. Every `*-memex` exporter is meant to use it instead of assembling README and `schema.yaml` by hand.
- **MCP server** exposes 3 read-only tools by default (`get_manifest`, `get_schema`, `sql_query`), plus `write_record` when started with `--writable`

## What arkiv Is NOT

- Not a database -- it's a format with tooling
- Not specific to personas -- longshade is one consumer, but arkiv is general-purpose
- Not a replacement for SQL databases -- it's an interchange format that converts between directory and SQLite forms
- Not a validator: `schema.yaml` is a data dictionary, never validation. Bad entries are dropped or skipped with a warning, never rejected.

## Development Commands

```bash
pip install -e ".[dev]"
pytest                                              # all tests
pytest tests/test_database.py -v                    # one test file
pytest tests/test_cli.py::TestCLI::test_convert_db_to_dir -v   # single test
pytest --cov=src/arkiv --cov-report=term-missing    # coverage (needs coverage>=7.10)
black src/ tests/
flake8 src/ tests/
mypy src/
```

CLI is invoked as `python -m arkiv.cli` (or `arkiv` if installed). Tests use `subprocess.run([sys.executable, "-m", "arkiv.cli", ...])`.

Coverage: most CLI tests run `arkiv.cli` in a subprocess, so `.coveragerc` sets `patch = subprocess` and `parallel = true` (coverage 7.10 or newer, pinned in the `dev` extra). Each process writes its own `.coverage.*` file and pytest-cov combines them; without this `cli.py` reads as roughly 14%.

The `dev` extra includes `longecho>=0.6.0` (Python 3.9+ only; a test-only dependency, never imported under `src/`). `tests/test_compliance.py` asserts that `Database.export()` and `write_archive`, flat and nested, pass `longecho.check_compliance` with no warnings, and that every type in `RECOMMENDED_MEDIA_MIMETYPES` passes `longecho.formats.is_durable_mimetype`. Those tests skip on 3.8. `tests/producers.py` holds one fixture per memex exporter shape.

New and changed code is black-clean at line length 88. The repo as a whole is not black-clean; do not reformat untouched code.

### CI

`.github/workflows/ci.yml` runs `pytest -q` on Python 3.8, 3.10, and 3.12 on every push and pull request, and `black --check` on the `.py` files a pull request adds or modifies. There is no release workflow; publishing is manual.

## Architecture

### Data Flow

```
README.md + schema.yaml + *.jsonl + media/   ──arkiv convert──▶   SQLite database
   (archive directory form, authoritative)   ◀──arkiv convert──   (records, _schema, _collections,
                                                                    _readmes, _metadata, _assets)
```

`arkiv convert` auto-detects direction from the input type. Producing a database goes through `build_database()`, which builds from scratch via `Database.import_directory()` / `import_readme()` (both `import_layout(discover_layout(...))` plus `import_assets()`); a bare `.jsonl` input still uses `Database.import_jsonl()`. Producing a directory or bundle uses `Database.export()`, which goes through the same `archive.write_spec()` / `build_members()` pipeline as `write_archive()`, so the same data gives the same bytes. Both directions are lossless, nested layouts and container READMEs included.

### Record Model (`record.py`)

All fields optional: `mimetype`, `uri`, `content`, `timestamp`, `metadata`. Unknown fields on input are merged into `metadata`, but an explicit `metadata` object wins over a colliding top-level field (the structured value is not clobbered). `KNOWN_FIELDS` is derived from the `Record` dataclass. Parsing is permissive: a known field with the wrong type (a non-object `metadata`, or a non-string `mimetype`/`uri`/`content`/`timestamp`) is moved into `metadata` under its own name and the record field stays `None`; `null` equals absent. `Record.to_json()` writes non-finite floats as the strings `"nan"`/`"inf"` (`_json_safe`, `allow_nan=False`) so output is strict JSON; it is the one record serializer. `Record.json_safe()` is the record in that form; `build_members` feeds it to schema discovery, so `schema.yaml` describes a `nan` as the string the JSONL holds and is a fixed point from the first export (final review F8). `parse_jsonl` ignores a leading UTF-8 BOM.

Timestamps (SPEC 1.1): `canonical_timestamp()` parses the zoned grammar (RFC 3339, plus a space for `T`, 1 to 9 fraction digits cut to 6, 10 or more not zoned, lowercase `z`) with `strptime`, never `fromisoformat`, and renders `YYYY-MM-DDTHH:MM:SS.ffffffZ` by explicit field formatting, so the accepted set and the output are the same on every Python. `normalize_timestamp()` returns `(canonical, original_if_changed)`. Naive, date-only, ISO-basic, and `+0500` inputs are not zoned and pass through unchanged.

### Archive (`archive.py`)

Every directory-form rule shared by readers and writers. Must not import `database.py` (the database builds on it). No SQLite here.

- **Collection names:** `validate_collection_name()` is the one name rule (non-empty, no separators, no leading dot, not OS-reserved). Writers call `check_writer_names()` (refuses reserved `media`/`site` and names equal under `bundle._collision_key`, NFC plus casefold); readers call `warn_reader_names()` (the same checks as `ArkivWarning`s).
- **Collection rule:** `discover_layout(root, readme=None, *, schemas=True) -> ArchiveLayout` is the one definition of what a collection is (SPEC 1.2). A `contents` key in the root README is authoritative (`.jsonl` file entries are collections in listed order, directory entries are containers expanded in place, `contents: []` means none); with no `contents` key, or no README, every root `*.jsonl` is a collection in name order. A container's README lists its `.jsonl` files by the same rule; without one (or without `contents`) it scans its own root. Containers nest one level; a directory entry inside a container README warns and is not imported. Other entries (`notes.pdf`, `.jsonl.gz`, missing paths not ending in `.jsonl`) are informational and kept; a listed `.jsonl` whose file is missing is a gone collection, dropped from `contents` on export (ruling 22). The same name twice is a `ValueError` (C10). `contents` entries come from untrusted frontmatter: `contents_relpath()` normalizes like a bundle member name, then validates with `bundle.safe_relpath` (the bare `.` is no entry), and `_resolve_contents_entry()` also refuses anything that resolves outside the archive. Writers check every `contents` template entry, root and container, with the same `contents_relpath()`, so export never writes a README its reader refuses (final review F5); `_require_inside()` does the same for README and `schema.yaml` files. An unrecognized `arkiv_format` warns and is read as 0.3.
- **Member builder:** `build_members(ArchiveSpec, stage_dir) -> BuiltArchive` is the one member builder, shared by `write_archive()` and `Database.export()`. It validates everything first (names, collection paths per decision 14, container dirs, media keys by `check_media_path()`, the one media-path rule `Database.export()` also applies to `_assets`, member names), then streams each collection's records once into `stage_dir` while `SchemaAccumulator` discovers its schema, and renders the root and container READMEs (`merge_contents()` regenerates `contents`, keeping non-collection entries in place; `_stamped()` sets `arkiv_format`, `contents`, `arkiv_writer`) and the canonical `schema.yaml` files.
- **Pruning:** `stale_paths()` / `write_directory()` implement re-export into an existing directory (SPEC 1.2, "Files other tools add"). Only a target whose `README.md` frontmatter has a `contents` key is pruned (decision 7, tightened by final review F7: a hand-written README is not an archive); `previous_layout()` reads no `schema.yaml` (`discover_layout(..., schemas=False)`, F9), so a broken old schema does not block the write that replaces it: the previous layout's collection files no longer written are deleted, `media/` is pruned to exactly the new media set, a container no longer written loses its README and `schema.yaml` only if nothing else is left in it, and directories left empty are removed (SPEC 1.2, ruling 23). Every other file (`site/`, `FIXITY.sha256`, a listed `notes.pdf`) survives. Comparisons fold case and normalization; nothing is deleted through a symlink.
- **Write pipeline:** `write_spec(path, spec, *, before_write=None)` is the one write pipeline: form by extension, build into a `.arkiv-stage-*` temp directory (inside the target directory, or beside a bundle; always removed), then `write_directory()` or `bundle.write_bundle()`. It creates missing parent directories (so bundle output does too) and removes any it created if the write fails. `before_write` gets the `StalePaths` before anything is written; `Database.export()` uses it for its prune guard. `planned_deletions(target, stale)` lists exactly the files `write_directory()` will delete (stale files, then an emptied stale container's README and `schema.yaml`; one rule, `_emptied_container_files()`).
- **Producer API:** `write_archive(path, collections, *, name, description, generator, readme_body=None, frontmatter=None, media=None, nested=False, datetime=None) -> ArchiveResult`, with `Collection(records, description, uri, fields, keys)`. `name`, `description` and `generator` must be non-empty strings, `name` and `generator` one line; a `Collection`'s `description`/`uri` are str or None and its `fields` keys are `record._STRING_FIELDS` (all checked before any record is read, final review F6). Records may be any `Mapping` (`_json_safe` turns nested Mappings into dicts); they are JSON-normalized (decision 10), a key JSON cannot hold raising `ValueError` naming the collection and record index (F10), then `parse_record`ed and streamed; frontmatter extras must be YAML-native (`yaml.safe_dump`) and may not reuse arkiv's own keys. `plain_paragraph()` is the README's plain-language opening. `collection_path(name, nested)` and `container_readme(name, description)` are the forced-layout path and the generated per-collection container README, shared with `Database.export(nested=True/False)`. `RECOMMENDED_MEDIA_MIMETYPES` is the single list of media types the docs recommend; the compliance tests check it against longecho. `ARKIV_FORMAT = "0.3"`.

### Schema System (`schema.py`)

The canonical `schema.yaml` shape (SPEC 1.4): top level holds collections only; each has curated `description` and `uri`, live `record_count`, `fields` (known fields with live `count` and curated `description`), and `metadata_keys` (live `type`, `count`, `values`, `example`; curated `description`, `value_descriptions`).

- `SchemaAccumulator` is the one schema discovery: `add()` records one at a time, `result()` gives the live `CollectionSchema`. `discover_schema()` and `discover_schema_from_metadata()` wrap it.
- `merge_collection(live, curated)` / `merge_schema(auto, curated)`: **live fields always come from the data and are never sticky** (`values` included, a deliberate 0.5.0 change); curated fields (descriptions, `uri`, `value_descriptions`) come from `schema.yaml`. A curated-only key (absent from the data) survives with `count: 0` only if it has a description or a `value_descriptions` entry with text (decision 11). `overlay_curated()` lays a container's curation over the root's, field by field.
- `load_schema_yaml()` raises `ValueError` on invalid YAML, drops wrongly typed fields as if absent (validator tables `_CURATED_FIELDS`, `_COLLECTION_FIELDS`, `_FIELD_FIELDS`), skips a top-level entry that is not a collection with an `ArkivWarning` (so a 0.2 kind-keyed file warns three times and contributes nothing), and reads a 0.2 curated `values` list as `value_descriptions` keys with no text.
- `value_key(value)` is the one name of a scalar value (ruling 21): a string is itself, anything else its JSON text (`true`, `1`, `null`). It keys `value_descriptions` (in `_normalize_value_descriptions`, which `_curated_entry` and the 0.2 migration go through). Discovery deduplicates values by `json.dumps(value)` (type-aware), so `1`, `1.0`, `true`, `"1"` and `"true"` are five distinct values. Discovered `values` are sorted by (type rank boolean, number, string; then `value_key`), never by set order, so `schema.yaml` bytes do not depend on `PYTHONHASHSEED`. All-string lists sort exactly as before.
- `render_schema_yaml()` is the pure renderer; `save_schema_yaml()` wraps it.

### Database (`database.py`)

SQLite only; layout and member logic live in `archive.py`.

SQLite tables:
- `records` -- (id, collection, mimetype, uri, content, timestamp, timestamp_original, metadata JSON). `timestamp` holds zoned inputs in canonical form (`...SS.ffffffZ`) so lexicographic order equals chronological order and `--since`/`--until` are correct; `timestamp_original` holds the exact input when it differed (NULL otherwise) and `export()` writes it back (`COALESCE(timestamp_original, timestamp)`) so the directory form is lossless. `_migrate_timestamps()` rewrites older databases into the canonical form once, on a writable open (marked by `_metadata['timestamp_form']`); a read-only open of an unmigrated database keeps the old `...Z` values, so `_timestamp_filter_sql()` has `--since`/`--until` compare `arkiv_canonical_timestamp(<input>)` (a connection function giving exactly the migrated value) there, and the plain indexed `timestamp` once migrated.
- `_schema` -- (collection, key_path, type, count, sample_values, description, example, value_descriptions). `sample_values` holds only enumerated `values` (JSON); `example` (JSON) a high-cardinality key's example; `value_descriptions` (JSON) the curated per-value notes. `_load_schema_entries()` is the one reader.
- `_collections` -- (collection PRIMARY KEY, path, description, uri, fields JSON). The stored layout (`path` relative to the archive root, NULL when there is none) and curated collection metadata. Rowid order is the collection order (decision 4). `load_collections()` is the one reader.
- `_readmes` -- (dir PRIMARY KEY, frontmatter YAML text, body). One row per container directory; both NULL means a container with no README (decision 2). `load_readmes()` is the one reader.
- `_metadata` -- (key TEXT PRIMARY KEY, value TEXT): the root README (`readme_frontmatter` as YAML text, `readme_body`) plus bookkeeping (`source_fingerprint`, `source_signature`, `inserts_since_convert`, `timestamp_form`). `get_readme()` returns None when only bookkeeping keys are present.
- `_assets` -- (path TEXT PRIMARY KEY, content BLOB): the `media/` subtree, so the database form holds everything the directory form does.

Migrations in `_ensure_tables` add missing tables and columns on a writable open. Every reader tolerates their absence on a read-only open of a 0.4 database (missing parts read as absent).

Key behaviors:
- `import_layout(layout)` is the one import path, run as one transaction (a failed import changes nothing). Per collection, in layout order: records (streamed through `SchemaAccumulator`), `_schema` rows, `_collections` row. Curated metadata follows "most specific wins" (C8): the collection description is the first of container `schema.yaml`, root `schema.yaml`, container README `contents` entry, root README `contents` entry; a container README's own `description` never becomes a collection's. Then `_readmes` rows and the root README.
- `import_directory()` / `import_readme()` run `import_layout(discover_layout(...))` then `import_assets()`. A directory with neither README nor root `*.jsonl` raises `ValueError`.
- `import_jsonl()` replaces one collection (replace semantics) and keeps its `_collections` row in place.
- `import_assets()` stores `dir/media/**` bytes into `_assets` (replace semantics) by walking `bundle.iter_media_files()`, so symlinks and dot-prefixed files are never stored.
- `export(output, nested=None, since=None, until=None)` builds an `ArchiveSpec` from the database (`_archive_spec()`) and hands it to `archive.write_spec()`. `nested=None` (the default) puts each collection at its stored path; `True` (`--nested`) forces `<name>/<name>.jsonl` with a README each; `False` (`--flat`) forces the root. The stored frontmatter is kept, `generator` and `datetime` included (each stamped only when absent); `arkiv_format: "0.3"` and `arkiv_writer: arkiv <version>` are set. An empty stored body gets `plain_paragraph()` (decision 13). Multi-collection container READMEs get one schema table per collection under `## Metadata Keys: <name>`. Records are read lazily and every column is type-checked, and `_export_media()` accepts only canonical `media/` paths, so a crafted database gives `ValueError`, never a traceback. `_prune_guard()` refuses to delete any file (`planned_deletions()`: collection files, media files, an emptied container's README and `schema.yaml`) from a directory whose fingerprint differs from the stored `source_fingerprint`, or when none is stored (final review F1, the mirror of `refuse_unexported_writes`). A database with no `_collections` rows (0.4, or only `write_record` collections) under the default layout refuses to move or delete anything at all, asking for a rebuild or `--flat`/`--nested` (F3). Since/until slices skip collections left empty.
- `build_database(source, output, *, fingerprint)` is the one way to produce a database from a directory, a `README.md`, or a bare `.jsonl`. It calls `refuse_unexported_writes()`, records the source's stat signature (and, with `fingerprint`, its content fingerprint), and builds through `bundle._atomic_replace()`, so a failed build leaves the previous database untouched. Nothing from the old database survives. The result keeps the replaced file's mode; a symlinked output has its target replaced. A database output's directory must exist.
- `refuse_unexported_writes(db_path)` raises `ValueError` naming the export command when the database holds `insert_record()` writes since the last export, and refuses an existing SQLite file with no `records` table. A full db-to-directory export (no `--since`/`--until`, not a bundle) calls `store_source_fingerprint()` on the output, which clears the counter; a read-only source still exports, with a warning.
- Freshness: `_source_fingerprint()` (content hash, used by `status`) and `_source_signature()` (sorted `(relpath, size, mtime_ns)` hashed, used by the auto-db) cover the same files, `_fingerprinted_files()`, which applies `bundle.is_fingerprinted()` (so `FIXITY.sha256` and `site/` at the root and in each container never count).
- Read-only open builds the URI with `Path.as_uri()` (percent-encoded), so a path with `#`, `?`, `%`, spaces, or non-ASCII characters opens the file it names.
- `insert_record()` is the append-only write path used by the MCP `write_record` tool. It does NOT update `_schema`; `refresh_schema()` recomputes one collection's schema from its records.
- `query()` is read-only (SELECT/WITH prefix check + sqlite3 authorizer). `query_bounded(sql, max_rows, timeout_s)` additionally caps rows and aborts a statement past the deadline with `ValueError` (sqlite progress handler).

### README / Archive Identity (`readme.py`)

`Readme` dataclass with `frontmatter: dict` and `body: str`. Frontmatter is `---`-delimited YAML. `parse_readme()` raises `ValueError` on invalid frontmatter YAML; `render_readme()` is the pure renderer and `save_readme()` wraps it. `archive_identity(readme, dirname)` is the one name and description cascade (frontmatter `name`, first level-one heading, directory name; frontmatter `description`, first paragraph), used by `get_manifest`. Frontmatter keys by convention: `name`, `description`, `datetime`, `generator` (the producer's, kept on round trips), `arkiv_format` (`"0.3"`), `contents`, `arkiv_writer` (`arkiv <version>`), `uri_scheme`.

### Errors (`errors.py`)

`ArkivWarning(UserWarning)`: a recoverable problem found while reading (reserved or colliding names, an unrecognized `arkiv_format`, a non-collection `schema.yaml` entry, a nested directory entry in a container README). Readers warn and keep reading.

### CLI (`cli.py`)

Subcommands: `convert`, `schema`, `query`, `info`, `status`, `detect`, `fix`, `mcp`.

`status DIR` reports whether `DIR` and its `arkiv.db` are in sync (via `Database.sync_status()`): it recomputes the directory's content fingerprint and compares it to the stored one, and reads `inserts_since_convert`. The auto-db used by `query`/`mcp` (`arkiv.db` inside a directory, `<stem>.db` beside a bare `.jsonl`) is built by `_resolve_db()` through `build_database()` when missing, and rebuilt when `_source_changed_since()` finds the stored stat signature missing or different, which catches edits, deletions, renames, and older-mtime replacements. A 0.4.1 auto-db has no signature, so it is rebuilt once. The guard in `refuse_unexported_writes()` stops a rebuild from destroying `--writable` writes.

`convert` is bidirectional: auto-detects direction from the input type. A `.db`/`.sqlite`/`.sqlite3` input produces a directory (or bundle if the output ends in `.zip`/`.tar.gz`/`.tgz`; missing parent directories are created); anything else (directory, `.jsonl`, `.md`, bundle) produces a database. Output is positional and optional: a directory input with no output writes `arkiv.db` inside the directory; a `.db` input with no output writes to `./exported/`.

Key flags:
- `convert`: `--nested` (one container per collection) and `--flat` (every collection at the root) are mutually exclusive; with neither, each collection goes to its stored path. `--since`/`--until` (temporal slicing). These only apply when producing a directory or bundle; using them with a database output is a hard error.
- `mcp`: `--writable` (enable `write_record` tool for append-only inserts)

Input routing inside `cmd_convert` (when producing a database): bundle → unpack to a tempdir then `build_database(tmp, ..., fingerprint=False)`; directory → `build_database(dir, ..., fingerprint=True)`; `.md` → `build_database(readme, ..., fingerprint=False)`; else (a bare `.jsonl`) → `refuse_unexported_writes()` then `import_jsonl()`, which replaces only that collection. The CLI uses lazy imports (`from .database import Database` inside functions) to keep startup fast.

Errors meant for the user must be `ValueError` or `FileNotFoundError`: `main()` prints those as `Error: ...` with exit 1, and anything else is a traceback.

### Schema Rendering (`render.py`)

`render_schema_summary()` and `render_schema_details()` produce markdown tables from `CollectionSchema`, naming each value and example by `schema.value_key()` (`true`, `1`, `null`), as `schema.yaml` does (F11). `inject_schema_block()` handles sentinel-based injection into README bodies (`<!-- arkiv:schema:begin/end -->`): on re-export only the region between sentinels is replaced, and prose outside is preserved. Used by `build_members()`.

### Temporal Filtering (`timefilter.py`)

`increment_iso_prefix()` handles ISO 8601 date arithmetic. `build_time_filter()` constructs SQL WHERE clauses for `--since`/`--until`; zoned bounds are normalized to the canonical form first, and naive bounds with `T` are compared as given. Its `column` argument is the SQL expression compared (`Database._timestamp_filter_sql()`). Used by `export()`.

### Bundle Support (`bundle.py`)

Stdlib-only transport. Public API: `is_bundle`, `bundle_format`, `pack_bundle`, `unpack_bundle`, `write_bundle`, `records_to_jsonl`, `open_member`, `iter_jsonl`, `peek_jsonl`. Also home to the shared path primitives:

- `safe_relpath(raw)` is the one relative-path validator (no non-string, empty, absolute, backslash, NUL, or empty/`.`/`..` component), used by member names, `contents` entries, media keys, and collection paths.
- `iter_source_files(source_dir)`: the one symlink-free, contained walk of the canonical source files, shared by `pack_bundle`, the fingerprint and signature, and `iter_media_files(archive_root)`, the one media walk (`import_assets()` and pruning). The media walk starts at the archive root, so `media/viewer.db` is content, not the root's derived database (final review F2).
- Two predicates: `is_source_path()` decides bundle membership (excludes root-level `.db`/`.sqlite`/`.sqlite3` and dot-prefixed entries, so `site/` and `FIXITY.sha256` still ship); `is_fingerprinted()` is narrower and also excludes `FIXITY.sha256` and `site/` at the root and in each container, for the freshness checks.
- `write_bundle(path, members)` takes `bytes` or a `Path` per member and streams `Path` members, so large media is never held in memory. It does not guarantee a compliant archive; `write_archive` does.

Zip with DEFLATE, tar with gzip; zstd or xz are deliberately excluded so bundles stay openable on any machine for decades. Both extractors apply path-traversal protection (`_within` containment, not a string prefix), bound the entry count and total uncompressed size (`unpack_bundle(..., max_entries=, max_total_bytes=)`) to resist zip/tar bombs, and use the native `filter="data"` mode where Python has it. Bundles may come from untrusted sources.

Extraction hardening, applied by both extractors (and by `open_member` where noted):
- Every member name goes through `_check_member_name()` (built on `safe_relpath`), and the normalized name, NFC-normalized and case-folded (`_collision_key()`), is the duplicate key (`_check_unique()`), so `x/../records.jsonl`, a repeated member, or `Records.jsonl` beside `records.jsonl` cannot make `convert` and `iter_jsonl` see different data. Only the key folds; names are written as given.
- Tar: link members, FIFOs, devices, and every sparse variant are refused; only regular files and directories are extracted. Members stream in, so the entry cap applies before the rest of the archive is parsed.
- Tar headers are bounded by `_CappedTarInfo` (`_MAX_TAR_HEADER_BYTES` = 1 MiB per header, extended headers charged across the chain by `_HeaderBudget`, at most `_MAX_TAR_HEADER_CHAIN` = 8 deep).
- Corrupt, truncated, or unreadable bundles, and files that are not the archive their extension claims, surface as `ValueError` (`_extract_errors()`, `_ZIP_UNREADABLE_ERRORS`), on unpack and in `open_member`; a missing bundle stays `FileNotFoundError`. `peek_jsonl` returns `None` for any such input.
- `write_bundle` refuses the names unpack would refuse, names that collide after normalization, and a member that is also another member's directory, and writes atomically. `_atomic_replace(output, suffix)` is the one replace policy for databases and bundles: it replaces a symlink's target and keeps the link, requires the target's directory to exist (callers that should create it, `write_bundle` and `write_spec`, do so first; `build_database` does not), writes a private `mkstemp` temp named `.arkiv-*<suffix>`, then keeps the replaced file's mode or, for a new file, the mode `_new_file_mode()` measures. `pack_bundle` declares each member's size up front so zipfile switches to zip64 for members over 2 GiB. Output stays byte-reproducible.
- JSONL readers (and `arkiv detect` / `arkiv fix`) accept a leading UTF-8 BOM.

### MCP Server (`server.py`)

`ArkivServer` wraps a read-only `Database`. `run_mcp_server()` uses FastMCP (requires `pip install arkiv[mcp]`, Python 3.10+). All metadata is derived from the DB. The MCP tool bodies live in testable `ArkivServer` methods (`get_manifest`, `get_schema`, `run_sql_capped`, `write_record`); the `@mcp.tool` closures are thin wrappers. `get_manifest` takes name and description from `archive_identity()` and lists collections from `Database.collection_rows()`, the one list export uses (collection order, each `file` its stored path, and a collection without a `_collections` row described from the stored root `contents` exactly as export describes it). `run_sql_capped` bounds rows (`DEFAULT_MAX_ROWS`), execution time (`DEFAULT_QUERY_TIMEOUT_S`, 10 seconds), and text or blob cell size (`DEFAULT_MAX_CELL_CHARS`, 100000 characters), all via `Database.query_bounded`. It returns `{rows, row_count, truncated}`, plus `cells_truncated` and a `note` when any cell was cut. `get_schema` entries may carry `example`, `description`, and `value_descriptions`; a collection may carry `description` and `uri`. `write_record` returns the inserted record or `{"error": ...}` (and refuses when the server is read-only).

### Public API

The `arkiv` package re-exports these symbols for use by consumers:

- Producer: `write_archive`, `Collection`, `ArchiveResult`
- Record model: `Record`, `parse_record`, `parse_jsonl`, `normalize_timestamp`
- Schema: `SchemaEntry`, `CollectionSchema`, `discover_schema`, `load_schema_yaml`, `save_schema_yaml`
- README: `Readme`, `parse_readme`, `save_readme`
- Database: `Database`
- Bundles: `bundle_format`, `is_bundle`, `iter_jsonl`, `open_member`, `pack_bundle`, `peek_jsonl`, `records_to_jsonl`, `unpack_bundle`, `write_bundle`
- Warnings: `ArkivWarning`

`RECOMMENDED_MEDIA_MIMETYPES` lives in `arkiv.archive`.

## Archive Format

```
archive/
├── README.md           # Self-description (YAML frontmatter + markdown)
├── schema.yaml         # Data dictionary (canonical shape, curatable)
├── conversations.jsonl
├── bookmarks.jsonl
└── media/              # files records refer to
```

With containers (as `--nested` writes, or as a producer lays them out):

```
archive/
├── README.md
├── schema.yaml
├── conversations/
│   ├── README.md
│   ├── schema.yaml
│   └── conversations.jsonl
└── bookmarks/
    ├── README.md
    ├── schema.yaml
    └── bookmarks.jsonl
```

- **README.md** -- YAML frontmatter (`name`, `description`, `datetime`, `generator`, `arkiv_format`, `contents`, `arkiv_writer`, optional `uri_scheme`) + markdown body
- **schema.yaml** -- one entry per collection: `description`, `uri`, `record_count`, `fields`, `metadata_keys` (SPEC 1.4)
- **Merge-on-import** -- live fields (`record_count`, counts, `type`, `values`, `example`) recomputed from data every time; curated fields (descriptions, `uri`, `value_descriptions`) preserved
- **Reserved names** -- `media` and `site` cannot be collection names; writers refuse them, readers warn

A curated example archive lives at `examples/repos/` and is verified by `test_integration.py::test_example_archive_roundtrip`. Regenerate it with a CLI round trip (`arkiv convert examples/repos x.db`, then `arkiv convert x.db <dir>`) after a format change. `tests/fixtures/v041-archive` is a frozen 0.4.1 export used by the upgrade tests; never regenerate it.

## Key Principles

1. All record fields optional -- permissive input, best-effort processing
2. The directory is the archive; the database is derived from it (`--writable` is the one exception). Directory is authoritative on divergence.
3. Standards-based -- MIME types, URIs, RFC 3339 / ISO 8601, SQL
4. Document-oriented, not relational
5. Every rule exists once: one path validator (`safe_relpath`), one collection-name rule, one collection rule (`discover_layout`), one schema discovery (`SchemaAccumulator`), one serializer (`Record.to_json`), one member builder (`build_members`)
6. No longecho import under `src/`, and no copy of longecho's durable-format list in arkiv: point at `longecho formats` and test against it

## Tech Stack

- Python 3.8+, sqlite3 (stdlib), json (stdlib), pyyaml (the only runtime dependency), MCP Python SDK (`arkiv[mcp]`, Python 3.10+)

## Releases

`pyproject.toml` and `src/arkiv/__init__.py` both carry the version
string and must be bumped together. Each release also updates
`CHANGELOG.md` (Keep-a-Changelog format) and gets a git tag
`v<version>`. The `arkiv_format` field in exported READMEs is a
separate version (currently `"0.3"`, `archive.ARKIV_FORMAT`) tracking
the on-disk format spec, not the package release. Readers accept
`"0.2"`, `"0.3"`, and a missing value.

Before a release, run the full suite on 3.12 (the dev venv), 3.10 (the
`arkiv[mcp]` floor), and 3.8 (the runtime floor); CI does the same.
Behaviour differs across that range (for example
`sqlite3.set_authorizer(None)` before 3.11):

```bash
uv run --no-project --python 3.10 --with-editable . --with pytest python -m pytest -q
uv run --no-project --python 3.8 --with-editable . --with pytest python -m pytest -q
```

## Further Reading

- `docs/PHILOSOPHY.md` -- two-axis durability model, why bundles are
  transport not a third form, the regenerability principle. Read this
  before making design decisions; the language used in code comments
  and commits assumes this framing.
- `SPEC.md` -- the format spec (Parts 1-2 normative with RFC 2119
  keywords, Part 3 reference implementation, Part 4 ecosystem and the
  longecho contract).
- `docs/specs/2026-10-22-arkiv-0.5.0-producer-contract-design.md` --
  the 0.5.0 design ("spec section N" in code comments). "Decision N"
  in code comments refers to the "Plan-level decisions" of
  `docs/plans/2026-10-21-arkiv-0.5.0-producer-contract.md`.
- `CHANGELOG.md` -- per-release summary of breaking changes, additions,
  fixes.

## Related Projects

- longshade -- Persona packaging convention (consumer of arkiv)
- [llm-memex](../../memex/llm-memex/), [mail-memex](../../memex/mail-memex/), [bookmark-memex](../../memex/bookmark-memex/), [photo-memex](../../memex/photo-memex/), [book-memex](../../memex/book-memex/), [health-memex](../../memex/health-memex/), [repoindex](../repoindex/) -- Source toolkits (producers of arkiv archives)
- [longecho](../longecho/) -- longecho compliance validator. Its `docs/ideas/arkiv-boundary.md` and SPEC 4.4 are the shared contract and change together.
