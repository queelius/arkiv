# arkiv: Universal Record Format

**Format Version:** 0.3
**Specification Status:** Draft

---

## Purpose

arkiv is a universal personal data format. It defines:

1. **A record format** -- one JSON object per line, all fields optional, JSONL storage
2. **An archive format** -- a directory with README.md, schema.yaml, and JSONL files
3. **A schema convention** -- auto-discovered data dictionary with optional curation

arkiv also provides a reference implementation with a SQLite query layer, CLI, library, and MCP server. These are described separately in [Part 3](#part-3-reference-implementation) and are not required to produce or consume arkiv archives.

arkiv is not specific to any application. It is a general-purpose format for personal data sovereignty, archival, and interchange.

## Conventions

The key words "MUST", "MUST NOT", "REQUIRED", "SHALL", "SHALL NOT", "SHOULD", "SHOULD NOT", "RECOMMENDED", "MAY", and "OPTIONAL" in this document are to be interpreted as described in [RFC 2119](https://www.rfc-editor.org/rfc/rfc2119) and [RFC 8174](https://www.rfc-editor.org/rfc/rfc8174) when, and only when, they appear in all capitals.

[Part 1](#part-1-the-format) (the format) and [Part 2](#part-2-schema-discovery-algorithm) (schema discovery) are **normative**. [Part 3](#part-3-reference-implementation) (the reference implementation) and [Part 4](#part-4-ecosystem) (the ecosystem) are **informative**: they describe one implementation and how it fits with other tools, and impose no requirements.

Terms used in the normative parts:

- A **writer** is any program that produces an archive directory or bundle (an exporter, `arkiv convert`, the `write_archive` function).
- A **reader** is any program that imports or interprets an archive.
- A **collection** is one JSONL file of records, as defined in [1.2](#collections).
- A **container** is a directory inside the archive whose collections are listed by its own README (see [1.2](#containers)).

---

## Design Principles

1. **Permissive input, best-effort processing.** Any valid JSON object is a valid record. Accept everything, preserve everything, process what you can.
2. **The directory is the archive.** README.md, schema.yaml, the JSONL files, and `media/` are the archive. A database built from them is a derived, regenerable view. In normal use the two stay in sync via `arkiv convert`. If they diverge, the directory form is authoritative.
3. **Standards over conventions.** MIME types (not custom type enums), URIs (not custom path formats), RFC 3339 / ISO 8601 (not custom date formats), SQL (not a custom query language).
4. **Document-oriented, not relational.** Each record is a self-contained resource. Denormalize at export time from relational sources.
5. **No required fields.** The format imposes no schema. Metadata is freeform JSON. Applications decide what fields they need.

---

# Part 1: The Format

This part fully specifies the arkiv format. It is sufficient to produce and consume arkiv archives without the reference implementation or any specific programming language.

## 1.1 Record Format

Each line in a JSONL file is one record. A JSONL file MUST be UTF-8. A reader MUST ignore a leading UTF-8 byte order mark. A record is a JSON object with these conventional top-level fields:

| Field | Type | Description |
|-------|------|-------------|
| `mimetype` | string | Standard MIME type (`text/plain`, `audio/wav`, `image/jpeg`, etc.) |
| `uri` | string | URI reference (`file://`, `http://`, `s3://`, `data:`, etc.) |
| `content` | string | Inline text content |
| `timestamp` | string | A date or date-time; see [Timestamps](#timestamps) |
| `metadata` | object | Freeform JSON -- everything domain-specific |

**All fields are optional.** A record with only `metadata` is valid. A record with only `content` is valid. An empty object `{}` is valid.

These five fields are the **known fields**. Any other top-level key is an **unknown field**. A reader SHOULD merge unknown fields into `metadata` on import, preserving the original data while normalizing the structure. If an unknown top-level field collides with a key already present inside `metadata`, the explicit `metadata` value MUST win: the structured value is authoritative and is not clobbered by a stray top-level field of the same name.

A known field with a value of the wrong type (a `metadata` that is not an object, or a `mimetype`, `uri`, `content`, or `timestamp` that is not a string) MUST be treated as an unknown field and moved into `metadata` under its own name. A `null` known field is the same as an absent one.

A writer MUST write strict JSON (RFC 8259). Values JSON cannot represent (`NaN`, `Infinity`) MUST NOT appear; a writer SHOULD write them as the strings `"nan"`, `"inf"`, `"-inf"`.

### Timestamps

A `timestamp` is either **zoned** or not.

A zoned timestamp is an [RFC 3339](https://www.rfc-editor.org/rfc/rfc3339) `date-time`, with these relaxations and limits:

- a single space MAY replace the `T` between date and time (what many languages print by default);
- the fraction of a second MAY have 1 to 9 digits (a value with 10 or more is not zoned);
- the zone is `Z`, `z`, or `+HH:MM` / `-HH:MM`;
- the separator is `T` or a space only (a lowercase `t` is not accepted), the seconds field is `00` to `59` (no leap second), and the instant MUST fall between years 0001 and 9999 once converted to UTC.

Examples: `2024-01-15T10:30:00Z`, `2024-01-15 10:30:00.5+01:00`, `2024-01-15T10:30:00.123456789-05:00`.

The **canonical form** of a zoned timestamp is its instant in UTC, written as `YYYY-MM-DDTHH:MM:SS.ffffffZ`: always six fraction digits, always `Z`. Fraction digits beyond six are truncated, not rounded. In canonical form, string order equals chronological order.

- A reader that orders, compares, or filters timestamps MUST compare zoned timestamps in canonical form. Bounds given by a user (such as `--since` and `--until`) MUST be normalized the same way before comparison.
- A reader MUST NOT change the `timestamp` string written in the directory form. A round trip through any other form MUST give back the exact original string.
- Any other value (a naive date-time such as `2024-01-15T10:30:00`, a date such as `2024-01-15`, an ISO 8601 basic-format value such as `20240115T103000Z`, an offset without a colon such as `+0500`, a time without seconds) is not zoned. A reader MUST keep it as given and MUST NOT invent a zone for it. Such values are outside the canonical form, and their order relative to zoned timestamps is undefined.
- A writer SHOULD write zoned timestamps.

### Content encoding

The `content` field holds inline text. It is always a UTF-8 string. arkiv does not specify a convention for binary content encoding; use `uri` to reference binary resources instead.

### Invariant: one record = one resource = one mimetype

If both `content` and `uri` are present, they refer to the same resource -- `content` is the resource inlined, `uri` is where it lives. Derived representations (e.g., a transcript of an audio file) belong in `metadata`, not as a second record or second mimetype.

### Error handling

Lines that are not valid JSON SHOULD be silently skipped. JSON values that are not objects (arrays, strings, numbers) SHOULD be silently skipped. A reader MUST NOT fail on a malformed record: best-effort processing is a design principle.

### Examples

**Conversation message:**
```jsonl
{"mimetype": "text/plain", "uri": "https://chatgpt.com/c/abc123", "content": "I think the key insight is that category theory gives you a language for talking about structure.", "timestamp": "2023-05-14T10:30:00Z", "metadata": {"conversation_id": "abc123", "role": "user", "source": "chatgpt"}}
```

**Audio with transcript in metadata:**
```jsonl
{"mimetype": "audio/wav", "uri": "file://media/podcast-001.wav", "timestamp": "2024-01-15", "metadata": {"transcript": "Welcome to today's discussion...", "duration": 45.2}}
```

**Bare metadata (a fact):**
```jsonl
{"metadata": {"relationship": "married to Sarah", "since": "2005"}}
```

**Minimal text:**
```jsonl
{"content": "Trust the future."}
```

---

## 1.2 Archive Structure

An arkiv archive is a directory:

```
archive/
├── README.md           # Archive identity (YAML frontmatter + markdown body)
├── schema.yaml         # Data dictionary (auto-generated, hand-curatable)
├── conversations.jsonl # Collection: one JSONL file per logical group
├── bookmarks.jsonl     # Collection
├── media/              # Files records refer to (audio, images, documents)
│   ├── audio/podcast-001.wav
│   └── photos/photo.jpg
└── arkiv.db            # Optional: SQLite view (derived, regenerable)
```

Collections may also sit in **containers**, one subdirectory each with its own README.md and schema.yaml:

```
archive/
├── README.md           # Top-level archive identity; lists the containers
├── schema.yaml         # Data dictionary for every collection
├── conversations/      # A container
│   ├── README.md       # Lists conversations.jsonl
│   ├── schema.yaml
│   └── conversations.jsonl
└── bookmarks/
    ├── README.md
    ├── schema.yaml
    └── bookmarks.jsonl
```

Both layouts are the same archive to a reader. A writer that re-exports an archive SHOULD keep each collection at the path it was read from.

A writer SHOULD produce a complete archive:

- a `README.md` with the frontmatter of [1.3](#13-readmemd-archive-identity), whose `contents` lists every collection (or every container) with its description;
- a `schema.yaml` in the shape of [1.4](#14-schemayaml-data-dictionary), and one in each container;
- one UTF-8 JSONL file per collection, holding records as in [1.1](#11-record-format); a collection with no records is an empty file;
- the files records refer to, under `media/`.

The reference implementation's `write_archive` ([3.4](#34-library-api)) writes exactly this.

### The directory and the database

The directory form is the archive. A database (or any other index) built from it is a derived, regenerable view: deleting it loses nothing, and rebuilding it from the directory gives the same data. If the two diverge, the directory form is authoritative.

There is one exception. An implementation MAY accept writes into the database form (the reference implementation does, with `arkiv mcp --writable`). Such writes exist only in the database until they are exported into a directory. An implementation that accepts them MUST NOT rebuild the database from the directory while it holds writes not yet exported.

### Collections

Which `.jsonl` files are collections is decided by one rule:

1. If the root README.md has frontmatter with a `contents` key, `contents` is authoritative. Each entry whose `path` names a `.jsonl` file is a collection, in listed order. Each entry whose `path` names a directory is a container, expanded in place (see [Containers](#containers)). An explicit empty list (or `null`) means the archive has no collections.
2. Otherwise (no README, or a README without `contents`), every regular `*.jsonl` file directly in the archive root is a collection, in name order.

Further rules:

- The `.jsonl` suffix is matched case-sensitively: `DATA.JSONL` is not a collection.
- An entry that names anything else (a `notes.pdf`, a link to `schema.yaml`, a `.jsonl.gz` file, a missing path that does not end in `.jsonl`) is information for readers. A reader MUST NOT import it as a collection and MUST keep it in `contents` on re-export.
- An entry ending in `.jsonl` whose file is missing names a collection that is gone. It is not imported, and a writer drops it from `contents` on re-export.
- `contents` MUST be a list. An entry is a mapping with a `path` and MAY carry a `description` and other keys; a reader MUST keep every key of an entry on re-export. An entry without a `path` is ignored.
- Compressed collections (`.jsonl.gz`) are not part of the directory form.
- Hidden files (names starting with `.`) and symbolic links are never collections when scanning.

### Containers

A container is a directory named by a root `contents` entry. Its own README.md lists its collections by the same rule: its `contents` `.jsonl` entries, in order, with paths relative to the container. A container with no README, or with a README that has no `contents`, falls back to its root-level `*.jsonl` files in name order.

Containers nest one level only. A directory entry inside a container's README is kept in its `contents` but is not imported; a reader SHOULD warn about it.

A container's README describes the directory, not a collection: its frontmatter `description` is never a collection's description.

### Paths

Every path in `contents`, and every member name in a bundle, MUST be a relative POSIX path. A reader MUST refuse a path that is absolute, contains a `..` component, a backslash, or a NUL character, or resolves (following symbolic links) outside the archive. A reader MUST also refuse a README.md or schema.yaml that resolves outside the archive. Readers normalize `./a` and `a//b` to `a` and `a/b` before checking; a path ending in `/` names a directory.

A writer MUST write each collection at a path that ends in `<name>.jsonl`, where `<name>` is the collection name, and that does not start with `media/` or `site/`.

### Collection names

A collection's name is its file stem: `conversations.jsonl` is collection `conversations`, and so is `sub/conversations.jsonl`.

A collection name MUST be a non-empty string that is not only whitespace, contains no `/` or `\`, does not start with `.`, and is not an OS-reserved device name (`con`, `prn`, `aux`, `nul`, `com1` to `com9`, `lpt1` to `lpt9`, in any case).

Collection names MUST be unique within an archive. A flat `data.jsonl` and a container's `data/data.jsonl` both resolve to collection `data`, as do two `contents` entries pointing at same-stem files in different directories, or the same file listed twice. A reader MUST treat this as an error rather than overwrite one collection with the other. Rename one source so each collection name is distinct.

The names `media` and `site` are **reserved**: they name directories with a fixed meaning in the archive root. Two names that differ only by case or Unicode normalization (compared after NFC normalization and case folding) collide on macOS and Windows filesystems.

- A writer MUST refuse a reserved collection name and MUST refuse two names that collide this way.
- A reader SHOULD accept both, with a warning, so that older archives still import.

### Media

Files that records refer to, such as audio, images, and documents, live under `media/`. A record refers to one with a `file://media/...` URI and SHOULD give its `mimetype`. The `media/` directory belongs to the archive: a writer that re-exports into the same directory MAY delete files under `media/` that are not in the new media set, so that a deletion upstream sticks.

- Writers SHOULD prefer formats on longecho's durable list, the definition of a format that will still open decades from now. Run `longecho formats` to see it, or read https://queelius.github.io/longecho/spec/. This document does not copy the list.
- Writers SHOULD keep `media/` at most two directory levels deep (`media/<kind>/<file>`). longecho does not inspect deeper directories unless they have their own README, and reports them with a `not-inspected` warning. A content-addressed layout such as `media/ab/cd/<hash>` triggers it.

### Bundles

A bundle is the directory form packed as `.zip` (DEFLATE) or `.tar.gz` (also `.tgz`) for transport. It is a durable file, but it is not self-describing: tools that read directories (longecho, file browsers, people) cannot see inside it.

- A writer SHOULD write the directory form. A bundle meant to be found by such tools SHOULD sit in a directory that has its own README.
- A bundle's member names follow the [path rules](#paths). A reader MUST refuse a bundle with a member that would land outside the target, a link or device member, or two members that collide after normalization (including case and Unicode normalization).
- A bundle carries the directory form only. A writer SHOULD NOT pack a derived database from the archive root (`.db`, `.sqlite`, `.sqlite3`) or hidden (dot-prefixed) entries.

### Files other tools add

Some files in an archive are not records and not written by arkiv. `SHA256SUMS` at an archive root (a checksum list from `longecho seal`, which `sha256sum -c` also reads) and a `site/` directory (from a viewer or `longecho build`) are the known ones.

- They are not collections.
- An existing archive directory is one whose README.md has frontmatter with a `contents` key (even an empty one). A directory with no README.md, or with a hand-written one without `contents`, holds no previous archive: a writer MUST NOT prune it, since nothing says which of its files are collections.
- A writer that re-exports into an existing archive directory MAY delete the previous collection files it no longer writes (those the previous README listed, or the scan found), and MAY prune `media/` as described above. A previous container that is no longer written MAY lose its README.md and schema.yaml, but only when nothing else is left in it. Directories left empty by this pruning MAY be removed. It MUST NOT delete any other file. `site/`, `SHA256SUMS`, a listed `notes.pdf`, and unlisted files all survive. A surviving `SHA256SUMS` then names files that changed or are gone. That is expected: `longecho verify` reports them, and `longecho seal --update` renews the list.

### Merging archives

Merging archives is a directory-level operation. There is no merge mode in `arkiv convert`; to combine two archives, concatenate their JSONL files (`cat a/conversations.jsonl b/conversations.jsonl > merged/conversations.jsonl`) and reconcile any same-named collections by hand before converting. This keeps merge semantics explicit and visible in plain files rather than hidden in tooling.

---

## 1.3 README.md (Archive Identity)

Every arkiv archive SHOULD have a `README.md` with YAML frontmatter. This makes archives self-describing and human-readable. Frontmatter is a YAML mapping between a first line `---` and the next line `---`; the rest of the file is the markdown body.

```markdown
---
name: Alex's mail
description: Email from 2024
datetime: '2026-10-23T00:00:00Z'
generator: mail-memex 0.3.0
uri_scheme: mail-memex
arkiv_format: '0.3'
contents:
- path: email.jsonl
  description: An RFC 2822 email message.
- path: notes.pdf
  description: How this export was made
arkiv_writer: arkiv 0.5.0
---

This is Alex's mail, a personal data archive written by mail-memex 0.3.0 in the arkiv format. Each .jsonl file is one collection, with one JSON object per line, and any text editor can open it; schema.yaml describes the fields.

<!-- arkiv:schema:begin -->
## Collections

| Collection | Records | Keys |
| --- | --- | --- |
| email | 25 | subject, folder, message_id |
<!-- arkiv:schema:end -->
```

Here `email.jsonl` is a collection and `notes.pdf` is information for readers ([1.2](#collections)).

### Frontmatter fields

| Field | Type | Description |
|-------|------|-------------|
| `name` | string | Human-readable name of the archive |
| `description` | string | Brief description |
| `datetime` | string | When the archive was produced (RFC 3339 or ISO 8601) |
| `generator` | string | The tool and version that produced the data, such as `mail-memex 0.3.0` |
| `arkiv_format` | string | Version of this specification the archive follows (`"0.3"`) |
| `contents` | array | The collections and containers (see [1.2](#collections)), each a mapping with `path` and optional `description` |
| `arkiv_writer` | string | The arkiv implementation and version that last wrote these files, such as `arkiv 0.5.0` |
| `uri_scheme` | string | The URI scheme the producer uses in record `uri` values, such as `mail-memex` |

All keys are optional for a reader. Rules for writers and readers:

- A reader MUST preserve unknown keys on a round trip, and every key of every `contents` entry.
- A writer MUST write `arkiv_format: "0.3"`.
- `generator` belongs to the producer. A writer that re-exports an archive MUST keep an existing `generator` as it is, and SHOULD write its own name there only when the archive has none. It SHOULD record itself in `arkiv_writer` instead.
- A writer that re-exports an archive SHOULD keep its stored `datetime`, and stamp the current time only when there is none.
- Frontmatter values SHOULD be plain YAML data (strings, numbers, booleans, null, lists, mappings), so that any YAML reader can load them.

A container's README uses the same format. Its `contents` lists the container's collections relative to the container directory.

### Body

A writer that generates a README body SHOULD open it with a plain-language paragraph: what the archive is, which tool wrote it, and that the `.jsonl` files open in any text editor. The README then works for a reader with none of today's tools.

A writer MAY embed generated schema tables in the body between the lines `<!-- arkiv:schema:begin -->` and `<!-- arkiv:schema:end -->`. On re-export it MUST replace only the text between these sentinels and MUST keep the rest of the body.

### Name and description

If `name` is not in frontmatter, a reader SHOULD fall back to the first level-one heading (`# Heading`) in the body, then to the directory name.

If `description` is not in frontmatter, a reader SHOULD fall back to the first paragraph of the body.

An archive's identity always comes from its own README, never from a parent directory's README. The same holds for each container.

---

## 1.4 schema.yaml (Data Dictionary)

A `schema.yaml` sits beside the README and describes each collection. It is a **data dictionary**: a summary of observed fields and metadata keys, augmented with human-written descriptions. It is not a validation schema. It cannot enforce types or reject records, and a reader MUST NOT reject records because of it.

### Shape

The top level is a mapping from collection name to a collection entry, and holds nothing else. A writer MUST write only collection entries at the top level.

```yaml
# Auto-generated by arkiv. Edit freely.
email:
  description: An RFC 2822 email message.
  uri: mail-memex://email/<message_id>
  record_count: 25
  fields:
    mimetype:
      count: 25
    content:
      description: Plain-text body.
      count: 25
    timestamp:
      count: 25
  metadata_keys:
    subject:
      description: Subject line.
      type: string
      count: 25
      example: Hello
    folder:
      description: Mailbox folder.
      type: string
      count: 25
      values:
      - inbox
      - sent
      value_descriptions:
        sent: Sent by me.
    message_id:
      type: string
      count: 25
      example: <a@example.org>
```

**Collection entry:**

| Key | Kind | Description |
|-----|------|-------------|
| `description` | curated | What a record in this collection is |
| `uri` | curated | A URI template for its records, such as `mail-memex://email/<message_id>` |
| `record_count` | live | Number of records |
| `fields` | mixed | The known fields (`mimetype`, `uri`, `content`, `timestamp`) present in the data, each with a live `count` and an optional curated `description` |
| `metadata_keys` | mixed | One entry per flattened metadata key (see [Part 2](#part-2-schema-discovery-algorithm)) |

**Metadata key entry:**

| Key | Kind | Description |
|-----|------|-------------|
| `type` | live | JSON type (see [type vocabulary](#type-vocabulary)) |
| `count` | live | How many records have this key |
| `values` | live | The distinct values, for a low-cardinality scalar key |
| `example` | live | One example value, when `values` is absent |
| `description` | curated | What the key means |
| `value_descriptions` | curated | A mapping from a value's name to what it means. It MAY name values absent from the data. |

A value's **name**, the key it has in `value_descriptions`, is the string itself for a string value, and the value's JSON text for anything else: `true`, `false`, `null`, `1`, `2.5`. A reader MUST name a non-string YAML key the same way, so `true:` and `'true':` are the same entry, and a writer writes names as strings. A string and a non-string value with the same text (`"1"` and `1`) share a name.

A writer SHOULD omit a curated field that has no text, and a `fields` entry for a known field with no records and no description.

### Live and curated fields

**Live** fields (`record_count`, `fields.*.count`, `type`, `count`, `values`, `example`) describe the data. A writer MUST recompute them from the records every time it writes `schema.yaml`; a value found in an existing `schema.yaml` MUST NOT override them.

**Curated** fields (`description` at every level, `uri`, `value_descriptions`) are written by people. A reader MUST keep them across a round trip.

A metadata key documented in `schema.yaml` but absent from the data is kept with `count: 0` if it carries a `description` or at least one `value_descriptions` entry with text. A writer SHOULD drop any other such key.

### Reading loosely

- A top-level entry that is not a mapping, or is a mapping with none of the collection keys above, is not a collection entry. A reader MUST skip it and SHOULD warn. (A 0.2 kind-keyed file, `{scheme, counts, kinds}`, therefore contributes nothing; its records still import.)
- A field with the wrong type (a `description` that is not a string, a `count` that is not an integer, a `values` that is not a list) MUST be treated as absent.
- A metadata key entry that is not a mapping is skipped.
- Invalid YAML is an error for the file, never for the records.
- A `values` list in a 0.2 file was curated. A reader SHOULD read it as `value_descriptions` keys with no text, so nothing the curator wrote is lost; since those keys have no text, a writer then drops them.

### Containers and precedence

A container's `schema.yaml` describes the container's collections; the root `schema.yaml` describes every collection. When the same curated item appears in several places, the most specific one wins:

- A collection's `description`: the container's `schema.yaml`, then the root `schema.yaml`, then the container README's `contents` entry, then the root README's `contents` entry. The first one found is used.
- A metadata key's curated fields: the container's `schema.yaml` over the root's, field by field.

On export a writer SHOULD write a collection's description both to `schema.yaml` and to the `contents` entry that lists it, so all readers agree afterwards.

### Type vocabulary

The `type` field uses standard JSON type names:

| Type | JSON values |
|------|-------------|
| `string` | `"hello"` |
| `number` | `42`, `3.14` |
| `boolean` | `true`, `false` |
| `array` | `[1, 2, 3]` |
| `object` | `{"key": "value"}` |
| `null` | `null` |

If a metadata key has mixed types across records, the type of the first **non-null** occurrence is used (`null` only if every observed value is null). This keeps `type` consistent with the `example` field, which is likewise the first non-null value.

---

## 1.5 Unknown Fields and Extensibility

arkiv is designed for forwards compatibility:

- **Records:** Unknown top-level keys are merged into `metadata`. No data is lost.
- **README frontmatter:** Unknown keys MUST be preserved on a round trip. A reader MUST NOT strip unrecognized frontmatter.
- **schema.yaml:** Unknown keys within entries are ignored.

### Format versioning

The `arkiv_format` field in README frontmatter identifies which version of this specification the archive follows. A writer MUST write it. A reader MUST accept `"0.2"`, `"0.3"`, and a missing value. For any other value a reader SHOULD warn and read the archive as 0.3.

If the set of known fields (`mimetype`, `uri`, `content`, `timestamp`, `metadata`) changes, the format version will increment.

**What changed in 0.3.** Every 0.2 archive is readable as 0.3. The changes:

- `schema.yaml` has one normative shape ([1.4](#14-schemayaml-data-dictionary)): only collections at the top level; new collection keys `description`, `uri`, `fields`; new key-level `value_descriptions`. `values` is now live, so a curated 0.2 `values` list is read as `value_descriptions` keys.
- One rule decides what a collection is ([1.2](#collections)): a `contents` key is authoritative when present, and without one every root `*.jsonl` file is a collection. Containers and their READMEs are part of the archive and survive a round trip.
- Collection names `media` and `site` are reserved, and names that collide by case or normalization are refused by writers.
- Zoned timestamps have a defined grammar and canonical form ([1.1](#timestamps)).
- New frontmatter keys `arkiv_writer` and `uri_scheme`. A re-export keeps the producer's `generator` and `datetime`.
- Re-export into an existing directory removes stale collection files and prunes `media/`, and keeps every other file.

---

# Part 2: Schema Discovery Algorithm

This part specifies the algorithm for computing the live fields of `schema.yaml` from JSONL data. A writer that produces `schema.yaml` MUST follow it, so that two writers describe the same data the same way.

## 2.1 Scanning

For each record in a collection:

1. Increment the collection's `record_count`.
2. For each of the known fields `mimetype`, `uri`, `content`, `timestamp` that is present after the parsing rules of [1.1](#11-record-format) (not absent, not `null`, not moved into `metadata` for its type), increment that field's `count`.
3. Extract the `metadata` object (skip the rest for a record without metadata).
4. Flatten nested objects into dotted leaf keys (see 2.1.1).
5. For each flattened key-value pair:
   - Increment the count for this key
   - Record the JSON type of the value (using the [type vocabulary](#type-vocabulary))
   - Track distinct values for enumeration (see 2.2)

### 2.1.1 Flattening nested objects

Nested metadata objects are flattened into dotted leaf keys before counting. Given a metadata value:

```json
{"conversation": {"model": "gpt-4", "turn": 3}, "role": "user"}
```

flattening produces:

```
conversation.model = "gpt-4"
conversation.turn = 3
role = "user"
```

Rules:

- **Nested objects** expand into dotted paths. The container key itself does NOT appear in the schema; only its leaves do.
- **Arrays** are leaves, not traversed. An array-valued key produces one schema entry with `type: array`. Array indices (`tags.0`, `tags[0]`) are never schema keys.
- **Empty nested objects** (`{}`) have no leaves and produce no schema entries.
- **Scalars** (string, number, boolean, null) pass through as leaves.

**Caveat: literal dots in source keys.** If a source record has a metadata key that contains a literal dot (e.g. `"user.name": "alice"`), it becomes indistinguishable from a nested path (`{"user": {"name": "alice"}}`) in the resulting schema. The schema is a description of what appears in the data, not a query grammar. Consumers that need to disambiguate should inspect the underlying JSONL records directly. This is rare enough in practice that arkiv does not engineer around it.

## 2.2 Value enumeration

For each metadata key, track its distinct values:

- **Scalar values** (string, number, boolean): add to the set of distinct values. A value's identity is its JSON text, so `1`, `1.0`, and `true` are three distinct values, and `"1"` (a string) is a fourth.
- **Non-scalar values** (array, object, null): stop tracking values for this key; use `example` instead.
- **Mixed types**: if a key has both scalar and non-scalar values across records, stop tracking.

If the number of distinct values exceeds **20** (the enumeration threshold), stop tracking and use `example` instead.

Tracked values MUST be written in this order: booleans first, then numbers, then strings. Within booleans and numbers, values are sorted by their JSON text (`false` before `true`; `10` before `2`, since the text is compared, not the number). Strings are sorted by the string itself, by Unicode code point. The order is therefore the same for the same data in every run and every implementation.

When values are not tracked, record the first non-null observed value as `example`.

## 2.3 Result

For each metadata key, produce an entry with:

- `type`: the JSON type of the first non-null observed value (`null` only if all values are null)
- `count`: number of records containing this key
- `values`: the distinct values (if there are at most 20 and all are scalar), else absent
- `example`: the first non-null observed value (if `values` is absent), else absent

For the collection, produce `record_count` and, for each known field with a nonzero count, `fields.<field>.count`.

---

# Part 3: Reference Implementation

This part describes the arkiv Python reference implementation. It is informative, not normative: other implementations may use different storage, query mechanisms, or interfaces.

## 3.1 SQLite Schema

The reference implementation imports archives into SQLite with six tables:

```sql
CREATE TABLE records (
    id INTEGER PRIMARY KEY,
    collection TEXT,        -- the collection name (JSONL file stem)
    mimetype TEXT,
    uri TEXT,
    content TEXT,
    timestamp TEXT,         -- zoned timestamps in canonical form (1.1)
    timestamp_original TEXT,-- the exact input string, when it differed (else NULL)
    metadata JSON           -- original metadata as JSON string
);

CREATE TABLE _schema (
    collection TEXT,
    key_path TEXT,           -- flattened metadata key
    type TEXT,               -- JSON type name
    count INTEGER,
    sample_values TEXT,      -- JSON array (enumerated values)
    description TEXT,        -- curated
    example TEXT,            -- JSON (example value)
    value_descriptions TEXT  -- JSON object, curated
);

CREATE TABLE _metadata (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE _assets (
    path TEXT PRIMARY KEY,   -- archive-relative path, e.g. "media/photo.jpg"
    content BLOB             -- the file's bytes
);

CREATE TABLE _collections (
    collection TEXT PRIMARY KEY,
    path TEXT,               -- archive-relative path as imported, e.g. "sub/data.jsonl"
    description TEXT,        -- curated
    uri TEXT,                -- curated URI template
    fields TEXT              -- JSON object: known field -> curated description
);

CREATE TABLE _readmes (
    dir TEXT PRIMARY KEY,    -- container directory, e.g. "conversations"
    frontmatter TEXT,        -- YAML text (NULL with body: the container has no README)
    body TEXT
);

CREATE INDEX idx_records_collection ON records(collection);
CREATE INDEX idx_records_mimetype ON records(mimetype);
CREATE INDEX idx_records_timestamp ON records(timestamp);
```

The `_metadata` table holds the root README and bookkeeping:

- `readme_frontmatter`: the root README's frontmatter, as YAML text
- `readme_body`: its markdown body
- `source_fingerprint`: a content hash of the directory last converted into or exported from this database (used by `arkiv status`)
- `source_signature`: a stat signature of the source files (used to tell whether an auto-created database is stale)
- `inserts_since_convert`: records written by `write_record` since the last full export
- `timestamp_form`: set once the `timestamp` column holds the 0.3 canonical form

`_schema` stores the merged schema, live fields from the data and curated fields from `schema.yaml`. `_collections` keeps each collection's stored path and curated documentation, in import order (its rowid order is the collection order). `_readmes` keeps every container's README, so nested layouts round-trip. `_assets` carries the `media/` subtree as BLOBs, so the database form holds everything the directory form does. A database from an older arkiv lacks some of these tables or columns; writable opens add them, and read-only opens read the missing parts as absent.

### Import semantics

- `discover_layout(dir)` applies the collection rule of [1.2](#collections) and returns the collections, containers, and schema files. It is the one definition of what a collection is.
- `import_layout(layout)` imports every collection of a layout in one transaction: records, `_schema` rows (live from the data, curated from `schema.yaml` by the precedence in [1.4](#containers-and-precedence)), `_collections` rows, `_readmes` rows, and the root README. A failed import changes nothing.
- `import_directory(dir)` and `import_readme(path)` discover the layout, import it, and then store `media/` in `_assets` (`import_assets`). Symbolic links and hidden files are never stored.
- `import_jsonl(path, collection)` replaces one collection from a bare JSONL file.
- Each record's `timestamp` is stored in canonical form, with the input kept in `timestamp_original` when it differed. A database written by an older arkiv is migrated to the canonical form on its first writable open. A read-only open of an unmigrated database keeps its old `...Z` values; `--since`/`--until` then compare the canonical form of each row's input, so the slice is the one the migrated database gives.
- Reserved and colliding collection names are imported with a warning (`ArkivWarning`), as are an unrecognized `arkiv_format` and a directory entry inside a container README.

### Export semantics

`Database.export()` and `write_archive()` share one member builder, so the same data gives the same bytes.

- Each collection goes to its stored path, so a round trip re-creates the original layout. A collection with no stored path (one created by `write_record`) goes to the root. `nested=True` (`--nested`) forces `<name>/<name>.jsonl` with a README per collection; `nested=False` (`--flat`) forces every collection to the root.
- Each record's timestamp is written as given (`COALESCE(timestamp_original, timestamp)`), while `--since` / `--until` filter on the canonical `timestamp`.
- The stored README frontmatter is kept, `generator` and `datetime` included; each is stamped only when absent. `arkiv_format` and `arkiv_writer` are set. `contents` is regenerated: collection entries come from the database, and every other entry keeps its place and its keys. A container README lists the collections inside its directory.
- An empty stored README body gets the plain-language opening paragraph of [1.3](#body). Schema tables go between the sentinels.
- `schema.yaml` is written in the canonical shape for the root and for each container.
- `media/` is rebuilt from `_assets`. Asset paths must be canonical paths under `media/`, so a crafted row cannot overwrite README.md or a JSONL file.
- Writing over an existing archive directory deletes the previous collection files no longer written, prunes `media/` to the stored set, and removes the README.md and schema.yaml of a container left with nothing else, keeping every other file ([1.2](#files-other-tools-add)). Before it deletes any file, export checks that the directory still matches the fingerprint the database stored for it, and refuses (naming the files) if the database has no fingerprint or the directory changed since, so a collection file or media file added by hand is never lost. Convert the directory into the database first, or remove the files.
- A database with no stored layout (no `_collections` rows, as one built by arkiv 0.4) does not know where its collections lived. Under the default layout, export over an existing archive directory refuses if it would move or delete anything; rebuild the database from the directory (`arkiv convert DIR`), or choose a layout with `--flat` or `--nested`, where the fingerprint check above still applies.
- `since` / `until` export a temporal slice. A collection with no records in the slice is not written.
- A `.zip`, `.tar.gz`, or `.tgz` output writes a bundle directly; missing parent directories are created.
- A crafted database (wrongly typed columns, an unsafe asset path) gives a `ValueError`, never a traceback.

### Freshness

- `arkiv status DIR` compares a content fingerprint of `DIR` with the one stored at the last conversion, and reports unexported writes.
- `arkiv query` and `arkiv mcp` on a directory (or a bare `.jsonl` file) use an auto-created database (`arkiv.db` inside the directory, `<stem>.db` beside the file) and rebuild it when the stored stat signature (paths, sizes, and modification times of the source files) no longer matches, which catches edits, deletions, and renames. A rebuild is refused while the database holds unexported writes.
- Both checks ignore `SHA256SUMS` and `site/` at the archive root and at the root of each container, so longecho's files never count as drift. Both still travel in bundles.

### Query safety

The `query()` method enforces read-only access:
1. Prefix check: rejects queries not starting with `SELECT` or `WITH`
2. SQLite authorizer: allows only `SQLITE_SELECT`, `SQLITE_READ`, `SQLITE_FUNCTION`, and `SQLITE_RECURSIVE` operations at the engine level (the last permits read-only `WITH RECURSIVE` CTEs)

Both layers are applied. The authorizer prevents bypass via SQL comments, semicolons, or CTEs containing write operations.

## 3.2 MCP Server

The reference implementation includes an MCP server (requires `pip install arkiv[mcp]`, Python 3.10 or newer) that exposes tools over **stdio** transport. By default the server is read-only and exposes three tools: `get_manifest`, `get_schema`, and `sql_query`. When started with `--writable`, it additionally exposes `write_record` for append-only inserts.

#### `get_manifest()`

Returns the archive overview: name, description, and the collections with their record counts, descriptions, and metadata schemas.

**Parameters:** None

**Returns:** JSON object with `name`, `description` (if known), and `collections` array. `name` and `description` follow the cascade of [1.3](#name-and-description). Collections come in collection order. Each entry is an object with:
- `file` (string): the collection's stored path, such as `"conversations.jsonl"` or `"sub/conversations.jsonl"` (`"<collection>.jsonl"` when none is stored)
- `record_count` (integer): number of records in the collection
- `description` (string, optional): the collection's description
- `schema` (object, optional): object with a `metadata_keys` mapping

#### `get_schema(collection?)`

Returns the data dictionary for one or all collections.

**Parameters:** `collection` (optional string)
**Returns:** JSON object with `record_count`, `description` and `uri` when curated, and a `metadata_keys` mapping whose entries carry `type`, `count`, `values`, and, when present, `example`, `description`, and `value_descriptions`.

#### `sql_query(query)`

Runs a read-only SQL query. Use `json_extract(metadata, '$.key')` to query metadata fields; the shorter `metadata->>'key'` needs SQLite 3.38 or newer.

**Parameters:** `query` (string, SELECT only)
**Returns:** JSON object `{"rows": [...], "row_count": N, "truncated": bool}`. The result is capped (default 1000 rows) so a broad query cannot pull or exhaust memory on the entire archive in one call; when `truncated` is true a `note` field advises adding `LIMIT`/`OFFSET` to page. A statement is aborted after 10 seconds, and a text or blob cell over 100000 characters is cut (reported as `cells_truncated`). (The CLI `arkiv query` returns a bare array and is not capped, since it is a deliberate terminal query.)

#### `write_record(collection, content, mimetype?, timestamp?, metadata?)`

**Only available when the server was started with `--writable`.** Appends a single record to a collection. Append semantics: does not delete or modify existing records. These writes are the exception of [1.2](#the-directory-and-the-database): they exist only in the database until exported.

**Parameters:**
- `collection` (string, required): target collection name
- `content` (string, required): record content (text or JSON string)
- `mimetype` (string, optional, default `"text/plain"`): MIME type of the content
- `timestamp` (string, optional): timestamp; defaults to the current UTC time in canonical form
- `metadata` (string, optional): JSON string of metadata key-value pairs

**Returns:** JSON object with the inserted record's `id`, `collection`, and `timestamp`.

**Notes:**
- The schema (`_schema` table) is NOT recomputed per write. It reflects the state at last conversion. To refresh the schema after writes, first export the database into its directory (`arkiv convert archive/arkiv.db archive`), then convert again, or call `Database.refresh_schema()`. `arkiv convert` refuses to rebuild a database that holds unexported writes.
- Collection names are validated by the rule of [1.2](#collection-names).
- Use `--writable` sparingly: the read-only default is the recommended deployment mode.

### Usage pattern

```
LLM: get_manifest()
  → Learns: 3 collections, their descriptions, metadata keys

LLM: get_schema("conversations")
  → Learns: metadata has role (user/assistant), conversation_id, source (chatgpt/claude)

LLM: sql_query("SELECT content FROM records WHERE collection='conversations' AND json_extract(metadata, '$.role')='user' LIMIT 5")
  → Gets: actual conversation content
```

## 3.3 CLI

```bash
pip install arkiv

# Convert between forms (direction auto-detected from input type)
arkiv convert conversations.jsonl archive.db         # JSONL → database
arkiv convert README.md archive.db                   # README + siblings → database
arkiv convert ./archive/ archive.db                  # directory → database
arkiv convert ./archive/                             # refresh: writes arkiv.db inside
arkiv convert archive.db ./exported/                 # database → directory (stored layout)
arkiv convert archive.db                             # database → ./exported/
arkiv convert archive.db ./out/ --nested             # one container per collection
arkiv convert archive.db ./out/ --flat               # every collection at the root
arkiv convert archive.db 2024/ --since 2024-01-01 --until 2024-12-31  # temporal slice
arkiv convert archive.db bundle.zip                  # database → zipped bundle
arkiv convert bundle.tar.gz archive.db               # bundle → database

# Query and inspect (directory and JSONL inputs auto-create a database on
# demand, and rebuild it when the source files change)
arkiv query archive.db "SELECT ..."                  # SQL against database
arkiv query ./archive/ "SELECT ..."                  # auto-creates/refreshes arkiv.db, then queries
arkiv query conversations.jsonl "SELECT ..."         # auto-creates conversations.db beside it
arkiv schema conversations.jsonl                     # print auto-discovered schema
arkiv info archive.db                                # collection counts and overview
arkiv status ./archive/                              # is the directory in sync with its arkiv.db?

# Validation and repair
arkiv detect conversations.jsonl                     # check arkiv format compliance
arkiv detect conversations.jsonl --strict            # exit 1 on any warnings
arkiv fix conversations.jsonl                        # fix known field misspellings (e.g., url → uri)

# MCP server
arkiv mcp archive.db                                 # start MCP server (read-only, stdio transport)
arkiv mcp ./archive/                                 # auto-creates arkiv.db, then serves
arkiv mcp --writable archive.db                      # enable write_record tool (append-only)
```

**`convert` direction rules.** The direction is determined by the input type:

- Input with extension `.db`, `.sqlite`, or `.sqlite3`: producing a directory (or a bundle if the output extension is `.zip`, `.tar.gz`, or `.tgz`).
- Any other input (directory, `.jsonl`, `.md`, bundle): producing a database.

The flags `--nested`, `--flat`, `--since`, `--until` apply only when producing a directory or bundle. `--nested` and `--flat` exclude each other. Using them in the other direction produces a clear error. `query` and `mcp` refuse a bundle: unpack it, or convert it into a database, first.

## 3.4 Library API

The `arkiv` package is also a library for tools that produce and consume archives. The main entry points:

**Producing an archive.**

- `write_archive(path, collections, *, name, description, generator, readme_body=None, frontmatter=None, media=None, nested=False, datetime=None) -> ArchiveResult` writes a complete archive: README with every frontmatter key of [1.3](#frontmatter-fields), canonical `schema.yaml`, one JSONL file per collection, and `media/`.
  - `collections` maps a collection name to a `Collection` or to a plain iterable of record mappings. Records are streamed once, so a generator is never held in memory. Each record is normalized to the five known fields, and values JSON cannot hold (`datetime`, `Decimal`, `nan`) are written as strings. A collection with no records is written as an empty file.
  - The form follows the extension of `path`: `.zip`, `.tar.gz`, `.tgz` give a bundle, anything else a directory.
  - `frontmatter` adds extra keys, such as `{"uri_scheme": "mail-memex"}`. They must be plain YAML data, and one that reuses a key `write_archive` sets raises `ValueError`.
  - `media` maps a path relative to `media/` to bytes or to a file path (streamed). `RECOMMENDED_MEDIA_MIMETYPES` lists the media types arkiv's documentation recommends; arkiv checks nothing at runtime.
  - `nested=True` puts each collection in its own container. `datetime` fixes the timestamp, so identical input gives byte-identical output.
  - Writing over an existing archive directory is a re-export ([1.2](#files-other-tools-add)).
  - `name`, `description`, and `generator` must be non-empty strings, and `name` and `generator` a single line, since the README's opening paragraph names both.
  - Names, paths, media keys, collection documentation, and frontmatter are checked before any record is read. Every file is replaced atomically, a bundle as a whole.
- `Collection(records, description=None, uri=None, fields={}, keys={})` carries a collection's records and its curated documentation: `fields` documents known fields (`mimetype`, `uri`, `content`, `timestamp`; any other key is an error), and `keys` documents metadata keys by dotted path. `description` and `uri` are strings or `None`.
- `ArchiveResult` has `path`, `form` (`"directory"`, `"zip"`, or `"tar.gz"`), and `record_counts`.

**Bundles and streaming reads.** These are transport primitives. They do not make an archive compliant on their own; `write_archive` does.

- `write_bundle(path, members)` writes named members (bytes, or a file path that is streamed) as a directory, `.zip`, or `.tar.gz`, byte-reproducibly and atomically.
- `records_to_jsonl(records)` serializes records as strict UTF-8 JSONL bytes.
- `iter_jsonl(path, member="records.jsonl")` streams the records of one member of a directory, bundle, or bare `.jsonl` / `.jsonl.gz`, without extracting. `open_member(path, member)` opens one member as text.
- `peek_jsonl(path, member="records.jsonl")` returns the first record, or `None` when there is none or the input cannot be read: for format detection.
- `pack_bundle(directory, output)` and `unpack_bundle(bundle, target_dir)` convert a whole directory to and from a bundle. Unpacking enforces the bundle rules of [1.2](#bundles) and bounds entry count and total size.

**Reading and querying.** `Database(path, read_only=False)` imports (`import_directory`, `import_readme`, `import_jsonl`), queries (`query`, `get_schema`, `get_readme`), and exports (`export`). `parse_jsonl`, `parse_record`, `normalize_timestamp`, `discover_schema`, `load_schema_yaml`, and `parse_readme` expose the format rules one at a time. Recoverable problems found while reading are reported as `ArkivWarning`.

---

# Part 4: Ecosystem

arkiv does not stand alone. It is one layer in a broader model of durable personal data, alongside [longecho](https://github.com/queelius/longecho) and a collection of source toolkits and consumer applications. This part describes how the pieces fit together. For the full rationale behind the model, see [docs/PHILOSOPHY.md](docs/PHILOSOPHY.md).

## 4.1 Two Axes of Durability

Personal data fragility has two distinct dimensions:

- **Durability across time.** The archive must remain useful decades from now, even if every current tool disappears. This requires self-description, plain formats, local-first access, and graceful degradation. longecho addresses this axis.
- **Durability across complexity.** The archive must be usable *today*: queryable by SQL, navigable by LLMs, describable as a data dictionary. This requires structured metadata, a schema, and a query layer. arkiv addresses this axis.

The two axes are orthogonal. A solution that addresses only time (a box of plain files) is useless for complexity. A solution that addresses only complexity (a cloud-hosted relational database) is useless for time. arkiv and longecho together address both without compromising either.

## 4.2 The Durability Stack

An arkiv archive, viewed as a durability stack, has layers that can be peeled away as tooling disappears:

```
Layer 5: LLM interface      (arkiv MCP server + language model)
Layer 4: SQL query layer    (arkiv SQLite + JSON1 extension)
Layer 3: Data dictionary    (arkiv schema.yaml)
Layer 2: Structured records (arkiv JSONL files)
Layer 1: Self-description   (longecho README.md)
Layer 0: Plain files        (text editor, file browser, human eyes)
```

Each layer is independently functional and regenerable from the layers beneath. Losing the top layer does not compromise the ones below. Layer 0 is the substrate: if it survives, everything else can be rebuilt.

**Regenerability.** The database (Layer 4) is a derived view of the directory form, rebuilt from it by `arkiv convert`. The one exception is `--writable`, whose writes live only in the database until exported ([1.2](#the-directory-and-the-database)). See [docs/PHILOSOPHY.md](docs/PHILOSOPHY.md) for the full rationale.

**Bundles are transport, not a new layer.** A `.zip` or `.tar.gz` of the directory form is a serialization for shipping, not a third representation ([1.2](#bundles)). Read and write operations (`query`, `mcp`) do not auto-extract bundles; they reject packed inputs with a clear error directing the user to unpack first. The explicit conversion operation (`convert`) packs and unpacks transparently, because that is what the user asked for. You opt into serialization when you ship, and opt out when you work.

## 4.3 Ecosystem Roles

The arkiv ecosystem distributes responsibility across four role types.

### Source toolkits (producers)

Source toolkits extract data from application-specific silos and write arkiv archives. Each toolkit understands the idiosyncrasies of one silo. The way to write a compliant archive is to call `write_archive` ([3.4](#34-library-api)), which writes the README, the canonical `schema.yaml`, the JSONL files, and `media/` together. Hand-assembled archives must follow Part 1 on their own.

Current producers:

| Toolkit | Source | Output |
|---------|--------|--------|
| `llm-memex` | Conversations (ChatGPT, Claude, etc.) | arkiv directory |
| `mail-memex` | Email | arkiv directory |
| `bookmark-memex` | Bookmarks | arkiv directory |
| `photo-memex` | Photos | arkiv directory |
| `book-memex` | Ebooks, reading notes | arkiv directory |
| `health-memex` | Health records | arkiv directory |
| `repoindex` | Git repositories | arkiv directory |

A typical producer output:

```
toolkit-export/
├── README.md           # Frontmatter with the toolkit's generator and contents
├── schema.yaml         # Data dictionary (curatable)
├── email.jsonl         # One collection per kind of record
├── attachment.jsonl
└── media/              # Files records refer to
```

### arkiv (interchange format and query layer)

arkiv defines the record format, the archive directory layout, and the schema discovery algorithm. The reference implementation provides bidirectional conversion, a SQL query layer, a producer library, and an MCP server. arkiv does not own the data; it provides structural access to it.

### Consumers

Consumers read arkiv archives and do something specific with them:

| Consumer | Role |
|----------|------|
| `longshade` | Package an arkiv archive as a conversable persona |
| Analytics / visualization tools | Query the SQLite database directly |
| Any LLM with MCP support | Query via the arkiv MCP server |

A consumer is best served by depending on the format, not on the arkiv Python library. The format is the stable contract.

### longecho (compliance and navigation)

longecho treats the archive directory as its unit of work. It does not parse records. Its responsibilities:

1. **Validation.** `longecho check` verifies that a directory is self-describing (has a README) and composed of durable formats.
2. **Discovery.** `longecho query` walks a directory tree and finds all compliant sources. This lets a user navigate a whole collection of archives without centralized indexing.
3. **Static site generation.** `longecho build` generates a site (`site/index.html`) that presents the archive's structure and content for browser-based reading. This is a secondary degradation layer: if the arkiv Python library is unavailable but a browser is, the generated site still works.

longecho may display `schema.yaml` loosely. It never requires or validates it.

## 4.4 Relationship to longecho

arkiv and longecho share a written contract, kept in two places that change together: this section and longecho's `docs/ideas/arkiv-boundary.md`.

1. **The unit of work is a directory.** A bundle counts as a durable file, but longecho never reads inside it, so a bundle on its own is not a source. Writers that want longecho to see an archive write the directory form, or put the bundle in a directory with a README ([1.2](#bundles)).
2. **README frontmatter keys.** `name`, `description`, `datetime`, `generator`, `contents` are shared. arkiv adds `arkiv_format`, `arkiv_writer`, and `uri_scheme`. All are optional, and unknown keys are preserved. arkiv keeps the producer's `generator`. Name cascade: frontmatter `name`, then the first level-one heading, then the directory name. Description cascade: frontmatter `description`, then the first paragraph. A source's identity always comes from its own README, never a parent's ([1.3](#13-readmemd-archive-identity)).
3. **`contents` means different things to each tool, by design.** File entries: arkiv uses `.jsonl` entries as its import list and order ([1.2](#collections)); longecho treats file entries as information for readers. Directory entries: arkiv imports them as containers, one level deep; longecho uses them to curate and order sub-sources in `build`. Neither tool reinterprets the other's meaning.
4. **The `site/` generator convention.** Any tool that writes a viewer into `site/` also writes `site/README.md` with `generator: <tool> <version>`. longecho's `build` overwrites a non-empty `site/` only when that stamp starts with `longecho build`. `site` is a reserved collection name in arkiv.
5. **`schema.yaml` is optional and read loosely by longecho.** longecho may display it. It is never required for compliance, never validated, and a shape longecho does not recognize is ignored. Its shape is normative in arkiv ([1.4](#14-schemayaml-data-dictionary)).
6. **Durable formats.** longecho's list is the definition (`longecho formats`, https://queelius.github.io/longecho/spec/). arkiv does not copy it. arkiv's tests check that every mimetype in `RECOMMENDED_MEDIA_MIMETYPES` passes `longecho.formats.is_durable_mimetype`. Writers keep `media/` at most two levels deep, since longecho does not inspect deeper directories that lack a README ([1.2](#media)).
7. **Dependency direction.** Neither project requires the other at runtime. arkiv's tests depend on longecho: they assert that `Database.export()` and `write_archive`, flat and nested, produce directories where `longecho.check_compliance(path).compliant` holds and `.warnings` is empty.
8. **Files longecho may add to an archive.** `SHA256SUMS` at an archive root (from `seal`) and `site/` (from `build`). arkiv does not treat them as collections, does not delete them when re-exporting into the same directory, and leaves them out of its freshness checks ([1.2](#files-other-tools-add)).

The relationship is composition without coupling. arkiv does not depend on the longecho library or CLI, and longecho does not depend on arkiv. Each project would continue to function if the other disappeared. Their output interoperates because both treat the archive directory as the canonical form.

## 4.5 Privacy and Encryption

arkiv archives contain personal data. Standard encryption over a compressed archive is the recommended approach:

```bash
tar czf archive.tar.gz README.md schema.yaml *.jsonl media/
gpg --symmetric --cipher-algo AES256 archive.tar.gz    # or: age -p archive.tar.gz > archive.tar.gz.age
```

This preserves the full degradation chain: decrypt, decompress, plaintext JSONL. The encryption step does not compromise any layer of the durability stack; it is a wrapper over the substrate (Layer 0).

Alternative approaches:

- **pagevault** wraps an arkiv archive in a password-protected static HTML viewer for browsable sharing. Less durable than GPG (requires a browser and JavaScript) but more convenient for sharing with people who will not run command-line tools.
- Filesystem-level encryption (LUKS, FileVault, BitLocker) covers the archive transparently without changing its structure.

The choice depends on who you are protecting the archive from and how it will be accessed.

---

## Design Decisions

### Why JSONL as the durable layer?

- Human-readable in a text editor
- `cat`, `grep`, `wc -l` just work
- Append-only: independent sources produce JSONL, you `cat` them together
- Git-diffable, streaming-friendly (one record per line)

### Why SQLite as derived layer?

- Most deployed database engine in history
- Single file, no server
- Library of Congress recommends it as an archival format
- JSON1 extension provides native JSON querying

### Why all fields optional?

- Different sources produce different shapes of data
- Processing is best-effort: use what's available, ignore what's missing
- The metadata field absorbs all domain-specific structure

### Why a data dictionary, not a validation schema?

The schema.yaml is a data dictionary -- it describes what has been observed, augmented with human-authored descriptions. It does not validate, enforce types, or reject records. This is deliberate:

- Personal data is messy; rigid schemas reject valid data
- The two-tier merge (live from the data, curated from people) keeps the dictionary fresh without losing human curation
- LLMs need to know what fields exist and what they mean, not enforce constraints
- JSON Schema-level complexity would be overkill for the use case

### Why are `values` live?

A data dictionary describes the data; it should not contradict it. When curated `values` could override discovered ones (0.2), an exported list was indistinguishable from curation and froze after one round trip. Curators now document values with `value_descriptions`, which may also name values the data does not have yet.

### Why README as identity?

A README.md with YAML frontmatter is simultaneously human-readable documentation, machine-parseable metadata, Git-friendly, and universally understood. Compared to a dedicated manifest.json or package.json, it degrades gracefully -- drop an arkiv directory on any file browser and the README explains what you're looking at.

---

## Future Considerations

- **FTS5 full-text search** -- Pre-built during import for faster text search
- **Vector embeddings** -- Optional embedding column for semantic search
- **Watch mode** -- Monitor JSONL files for changes, auto-update SQLite
- **Redaction** -- An `arkiv redact` command that removes records and media and keeps the removal across round trips
