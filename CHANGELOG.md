# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.5.0] - 2026-10-23

The producer contract (`docs/specs/2026-10-22-arkiv-0.5.0-producer-contract-design.md`).
One function, `write_archive`, writes a complete archive that passes
`longecho check` with no warnings, so the `*-memex` exporters can stop
assembling README and `schema.yaml` by hand. `schema.yaml` has one
normative shape, round trips keep the producer's identity and layout, and
SPEC.md is now a format contract. The on-disk format is `arkiv_format:
"0.3"`; every 0.2 archive still imports.

### Format 0.3

- SPEC.md declares RFC 2119 language: Parts 1-2 are normative, Parts 3-4
  informative. The rules that lived in Part 4 moved into Part 1 (D1).
- The directory is the archive and the database a derived, regenerable
  view; `--writable` is the one named exception (D6).
- One rule for what a collection is (SPEC 1.2; D2, L6): a `contents` key
  is authoritative (`.jsonl` entries are collections in listed order,
  directory entries are containers, `contents: []` means none); without
  one, every root `*.jsonl` is a collection in name order. Containers nest
  one level. Other entries (`notes.pdf`) are information for readers,
  never imported, always kept.
- Collection names (D8): `media` and `site` are reserved, and names that
  differ only by case or Unicode normalization collide. Writers refuse
  both; readers import them with a warning.
- The canonical `schema.yaml` shape (SPEC 1.4; D3): only collections at
  the top level, with `description`, `uri`, `record_count`, `fields`, and
  `metadata_keys`; keys gain `value_descriptions`. Live fields come from
  the data on every write; curated fields persist. A top-level entry that
  is not a collection is skipped with a warning.
- Zoned timestamps have a grammar (RFC 3339, plus a space for `T`, 1 to 9
  fraction digits, lowercase `z`) and a canonical form,
  `YYYY-MM-DDTHH:MM:SS.ffffffZ` (SPEC 1.1; D4, L5).
- New frontmatter keys: `arkiv_writer` (the arkiv that last wrote the
  files) and `uri_scheme`.
- Re-export into an existing directory: stale collection files are
  deleted and `media/` is pruned to the new set; `site/`,
  `FIXITY.sha256`, listed and unlisted user files survive. Only a
  directory whose README frontmatter has a `contents` key is an existing
  archive; a hand-written README is not, and nothing next to it is
  pruned.
- `media/` guidance points at longecho's durable list instead of copying
  it, and recommends at most two levels (`media/<kind>/<file>`).
- SPEC 4.4 states the arkiv/longecho contract, items 1 to 8.

### Added

- `write_archive(path, collections, *, name, description, generator,
  readme_body, frontmatter, media, nested, datetime)`, with `Collection`
  and `ArchiveResult`: the one producer function. Records are streamed
  once (a generator is never materialized) and normalized to the five
  known fields; values JSON cannot hold are written as strings. Directory
  or bundle by extension. `datetime=` gives byte-identical output.
  Frontmatter extras are serialized with `yaml.safe_dump`, so they must be
  YAML-native (strings, numbers, booleans, lists, mappings); anything else
  is a `ValueError` before anything is written.
- `arkiv convert db dir --flat` forces every collection to the root;
  `--nested` and `--flat` are mutually exclusive.
- The database keeps the layout and curation losslessly: new tables
  `_collections` (stored path, description, `uri`, field docs) and
  `_readmes` (every container README), and `_schema.value_descriptions`.
  Older databases are migrated on a writable open and read as before when
  opened read-only.
- `ArkivWarning` for recoverable problems found while reading.
- `RECOMMENDED_MEDIA_MIMETYPES` (`arkiv.archive`): the media types the
  docs recommend, checked against longecho in the tests.
- Generated README bodies open with a plain-language paragraph: what the
  archive is, who wrote it, and that the `.jsonl` files open in any text
  editor.
- `get_schema` returns a collection's `description` and `uri`, and keys'
  `value_descriptions`; `get_manifest` lists each collection's stored
  path and uses the name and description cascade of SPEC 1.3.
- longecho (>= 0.6.0, Python 3.9+) as a test-only dev dependency;
  compliance tests for every writer, flat and nested, and one fixture per
  memex exporter shape.
- CI: the suite on Python 3.8, 3.10, and 3.12, and `black --check` on
  changed files in pull requests.

### Changed

- Curated `values` no longer override discovered ones: `values` is live,
  and `value_descriptions` is the curated layer. A 0.2 `values` list is
  read as `value_descriptions` keys with no text, so it is not lost, and
  dropped on export.
- Export follows each collection's stored path by default, so a round
  trip re-creates the original nesting. `--nested` forces the
  per-collection layout; `--flat` forces the root.
- `generator` is kept as the producer wrote it; arkiv stamps it only when
  absent and records itself in `arkiv_writer`. A stored `datetime` is
  kept too.
