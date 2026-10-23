# arkiv

Universal personal data format. JSONL in, SQL out, MCP to LLMs.

arkiv stores personal data as a plain directory: a README.md that says what
it is, a schema.yaml data dictionary, and one JSONL file per collection.
`arkiv convert` turns that directory into a single SQLite file and back.
`arkiv mcp` lets an LLM query it. A .zip or .tar.gz of the directory is for
shipping only.

## The Format

Every record is a JSON object. All fields optional.

```jsonl
{"mimetype": "text/plain", "content": "I think the key insight is...", "uri": "https://chatgpt.com/c/abc", "timestamp": "2023-05-14T10:30:00Z", "metadata": {"role": "user", "conversation_id": "abc"}}
{"mimetype": "audio/wav", "uri": "file://media/podcast.wav", "timestamp": "2024-01-15", "metadata": {"transcript": "Welcome to...", "duration": 45.2}}
{"mimetype": "image/jpeg", "uri": "file://media/photo.jpg", "metadata": {"caption": "My talk at MIT"}}
```

## The Stack

```
JSONL directory (human-readable, portable, durable)
       ⇅ arkiv convert
SQLite database (queryable, efficient, standard SQL)
       ↓ arkiv mcp
MCP server (tools → any LLM)
```

The directory is the archive; the database is a derived view, rebuilt from
it whenever needed. `arkiv convert` goes either direction, auto-detected from
input type. The one exception is `arkiv mcp --writable`: its writes live only
in the database until you export them (`arkiv convert archive.db archive/`).

## Quick Start

```bash
pip install arkiv

# Point at a directory and query. arkiv.db is auto-created on demand.
arkiv query ./my-archive/ "SELECT content FROM records WHERE metadata->>'role' = 'user' LIMIT 5"

# Serve to any LLM via MCP
arkiv mcp ./my-archive/

# Explicit conversion (either direction)
arkiv convert conversations.jsonl archive.db              # JSONL → database
arkiv convert archive.db ./exported/                      # database → directory
arkiv convert archive.db 2024/ --since 2024-01-01         # temporal slice
arkiv convert archive.db archive.zip                      # pack for transport
```

## Library: writing an archive

Tools that produce archives (the `*-memex` exporters, for example) call
`write_archive`. It writes the README (with `contents`), a canonical
`schema.yaml`, one JSONL file per collection, and `media/`, so the result is
a complete archive that `longecho check` accepts:

```python
from datetime import datetime, timezone

from arkiv import Collection, write_archive

notes = [
    {
        "mimetype": "text/plain",
        "content": "Trust the future.",
        "timestamp": datetime(2024, 1, 15, 10, 30, tzinfo=timezone.utc),
        "metadata": {"tag": "motto"},
    },
    {
        "mimetype": "image/png",
        "uri": "file://media/photos/talk.png",
        "metadata": {"caption": "My talk"},
    },
]

result = write_archive(
    "my-archive",  # a directory; "my-archive.zip" would write a bundle
    {
        "notes": Collection(
            notes,  # any iterable of dicts; a generator is streamed, not held
            description="Short notes and the files they mention",
            keys={"tag": "A one-word label", "caption": "What the image shows"},
        ),
    },
    name="My archive",
    description="Notes from 2024",
    generator="my-exporter 1.0",
    media={"photos/talk.png": b"\x89PNG\r\n\x1a\n"},  # bytes, or a file path
)
print(result.form, dict(result.record_counts))  # directory {'notes': 2}
```

Running it again over the same directory is a re-export: collections and
media no longer written are removed, and every other file there is kept.

The lower-level bundle layer is there for tools that need it:
`write_bundle` writes named members as a directory, `.zip`, or `.tar.gz`;
`iter_jsonl` and `peek_jsonl` stream records out of any of these (or a bare
`.jsonl` / `.jsonl.gz`) without extracting; `pack_bundle` / `unpack_bundle`
convert a whole directory tree. Unpacking rejects path escapes and
decompression bombs. See [SPEC.md](SPEC.md) section 3.4.

## MCP Tools

`pip install arkiv[mcp]` (Python 3.10 or newer; the rest of arkiv runs on
3.8). Read-only by default. Start with `arkiv mcp --writable db` to enable the write tool.

| Tool | Description | Mode |
|------|-------------|------|
| `get_manifest()` | What collections exist, their descriptions and schemas | read-only |
| `get_schema(collection?)` | What metadata keys can be queried | read-only |
| `sql_query(query)` | Run read-only SQL | read-only |
| `write_record(...)` | Append a single record to a collection | writable |

## Why

- Your data lives in silos (ChatGPT, email, bookmarks, photos, voice memos)
- Source toolkits (llm-memex, mail-memex, bookmark-memex, photo-memex, book-memex, health-memex) export it as arkiv archives
- arkiv gives you one format, one database, one query interface
- Any LLM can query it via MCP
- JSONL is human-readable and durable. SQLite is the most deployed database in history.

## Spec and philosophy

- [SPEC.md](SPEC.md): full technical specification
- [docs/PHILOSOPHY.md](docs/PHILOSOPHY.md): why arkiv exists and how it composes with [longecho](https://github.com/queelius/longecho)