- Container READMEs (frontmatter, description, body) round-trip.
  A container README with several collections gets one schema table per
  collection, under `## Metadata Keys: <name>`. `record_count` is no
  longer written into container frontmatter (it is in `schema.yaml`).
- A collection's description comes from the most specific source:
  container `schema.yaml`, root `schema.yaml`, container README
  `contents`, root README `contents`. Export writes it to both
  `schema.yaml` and `contents`.
- The stored timestamp of a zoned input always has six fraction digits
  (`2024-01-01T00:00:00.000000Z`, was `2024-01-01T00:00:00Z`). The
  directory form is unchanged: exports write the original string.
- The accepted zoned grammar is narrowed to RFC 3339 with the three
  relaxations above, parsed the same way on every Python. Inputs such as
  `2024-01-01T00:00Z` (no seconds), a `+0500` offset, or a fraction of 10
  or more digits are now stored as given (naive), not normalized.
- A discovered value's identity and order are its JSON text: `1`, `1.0`,
  and `true` are distinct values (they used to collapse into one), and
  `values` are sorted booleans, then numbers, then strings, so
  `schema.yaml` is byte-identical across runs for mixed-type values too.
  All-string `values` sort as before.
- `value_descriptions` keys for non-string values are their JSON text
  (`true`, `1`, `null`), not Python's spelling (`True`, `None`).
- `--since` / `--until` bounds are normalized the same way as stored
  timestamps.
- Auto-db freshness uses a stat signature of the source files (paths,
  sizes, modification times) instead of "any file newer than the db", so
  deletions, renames, and older-mtime replacements trigger a rebuild, and
  a bare `.jsonl` input is checked too.
- `status` and the auto-db ignore `FIXITY.sha256` and `site/`, at the
  root and at each container's root. Both still travel in bundles.
- Bundle output (`arkiv convert db out/x.zip`) now creates missing parent
  directories, as a directory output does. A database output still
  requires its directory to exist.
- `Database.export()` writes through the same member builder as
  `write_archive`, and a bundle directly, with no temporary directory.
  `write_bundle` streams `Path` members.
- `Database.get_readme()` returns `None` for a database whose `_metadata`
  holds only bookkeeping keys (no README stored).
- One relative-path validator (`safe_relpath`) replaces three; one
  collection-name rule; one collection rule (`discover_layout`); one
  schema discovery (`SchemaAccumulator`).
- README.md and docs/PHILOSOPHY.md: a library example built on
  `write_archive`, `arkiv[mcp]` needs Python 3.10, `*-memex` names, and
  no copied durable-format list.

### Fixed

- The 0.4.1 known issues are resolved. Enumerated `values` no longer
  freeze after one round trip (they are live). A crafted database (a
  non-list `contents` or non-string `contents[].path` in its stored
  README, a BLOB `readme_body` or record `content`) gives a clean
  `ValueError` on export, not a traceback.
- L5: fractional-second timestamps no longer sort before whole-second
  ones, and `--since` keeps them.
- L6: a README without `contents` imports its root JSONL files instead of
  0 records.
- L7: a round trip no longer overwrites the producer's `generator` or
  drops container READMEs.
- C2: the auto-db is rebuilt after a source file is deleted, renamed, or
  replaced by an older one.
- C3: adding `FIXITY.sha256` or touching `site/` no longer reports drift
  or forces a rebuild.
- C4: a collection named `site` can no longer overwrite a viewer's
  `site/README.md`, and one named `media` is no longer imported as assets.
- C8: a container's `schema.yaml` wins over the root's, and an empty
  curated description no longer wipes a real one.
- C9: re-export into an existing directory removes the JSONL files of
  collections that no longer exist.
- Export never deletes a file the database did not know about: before any
  deletion (a collection file, a media file, an emptied container's
  README.md and schema.yaml) it checks the stored source fingerprint, so a
  collection listed by hand after the last convert survives.
- A removed `media/viewer.db` (or any `.db`/`.sqlite` under `media/`) is
  pruned on re-export; it used to survive and come back on the next
  convert.
- `write_archive` refuses a `name`, `description`, or `generator` that is
  not a non-empty string (and a multi-line `name` or `generator`), a
  `Collection.fields` key that is not a known string field, and a
  non-string `Collection.description` or `uri`, before any record is read.
  It accepts any `Mapping` as a record, and a key JSON cannot hold is a
  `ValueError` naming the record.
- Export refuses a stored `contents` entry its own reader would refuse
  (`../x`, an absolute path, a backslash), in the root and container
  READMEs.
- `schema.yaml` is a fixed point for NaN and infinite values: discovery
  describes the string the JSONL holds.
- An unreadable old `schema.yaml` no longer blocks the re-export that
  replaces it.
- README schema tables name values as `schema.yaml` does (`true`, `null`),
  not as Python prints them.
- The MCP manifest describes a 0.4 database's collections as export does:
  a listed `notes.pdf` no longer hides `notes.jsonl`'s description.
- C10: the same collection listed twice in `contents` is an error, not
  counted twice.
- D7: a collection at `sub/data.jsonl` keeps its path and description
  through a round trip.
- An import that fails part way leaves the database exactly as it was
  (one transaction).

### Migration notes

- **Values are live.** A `schema.yaml` `values` list now always matches
  the data. To document values, use `value_descriptions` (it may also
  name values the data does not have yet).
- **Export follows stored paths.** `arkiv convert x.db out/` re-creates
  the imported layout; it used to flatten everything. Pass `--flat` for
  the old behavior.
- **`generator` is kept.** Tools that read `generator` to find the arkiv
  version should read `arkiv_writer`.
- **Timestamps gain six fraction digits** in the database `timestamp`
  column. Queries that compare against literal `...Z` strings should use
  the canonical form. A database written by 0.4 is migrated on its first
  writable open (or the next convert). A read-only open of an unmigrated
  database keeps the old values, but `--since`/`--until` still compare
  each row's canonical form, so an export slices it exactly as it would
  the migrated database.
- **The first `query` / `mcp` after upgrading rebuilds the auto-db once**
  (a 0.4.1 auto-db has no stat signature). If that database holds
  unexported `--writable` writes, the rebuild is refused with the export
  command; export first.
- **`status` may report drift once** on a directory holding
  `FIXITY.sha256` or `site/`, against a fingerprint stored by 0.4.1.
  Convert again to record a new one.
- **Export over an existing directory now deletes files.** In 0.4 it was
  additive. Stale collection files, media files not in the database, and
  the README.md and schema.yaml of a container left empty are deleted.
  Before deleting anything, export checks that the directory matches the
  fingerprint the database stored for it; if it does not (or none is
  stored), it refuses and names the files. Convert the directory into the
  database first, or remove the files.
- **Exporting a 0.4 database over an existing directory may need a
  rebuild.** A 0.4 database has no stored layout, so under the default
  layout an export that would move or delete anything (for example,
  flattening `mail/email.jsonl` and deleting `mail/README.md`) is refused.
  Rebuild it with `arkiv convert DIR`, or choose `--flat` or `--nested`
  (the fingerprint check still applies). Exporting into a new directory
  is unaffected.
- **Pruning requires an arkiv README.** Writing into a directory whose
  README.md has no `contents` key (a hand-written one) deletes nothing.
- **`write_archive` checks its arguments.** `name`, `description`, and
  `generator` must be non-empty strings; a typo in `Collection.fields` is
  an error rather than silently dropped.
- **Writers refuse `media`, `site`, and case-colliding collection
  names.** Such a 0.2 archive still imports (with a warning) but exports
  only after the collection is renamed.
- **The 0.4.1 known issues are resolved** (see Fixed).

## [0.4.1] - 2026-10-21

A hardening release from the 2026-10-21 full review
(`docs/reviews/2026-10-21-full-review.md`): untrusted bundles and archives
can no longer read or write outside themselves or exhaust memory,
`arkiv convert` no longer destroys records, and malformed archives,
bundles, and JSONL files report a clean error instead of a traceback
(for crafted databases, only colliding asset rows are covered so far;
see Known issues). No on-disk structure changes; `arkiv_format` stays
`"0.2"`.

### Security

- S1: README `contents` entries (and `schema.yaml`, nested README files,
  and the archive's own `README.md`) that are absolute, contain `..` or a
  backslash, or resolve outside the archive are refused, so a crafted
  archive can no longer import arbitrary `.jsonl` files, or the text of
  any host file, from the host.
- S2: symlinks under `media/` (including a symlinked `media/` itself) are
  never followed or imported, so host files cannot land in the database
  and then in exported bundles. Directory import, the source fingerprint,
  and `pack_bundle` now share one walk (`iter_source_files`).
- S3: tar bundles are read with bounded headers: GNU long-name and pax
  headers over 1 MiB, or chained deeper than 8, are refused before they
  are read into memory, and sparse members are refused. A 65 KB archive
  no longer needs hundreds of MiB, and `unpack_bundle` is bounded too.
- S4: a database path containing `#`, `?`, or `%` (or non-ASCII
  characters, or spaces) opens the file it names when opened read-only,
  instead of opening, and creating, a different file.
- S5: duplicate tar and zip members are refused on unpack, as are tar
  hard and symbolic links, FIFOs, and devices, so `iter_jsonl` and
  `convert` can no longer disagree about an archive's content. Names
  that differ only in case or Unicode normalization (`records.jsonl` and
  `Records.jsonl`) count as duplicates, since a case-insensitive
  filesystem (APFS, NTFS) stores them as one file.
- S6: MCP `sql_query` aborts after 10 seconds (an infinite recursive CTE
  no longer hangs the server) and cuts any text or blob cell over 100000
  characters.
- S7: asset rows in a crafted database can no longer overwrite
  `README.md`, `*.jsonl`, or other non-media files on export; only
  canonical paths under `media/` are written, checked on the resolved
  path.

### Fixed

- L1: `arkiv convert <dir>` after MCP `write_record` no longer silently
  deletes the written records; it refuses and names the export command.
- L2: reconverting a directory into its existing database rebuilds it
  from scratch, so collections, README text, and schema descriptions
  removed from the directory are gone from the database too, and
  `status` no longer reports `in_sync` over stale content.
- L3: records with a wrongly typed known field (`"metadata": null` or a
  list, object or array `content`, list `mimetype`, boolean `content`)
  no longer crash the import with a traceback or store `"1"`.
- L4: a high-cardinality key's example is stored apart from its
  enumerated `values`, so it is no longer written back as a bogus
  curated `values: [id-0]`; a stale `values` from an earlier export heals
  on the next convert and export.
- C1: following the guard's advice (`arkiv convert x.db x`) now clears
  it; a full db-to-directory export records the directory and resets the
  unexported-writes counter.
- C5: a UTF-8 byte order mark no longer drops the first record of a
  JSONL file, in `parse_jsonl`, in the bundle readers, and in
  `arkiv detect` and `arkiv fix` (which keeps the mark when it rewrites
  the file).
- C6: zip packing no longer fails on a member of 2 GiB or more
  (`pack_bundle` declares each member's size up front so zipfile switches
  to zip64 for members over 2 GiB), and `write_bundle` and `pack_bundle`
  write atomically, so a failure leaves no partial bundle behind.
- C7: corrupt, truncated, or encrypted bundles, and files that are not
  the archive their extension claims (a non-zip named `.zip`), report a
  clean `ValueError` instead of a traceback (`zlib.error`,
  `NotImplementedError`, `RuntimeError`, `EOFError`, `BadZipFile`,
  `tarfile.ReadError`), in `unpack_bundle` and in `open_member` and
  `iter_jsonl`, and `peek_jsonl` returns `None` as documented.
- C11: `write_bundle` refuses member names that collide after
  normalization (`a/b`, `a//b`, `./a/b`) instead of writing duplicates.
- C12: `records_to_jsonl` and `Record.to_json` write non-finite floats as
  the strings `"nan"`, `"inf"`, `"-inf"` instead of the non-JSON `NaN`.
- C13: `pack_bundle` builds tar member names as POSIX paths, so they are
  not backslashed on Windows.
- Malformed archives no longer end in a traceback. Invalid YAML in README
  frontmatter (in the archive or stored in a database) or in
  `schema.yaml`, a README `contents` that is not a list, and, on export,
  asset rows that cannot both be written (`media/a` and `media/a/b`)
  report `Error: ...`. A `metadata_keys:` with no value, wrongly typed
  `schema.yaml` fields, and a `README.md` or `schema.yaml` that is a
  directory now import cleanly (see Changed).
- On Python 3.8 to 3.10, one query (MCP `sql_query`, `arkiv query`,
  `Database.query`) no longer leaves the connection denying every later
  statement, so `get_schema`, `get_manifest`, and `write_record` keep
  working after it. Several statements in one query are a clean error
  instead of a `sqlite3.Warning` traceback.

### Changed

- `arkiv convert` into an existing database now rebuilds it from scratch
  (built in a temp file and moved into place, so a failed build leaves
  the previous database untouched).
- It refuses to rebuild over unexported writes, naming the command that
  exports them first.
- A full export into a directory (any directory, not only the source
  archive; not `--since`/`--until`) clears that guard.
- Exporting from a read-only or locked database now succeeds, with a
  warning that the unexported-writes guard stays set.
- `arkiv convert` refuses to replace an existing SQLite file that is not
  an arkiv database (no `records` table).
- A rebuilt database keeps the mode of the file it replaces; a new one
  follows the umask; a symlinked `arkiv.db` stays a symlink. Bundles
  written by `write_bundle` and `pack_bundle` follow the same policy (one
  shared helper): a replaced bundle keeps its mode, a symlinked bundle
  has its target replaced, a missing output directory is a clean error,
  and the temp file is a short `.arkiv-*` name, so a long output name no
  longer overflows the filesystem's name limit. The umask is no longer
  read by setting it.
- `arkiv query` (and `mcp`) on a directory with no README and no JSONL
  now errors, as `arkiv convert` already did.
- Wrongly typed known fields move into `metadata` under their own name
  instead of failing or being coerced.
- Hidden (dot-prefixed) files under `media/` are no longer stored in the
  database, matching what bundles already did.
- README `contents` paths with `..` are refused even when they stay
  inside the archive.
- Bundles are refused on unpack when a member name contains `..`, is
  absolute, or uses backslashes; when a member is duplicated; when a tar
  member is a link, special file, or sparse file; and when tar headers
  are oversized or chained. `write_bundle` refuses the member names that
  unpack would refuse, names holding NUL (which zipfile truncates), and
  names that collide ignoring case or Unicode normalization; it still
  writes each name with its own case.
- MCP `sql_query` has a time limit and a cell-size limit; a cut cell is
  reported as `cells_truncated`.
- `get_schema` entries may carry `example` for high-cardinality keys.
  Older databases are migrated when opened writable and read as `null`
  when opened read-only.
- A README `contents` that is not a list (a number, a mapping, a bare
  string, which 0.4.0 iterated character by character) is an error; a
  null `contents` is empty.
- Wrongly typed `schema.yaml` fields are dropped as if absent: a
  `description` or `type` that is not a string, a `count` or
  `record_count` that is not an integer, a `values` that is not a list.
- A `README.md` or `schema.yaml` that is a directory is ignored.
- A directory holding only empty `.jsonl` files now converts to 0
  records (0.4.0 errored).
- A bundle with no README and no JSONL now errors (0.4.0 produced an
  empty database).
- In a directory with no README, symlinked root `*.jsonl` files are now
  skipped (0.4.0 imported them via glob).
- `write_bundle` writes normalized member names (`./a` becomes `a`).
- `get_schema` now gives `values: []` plus `example` for a
  high-cardinality key, which used to return `values: [example]`.
- Test coverage now measures the CLI subprocesses (`coverage>=7.10` in
  the dev extra).

### Known issues

- Enumerated `values` discovered by one export are treated as curated on
  the next import, so they do not update when the data gains new values;
  a curated marker in `schema.yaml` is planned for 0.5.0.
- A crafted database can still make export end in a traceback (a
  non-list `contents` or non-string `contents[].path` in its stored
  README, a BLOB `readme_body` or record `content`); these are handled in
  the 0.5.0 export split. Colliding asset rows are already a clean error.

## [0.4.0] - 2026-10-18

A bundle I/O layer for tools that write and read arkiv archives, so the
`*-memex` archives can stop carrying their own copies of the zip/tar
plumbing (six near-identical copies, with divergent bugs).

### Added

- `write_bundle(path, members)`: write named in-memory members as a
  directory, `.zip`, or `.tar.gz` (by extension), creating parent
  directories. Byte-reproducible: sorted members, fixed timestamps and
  modes, no owner identity, and no output file name in the gzip header.
  Member names that are absolute or climb out of the archive are rejected.
- `records_to_jsonl(records)`: UTF-8 JSONL bytes (`ensure_ascii=False`,
  non-JSON values via `str`).
- `open_member(path, member)`, `iter_jsonl(path, member)`,
  `peek_jsonl(path, member)`: stream one member out of a directory, zip,
  tar.gz, or bare `.jsonl` / `.jsonl.gz` without extracting. A missing
  member raises `FileNotFoundError` uniformly (tar link members are
  refused the same way); blank, malformed, and non-object lines are
  skipped; `peek_jsonl` returns `None` for absent or unreadable input.
- Streaming reads treat bundles as untrusted: `open_member` / `iter_jsonl`
  cap the decompressed bytes read (`max_bytes`, default 8 GiB, refusing
  zip/tar members whose declared size is over it upfront and bounding
  gzip streams as they decompress) and the length of one JSONL line
  (`max_line_chars`, default 64 Mi characters), raising `ValueError`
  instead of buffering. `peek_jsonl` reads within a 64 MiB budget. A
  directory-bundle member that is a symlink, or resolves outside the
  archive, is refused, and `write_bundle` will not write through one.
  Finding a tar.gz member streams the archive (stopping at the first
  match, with an entry cap and every header and skipped byte charged to
  `max_bytes`) instead of `getmember()`, which parses all headers first.
- `bundle_format(path)`: classify a path as `dir`, `zip`, `tar.gz`,
  `jsonl`, or `jsonl.gz`.
- All of the above, plus `pack_bundle`, `unpack_bundle`, and `is_bundle`,
  are exported from the package root.

### Fixed

- `pack_bundle` and the source fingerprint dropped every `.db` /
  `.sqlite` / `.sqlite3` file at any depth, so a database file that is
  *content* (an EHR export's `media/viewer.db`) silently vanished from
  bundles. Only the derived database at the archive root is skipped now;
  both paths share one rule, `arkiv.bundle.is_source_path`.

### Changed

- The package ships a `py.typed` marker, so type checkers use its
  annotations instead of treating it as untyped.
- The sdist is built from an explicit allowlist; earlier sdists included
  untracked local tool configuration (`.claude/settings.local.json`).
- `pack_bundle` output is now byte-reproducible as well (it previously
  stamped on-disk mtimes, the packer's uid/gid, and the wall clock into
  the gzip header).

## [0.3.0] - 2026-06-05

Hardening and feature release driven by a multi-agent review
(`docs/reviews/2026-06-04-multi-agent-review.md`). Closes all five HIGH
findings plus a long tail of medium/low issues: a lossy `media/`
roundtrip, silent collection-collision data loss, timezone-wrong
sorting and slicing, missing divergence detection, and MCP/bundle
safety gaps. The test suite grew from 305 to 390.

**Potentially breaking:** the MCP `sql_query` tool now returns an object
`{rows, row_count, truncated}` instead of a bare array; timestamps are
normalized to UTC in the database `timestamp` column on import (the
exact original is preserved in `timestamp_original` and written back on
export); and importing two collections that resolve to the same name now
raises a clear error instead of silently overwriting one.

### Security

- The MCP `sql_query` tool now caps how many rows it returns to the LLM
  (default 1000, fetched bounded) and reports `{rows, row_count, truncated}`
  with a paging note, so a broad `SELECT` cannot exfiltrate or exhaust
  memory on the whole archive in one call. The CLI `arkiv query` is
  unchanged (a deliberate terminal query, returns a bare array).
- Bundle extraction (`unpack_bundle`) now bounds the entry count and total
  uncompressed size (read from archive metadata before extracting) to
  resist zip/tar bombs, and its path-escape check uses proper containment
  (`relative_to`) instead of a string prefix, closing a sibling-prefix
  bypass (`/tmp/out` vs `/tmp/out-evil`).
- The auto-db rebuild (added for directory freshness) no longer destroys a
  database that holds unexported `--writable` writes. If the directory
  changed but `arkiv.db` has pending `write_record` inserts, `query`/`mcp`
  now raise an actionable error (export or delete first) instead of
  silently unlinking the database and losing the writes.
- Source-directory walks (`iter_source_files`, used by fingerprinting and
  `arkiv status`, and `pack_bundle`) no longer follow symlinks. An archive
  from an untrusted source could otherwise point a symlink at `/dev/zero`
  (memory-exhaustion DoS) or a file outside the archive (read into the
  fingerprint or a bundle). Symlinks are not part of the canonical
  directory form.

### Added

- `arkiv status <dir>` reports whether an archive directory and its
  `arkiv.db` are in sync. A directory-to-db conversion now records a
  content fingerprint (`_metadata['source_fingerprint']`) over the README,
  schema.yaml, JSONL collections, and the media/ subtree, and resets an
  insert-since-convert counter that `insert_record` (the `--writable`
  path) bumps. `status` recomputes the fingerprint and reports in sync,
  directory modified since last convert, or N database writes not yet
  exported. This implements the divergence detection that PHILOSOPHY.md
  described but the tool did not provide.
- Binary assets are now carried through the database form. A new
  `_assets` table stores the bytes of the `media/` subtree, so a
  `directory -> db -> directory` roundtrip (and the round trip through a
  `.zip`/`.tar.gz` bundle) reconstructs `media/` byte-for-byte. Previously
  the database stored only the `file://media/...` URI string, so a
  db-to-directory export silently dropped every binary asset and left the
  surviving URI dangling, breaking the "isomorphic peers, lossless
  conversion" promise. Databases produced before this table tolerate its
  absence on export.

### Fixed

- `get_schema()` (and the MCP `get_schema` tool) now include `record_count`
  per collection, matching the documented return shape in SPEC 3.2;
  previously the field was specified but never populated.
- `export()` now stamps `generator` (`arkiv v<version>`) and `datetime`
  (the export time, ISO 8601 UTC) on the archive README, so a fresh export
  is self-describing even when the database carried no stored frontmatter.
- Doc/help fixes: the `Readme` docstring no longer says "ECHO-compliant"
  (and lists `arkiv_format` among known keys); the `query`/`mcp` argument
  help notes that a directory or `.jsonl` file is accepted (auto-creating
  `arkiv.db`); SPEC `get_manifest` no longer claims a `"<collection>/"`
  `file` form the manifest cannot emit.
- Schema discovery now records a metadata key's `type` from its first
  non-null occurrence (consistent with the `example` field), matching
  SPEC 2.3. Previously the LAST type won, so a string-then-number key
  reported `type=number` while `example` stayed the first string, the two
  describing different records; a leading `null` also no longer locks a
  key's type to `null` when a real value follows.
- An unknown top-level field that collides with a key already inside
  `metadata` no longer clobbers the structured value: the explicit
  `metadata` value wins, and `arkiv detect` warns about the collision.
  Previously the top-level value silently overwrote the metadata key.
- Timestamps are normalized to canonical UTC on import, so
  `ORDER BY timestamp` and `--since`/`--until` are now chronologically
  correct across timezone offsets and precisions. Previously timestamps
  were compared lexicographically, so `2024-01-01T08:00:00-05:00` (really
  13:00Z) sorted before `...T08:00:00Z` (08:00Z), and temporal slices
  dropped or included boundary records incorrectly. The exact original
  string is preserved in a new `records.timestamp_original` column and
  written back on export, so the directory form stays lossless; naive
  (zoneless) timestamps are left untouched. A migration adds the column to
  pre-existing databases.
- The auto-created `arkiv.db` used by `arkiv query` and `arkiv mcp` on a
  directory is now rebuilt when any source file is newer than the cache.
  Previously the stale cache was reused with no freshness check, so a query
  after editing a JSONL file returned outdated records, contradicting "the
  directory form is authoritative".
- `pack_bundle` no longer sweeps derived database files
  (`.db`/`.sqlite`/`.sqlite3`) or dot-prefixed entries (e.g. `.git`,
  `.DS_Store`) into a transport bundle. A bundle serializes the directory
  form, not its regenerable cache or hidden noise.
- Read-only SQL queries may now use `WITH RECURSIVE`. The authorizer
  denied the recursion step (`SQLITE_RECURSIVE`) even though `query()`
  admits the `WITH` prefix, so recursive CTEs (e.g. walking a parent
  chain stored in metadata) failed with "not authorized".
- A high-cardinality metadata key whose first observed value is falsy
  (`0`, `""`, `false`) no longer has its `example` dropped from the data
  dictionary. `_save_schema_entries` used a truthiness test where it
  needed `is not None`.
- `schema`, `info`, `detect`, and `fix` now recognize `.sqlite` and
  `.sqlite3` databases, consistent with `convert`/`query`/`mcp`.
  Previously these treated such a file as JSONL and failed with a cryptic
  UTF-8 decode error.
- Importing an archive whose README lists two collections that resolve to
  the same name (a flat `data.jsonl` and a nested `data/`, or two
  `contents` entries with the same stem) now raises a clear error naming
  both sources, instead of silently destroying the first via
  replace-on-import.

### Changed

- SPEC.md: collection identity must be unique within an archive; added a
  note that merging archives is a directory-level operation (concatenate
  JSONL, reconcile by hand) rather than a `convert` mode.

### Documentation

- Propagated the 0.2.0 `import`/`export` to `convert` rename through
  `docs/PHILOSOPHY.md`, `SPEC.md`, and the `bundle.py` module docstring,
  which still presented the removed CLI commands as working. The
  divergence-detection note now states plainly that `arkiv status` is not
  yet implemented.

## [0.2.0] - 2026-04-09

This release unifies the CLI mental model around a single `convert`
subcommand. The two forms (directory and database) are isomorphic
peers, and the CLI now reflects that.

### Removed

- **Breaking:** `arkiv import` and `arkiv export` subcommands are gone.
  Both are replaced by `arkiv convert`, which auto-detects direction
  from the input type. There are no backwards-compat aliases.

### Added

- `arkiv convert INPUT [OUTPUT]` subcommand with auto-detected direction:
  `.db` / `.sqlite` / `.sqlite3` input produces a directory (or bundle if
  the output ends in `.zip` / `.tar.gz` / `.tgz`); any other input
  (directory, `.jsonl`, `.md`, bundle) produces a database.
- Smart output defaults: `arkiv convert ./archive/` writes `arkiv.db`
  inside the directory (refresh in place); `arkiv convert archive.db`
  writes a directory at `./exported/`.
- `arkiv query` and `arkiv mcp` accept a directory or `.jsonl` file as
  input, auto-creating an `arkiv.db` (or sibling `{stem}.db`) on first
  use. Removes the friction of explicit conversion before querying.
- Bundle support throughout `convert`: pack a directory into `.zip` or
  `.tar.gz`, unpack a bundle into a database, all in one command.
- Schema discovery now flattens nested metadata objects into dotted leaf
  keys. `{"conv": {"model": "gpt-4"}}` produces a schema entry
  `conv.model` rather than a single `conv` entry of type `object`. Arrays
  stay opaque (no `tags.0` synthesis). Empty nested dicts produce no
  entries. Documented in SPEC.md 2.1.1.
- `docs/PHILOSOPHY.md`: companion document articulating the two-axis
  durability model (longecho for time, arkiv for complexity), the
  durability stack, and why bundles are transport rather than a third
  form.
- `--nested`, `--since`, `--until` flags on `convert` (apply only when
  producing a directory; using them with database output is a hard error).

### Changed

- `arkiv query bundle.zip` and `arkiv mcp bundle.zip` now reject bundle
  input with a clear error directing the user to `arkiv convert` first.
  Bundles are transport containers, not working formats. This matches
  longecho's stance: archives are recognized as durable but not
  traversed in place.
- SPEC.md Part 4 restructured around the ecosystem-roles model:
  producers (toolkits), arkiv (interchange), longecho (compliance),
  consumers. Includes the durability stack diagram and the
  regenerability principle.
- README.md Quick Start now leads with `arkiv query ./my-archive/`
  rather than the import-then-query workflow.

### Documentation

- `arkiv_format` field in README frontmatter is now bumped to `"0.2"`
  on every export, signaling support for nested archives,
  schema-in-README sentinels, and dotted schema paths.
- `arkiv_format` is informational; older readers degrade gracefully
  by ignoring unknown frontmatter and unknown sentinel comments.

## [0.1.2] - 2026-04-08

Hardening release. Addresses important findings from a code review of
the 0.1.1 export pipeline.

### Added

- `Database.refresh_schema(collection)` recomputes the `_schema` table
  from current records. `insert_record` does not update the schema by
  design (the write path stays O(1)); call `refresh_schema` after a
  batch of writes to bring the pre-computed schema back in sync.
- `_validate_collection_name` now rejects empty and whitespace-only
  names (would have produced a file literally named `.jsonl`).
- New `heading` parameter on `render_schema_summary` and
  `render_schema_detail`. Replaces the brittle index-arithmetic that
  was chopping sentinels off the rendered output and re-wrapping with a
  heading.
- `discover_schema_from_metadata(iter)` shared core, with
  `discover_schema(path)` as a thin wrapper. Lets `refresh_schema`
  reuse the discovery logic without writing a temp JSONL file.

### Changed

- `insert_record` and the `write_record` MCP tool now reject non-dict
  metadata. Previously a list, string, or number would be silently
  stored as JSON, producing records that crash `discover_schema` on
  re-import. The MCP tool returns structured JSON errors instead of
  raising.
- `build_time_filter` and `increment_iso_prefix` validate their input.
  A regex-based parser rejects malformed prefixes (`"garbage"`,
  `"2024-13"`, `"2024-02-30"`) before dispatching to the increment
  logic. Full timestamps with `T` bypass strict date validation and
  are compared lexicographically by SQLite.
- `inject_schema_block` now requires sentinels on their own line
  (line-anchored with `re.MULTILINE`). A sentinel-looking string
  embedded in prose (e.g., inside backticks discussing arkiv) is no
  longer matched as a real sentinel, so documentation READMEs are not
  corrupted on export.

### Documentation

- 13 doc drift items fixed across SPEC.md, README.md, and CLAUDE.md.
  `import_readme` nested archive recursion documented; `export()`
  parameters described; `arkiv_format` clarified relative to package
  version; `get_manifest` return shape documented; "Why JSONL as
  canonical?" renamed to "Why JSONL as the durable layer?" to align
  with the two-interconvertible-forms principle.

## [0.1.1] - 2026-04-08

Hotfix release for three critical bugs in the 0.1.0 export pipeline.

### Fixed

- `inject_schema_block` no longer crashes on backslash-digit sequences
  in schema content (e.g., `\1` in a description). `re.sub` treats the
  replacement string as a regex template; any backref reference raised
  `re.error`. Fixed by passing a callable replacement. Also added
  `count=1` to defend against stray sentinels in user prose.
- Flat export now validates collection names. Previously
  `_validate_collection_name` was only called in the nested branch, so
  a collection named `"../pwn"` or `"/tmp/x"` could write files outside
  the output directory. Validation is now called in `import_jsonl` (so
  bad names can't reach the DB) and unconditionally in `export()` (so
  bad names that did reach the DB are caught before any file write).
- `str.removesuffix()` was used in `database.py` but is Python 3.9+,
  while `pyproject.toml` declared `requires-python = ">=3.8"`. Replaced
  with a `_collection_name_from_path` helper that uses `endswith` +
  slicing. The 3.8 floor is now honest.

### Documentation

- 4 documentation blockers fixed: SPEC.md and CLAUDE.md now correctly
  describe `write_record()` as a 4th MCP tool available with
  `--writable`, README.md MCP tools table includes the writable mode,
  and the "MCP server exposes 3 tools" claim has been updated.

## [0.1.0] - 2026-04-07

Initial PyPI release.

### Added

- Universal record format: JSONL files where each line is a JSON object
  with five optional conventional fields (`mimetype`, `uri`, `content`,
  `timestamp`, `metadata`). Unknown top-level fields are merged into
  `metadata` on import.
- Archive directory format: `README.md` (YAML frontmatter +
  human-readable body) plus `schema.yaml` (auto-generated data
  dictionary) plus one or more `.jsonl` files (collections).
- SQLite query layer: `arkiv import` converts a directory into a single
  `.db` file with `records`, `_schema`, and `_metadata` tables. Lossless
  roundtrip via `arkiv export`.
- MCP server: three read-only tools (`get_manifest`, `get_schema`,
  `sql_query`) over stdio. `--writable` flag adds a fourth tool,
  `write_record`, for append-only inserts.
- CLI: `import`, `export`, `schema`, `query`, `info`, `detect`, `fix`,
  `mcp`. Full reference in SPEC.md 3.3.
- Schema-in-README: exported READMEs include auto-generated markdown
  tables describing each collection's metadata keys, wrapped in
  `<!-- arkiv:schema:begin -->` / `<!-- arkiv:schema:end -->` sentinel
  comments. User prose outside sentinels is preserved across re-exports.
- Nested export (`--nested`): one subdirectory per collection, each
  with its own README.md and schema.yaml. Each subdirectory is
  independently longecho-compliant.
- Temporal slicing (`--since`, `--until`): time-bounded exports with
  two-pass schema recomputation. Records without timestamps always
  pass (permissive).
- SQLite read-only enforcement: prefix check (`SELECT` / `WITH` only)
  plus `sqlite3.set_authorizer` for engine-level write rejection.
  Defends against multi-statement injection.
- Durable formats throughout: stdlib JSON / YAML / SQLite, no exotic
  dependencies.
