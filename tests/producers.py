"""One ``write_archive`` call per memex exporter (spec section 10).

Each builder writes the archive its exporter would write after migrating to
``write_archive``: one collection per kind (author decision, 2026-10-21),
the exporter's URI templates as ``Collection.uri``, its field docs as
``fields`` and ``keys``, and its extras in ``frontmatter``. Records are a
few realistic ones per collection, shaped like each exporter's real output.
"""

import struct
import zlib
from pathlib import Path

from arkiv import Collection, write_archive

STAMP = "2026-10-21T12:00:00Z"


def png(rgb):
    """A valid 1x1 PNG of one colour."""

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00" + bytes(rgb))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", pixels)
        + chunk(b"IEND", b"")
    )


# The start of a JFIF file; longecho judges formats by name, not content.
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"

PDF = (
    b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
    b"2 0 obj << /Type /Pages /Kids [] /Count 0 >> endobj\n"
    b"trailer << /Root 1 0 R >>\n%%EOF\n"
)


def llm_memex(path):
    """Conversations, one record per conversation with the transcript as
    content. llm-memex has no kinds, so one collection."""
    return write_archive(
        path,
        {
            "conversations": Collection(
                records=[
                    {
                        "mimetype": "text/markdown",
                        "uri": "llm-memex://conversation/6f1c2a9e",
                        "timestamp": "2025-03-14T09:26:53.589793+00:00",
                        "content": "**user:** What is a monad?\n\n"
                        "**assistant:** A monoid in the category of endofunctors.",
                        "metadata": {
                            "title": "Monads, briefly",
                            "source": "chatgpt",
                            "model": "gpt-4o",
                            "message_count": 2,
                            "tags": ["haskell", "category-theory"],
                            "starred": True,
                        },
                    },
                    {
                        "mimetype": "text/markdown",
                        "uri": "llm-memex://conversation/b04e77d1",
                        "timestamp": "2025-06-02 18:04:11.250000+00:00",
                        "content": "**user:** Proofread this abstract.\n\n"
                        "**assistant:** Two small fixes below.",
                        "metadata": {
                            "title": "Abstract proofreading",
                            "source": "claude",
                            "model": "claude-3-5-sonnet",
                            "message_count": 4,
                            "tags": ["writing"],
                            "starred": False,
                        },
                    },
                ],
                description="One AI conversation per record, transcript as content.",
                uri="llm-memex://conversation/<id>",
                fields={
                    "content": "The transcript, as Markdown.",
                    "timestamp": "When the conversation started.",
                },
                keys={
                    "title": "Conversation title.",
                    "source": "The service it was imported from.",
                    "model": "The model that answered most messages.",
                    "message_count": "Messages in the conversation.",
                    "tags": "User tags.",
                },
            )
        },
        name="llm-memex archive",
        description="2 AI conversations exported from llm-memex",
        generator="llm-memex 0.9.0",
        readme_body="# llm-memex Archive\n\nConversations with AI assistants.",
        datetime=STAMP,
    )


def photo_memex(path):
    """Photos (the image itself under ``media/``) and marginalia on them."""
    photos = [
        ("3f9a0c", "IMG_0412.jpg", "Pixel 7", "2024-07-04T20:15:02-05:00", 1),
        ("8be41d", "IMG_0977.jpg", "iPhone 13", "2024-12-25T08:01:44-06:00", 6),
    ]
    return write_archive(
        path,
        {
            "photo": Collection(
                records=[
                    {
                        "mimetype": "image/jpeg",
                        "uri": f"file://media/photos/{sha}.jpg",
                        "timestamp": taken,
                        "source_path": f"file:///home/alex/Pictures/{name}",
                        "metadata": {
                            "id": sha,
                            "width": 4032,
                            "height": 3024,
                            "camera_make": camera.split()[0],
                            "camera_model": camera,
                            "orientation": orientation,
                            "gps": {"lat": 38.79, "lon": -89.99},
                            "tags": ["family"],
                            "albums": ["2024"],
                        },
                    }
                    for sha, name, camera, taken, orientation in photos
                ],
                description="A photo; the image is stored under media/photos/.",
                uri="file://media/photos/<sha256>.jpg",
                fields={"mimetype": "The image type, from the file."},
                keys={
                    "id": "SHA-256 of the image bytes (truncated here).",
                    "width": "EXIF pixel width.",
                    "height": "EXIF pixel height.",
                    "camera_model": "EXIF camera model.",
                    "orientation": "EXIF orientation tag, 1 to 8.",
                    "gps.lat": "EXIF latitude, decimal degrees.",
                    "gps.lon": "EXIF longitude, decimal degrees.",
                    "source_path": "Where the original file was imported from.",
                },
            ),
            "marginalia": Collection(
                records=[
                    {
                        "mimetype": "text/plain",
                        "uri": "photo-memex://marginalia/41",
                        "timestamp": "2025-01-02T10:00:00Z",
                        "content": "Grandma's last Fourth of July.",
                        "metadata": {"photo_uri": "file://media/photos/3f9a0c.jpg"},
                    }
                ],
                description="A note attached to a photo.",
                uri="photo-memex://marginalia/<id>",
                keys={"photo_uri": "The photo this note is about."},
            ),
        },
        name="photo-memex archive",
        description="2 photos and 1 note exported from photo-memex",
        generator="photo-memex 0.4.2",
        media={f"photos/{sha}.jpg": JPEG for sha, *_ in photos},
        datetime=STAMP,
    )


def health_memex(path):
    """Health tables, one collection per table, nested; scans and reports
    are files on disk, given to ``write_archive`` as Paths."""
    path = Path(path)
    sources = path.parent / f"{path.name}-files"
    sources.mkdir(parents=True, exist_ok=True)
    (sources / "xray.png").write_bytes(png((200, 200, 200)))
    (sources / "cbc.pdf").write_bytes(PDF)
    return write_archive(
        path,
        {
            "lab_results": Collection(
                records=[
                    {
                        "mimetype": "application/json",
                        "uri": "health-memex:lab_results/9001",
                        "timestamp": "2023-11-03T14:20:00-05:00",
                        "metadata": {
                            "table": "lab_results",
                            "test_name": "Hemoglobin",
                            "value": 13.9,
                            "unit": "g/dL",
                            "ref_range": "13.5-17.5",
                            "flag": "normal",
                            "report_uri": "file://media/health/cbc.pdf",
                        },
                    },
                    {
                        "mimetype": "application/json",
                        "uri": "health-memex:lab_results/9002",
                        "timestamp": "2023-11-03T14:20:00-05:00",
                        "metadata": {
                            "table": "lab_results",
                            "test_name": "WBC",
                            "value": 3.2,
                            "unit": "10^3/uL",
                            "ref_range": "4.5-11.0",
                            "flag": "low",
                            "report_uri": "file://media/health/cbc.pdf",
                        },
                    },
                ],
                description="One lab result per record.",
                uri="health-memex:lab_results/<id>",
                keys={
                    "test_name": "The analyte measured.",
                    "flag": "Normal, low or high against the reference range.",
                    "report_uri": "The lab report this result came from.",
                },
            ),
            "documents": Collection(
                records=[
                    {
                        "mimetype": "application/pdf",
                        "uri": "file://media/health/cbc.pdf",
                        "timestamp": "2023-11-03T16:00:00-05:00",
                        "metadata": {"table": "documents", "title": "CBC report"},
                    },
                    {
                        "mimetype": "image/png",
                        "uri": "file://media/health/xray.png",
                        "timestamp": "2024-02-19T09:45:00-06:00",
                        "metadata": {
                            "table": "documents",
                            "title": "Chest X-ray",
                            "procedure_uri": "health-memex:procedures/77",
                        },
                    },
                ],
                description="A scanned or downloaded medical document.",
                uri="file://media/health/<filename>",
                keys={"title": "Document title from the patient portal."},
            ),
        },
        name="health-memex archive",
        description="Lab results and documents exported from health-memex",
        generator="health-memex 0.3.0",
        media={
            "health/cbc.pdf": sources / "cbc.pdf",
            "health/xray.png": sources / "xray.png",
        },
        nested=True,
        datetime=STAMP,
    )


_NOTE_UUID = "0d6e2b1c9a7f4e3d8c5b2a1f0e9d8c7b"


def mail_memex(path):
    """Email and marginalia; the old ``scheme`` is the ``uri_scheme`` extra."""
    return write_archive(
        path,
        {
            "email": Collection(
                records=[
                    {
                        "mimetype": "message/rfc822",
                        "uri": "mail-memex://email/<CAF1x9@mail.example.com>",
                        "timestamp": "2024-01-15T10:00:00+02:00",
                        "content": "Lunch on Friday?",
                        "metadata": {
                            "message_id": "<CAF1x9@mail.example.com>",
                            "from_addr": "sam@example.com",
                            "from_name": "Sam",
                            "subject": "lunch",
                            "folder": "inbox",
                            "thread_id": "t-118",
                            "tags": ["friends"],
                        },
                    },
                    {
                        "mimetype": "message/rfc822",
                        "uri": "mail-memex://email/<20240115.4471@siue.edu>",
                        "timestamp": "2024-01-15T11:30:00-06:00",
                        "content": "Friday works. Noon?",
                        "metadata": {
                            "message_id": "<20240115.4471@siue.edu>",
                            "from_addr": "atowell@siue.edu",
                            "subject": "Re: lunch",
                            "folder": "sent",
                            "thread_id": "t-118",
                            "in_reply_to": "<CAF1x9@mail.example.com>",
                            "has_attachments": True,
                            "attachment_count": 1,
                            "attachments": [
                                {
                                    "filename": "menu.pdf",
                                    "content_type": "application/pdf",
                                    "size": 48211,
                                }
                            ],
                        },
                    },
                ],
                description="An RFC 2822 email message.",
                uri="mail-memex://email/<message_id>",
                fields={"content": "Plain-text body."},
                keys={
                    "message_id": "RFC 2822 Message-ID.",
                    "from_addr": "Sender email address.",
                    "subject": "Subject line.",
                    "folder": "The mailbox folder.",
                    "thread_id": "Thread identifier.",
                    "attachments": "Array of {filename, content_type, size} objects.",
                },
            ),
            "marginalia": Collection(
                records=[
                    {
                        "mimetype": "text/plain",
                        "uri": f"mail-memex://marginalia/{_NOTE_UUID}",
                        "timestamp": "2024-01-16T08:00:00Z",
                        "content": "Ask Sam about the conference.",
                        "metadata": {
                            "uuid": _NOTE_UUID,
                            "target_uris": [
                                "mail-memex://email/<CAF1x9@mail.example.com>"
                            ],
                            "pinned": False,
                        },
                    }
                ],
                description="A free-form note attached to one or more URIs.",
                uri="mail-memex://marginalia/<uuid>",
                keys={"target_uris": "URIs this note is attached to."},
            ),
        },
        name="mail-memex archive",
        description="2 emails + 1 marginalia exported from mail-memex",
        generator="mail-memex 0.7.1",
        frontmatter={"uri_scheme": "mail-memex"},
        datetime=STAMP,
    )


def book_memex(path):
    """Books and highlights, nested. The old top-level extras are record
    metadata now, and ``exported_at`` is gone (``datetime`` covers it)."""
    return write_archive(
        path,
        {
            "book": Collection(
                records=[
                    {
                        "mimetype": "application/epub+zip",
                        "uri": "book-memex://book/9780262033848",
                        "timestamp": "2021-08-30T00:00:00Z",
                        "metadata": {
                            "title": "Introduction to Algorithms",
                            "authors": ["Cormen", "Leiserson", "Rivest", "Stein"],
                            "isbn": "9780262033848",
                            "language": "en",
                            "status": "reading",
                            "rating": 5,
                        },
                    },
                    {
                        "mimetype": "application/pdf",
                        "uri": "book-memex://book/9780201633610",
                        "timestamp": "2019-02-11T00:00:00Z",
                        "metadata": {
                            "title": "Design Patterns",
                            "authors": ["Gamma", "Helm", "Johnson", "Vlissides"],
                            "isbn": "9780201633610",
                            "language": "en",
                            "status": "finished",
                        },
                    },
                ],
                description="A book in the library.",
                uri="book-memex://book/<isbn>",
                keys={
                    "title": "Book title.",
                    "authors": "Author surnames, in credit order.",
                    "status": "Reading status.",
                },
            ),
            "highlight": Collection(
                records=[
                    {
                        "mimetype": "text/plain",
                        "uri": "book-memex://highlight/9780262033848/1204",
                        "timestamp": "2021-09-02T21:13:00-05:00",
                        "content": "Loop invariants help us understand why an "
                        "algorithm is correct.",
                        "metadata": {
                            "book_uri": "book-memex://book/9780262033848",
                            "chapter": "2.1",
                            "color": "yellow",
                        },
                    },
                    {
                        "mimetype": "text/plain",
                        "uri": "book-memex://highlight/9780201633610/88",
                        "timestamp": "2019-03-01T19:40:00-06:00",
                        "content": "Program to an interface, not an implementation.",
                        "metadata": {
                            "book_uri": "book-memex://book/9780201633610",
                            "chapter": "1",
                            "color": "blue",
                        },
                    },
                ],
                description="A highlighted passage in a book.",
                uri="book-memex://highlight/<isbn>/<position>",
                keys={"book_uri": "The book the passage is from."},
            ),
        },
        name="book-memex archive",
        description="2 books and 2 highlights exported from book-memex",
        generator="book-memex 0.5.0",
        nested=True,
        datetime=STAMP,
    )


def bookmark_memex(path):
    """Bookmarks and their marginalia; ``last_visited`` is documented."""
    return write_archive(
        path,
        {
            "bookmark": Collection(
                records=[
                    {
                        "mimetype": "text/html",
                        "uri": "https://www.sqlite.org/fileformat.html",
                        "timestamp": "2024-05-01T12:00:00Z",
                        "content": "Database File Format",
                        "metadata": {
                            "id": 311,
                            "title": "Database File Format",
                            "tags": ["sqlite", "formats"],
                            "starred": True,
                            "visit_count": 14,
                            "last_visited": "2026-09-30T08:12:00Z",
                        },
                    },
                    {
                        "mimetype": "text/html",
                        "uri": "https://jsonlines.org/",
                        "timestamp": "2024-05-03T09:30:00Z",
                        "content": "JSON Lines",
                        "metadata": {
                            "id": 312,
                            "title": "JSON Lines",
                            "tags": ["formats"],
                            "starred": False,
                            "visit_count": 2,
                        },
                    },
                ],
                description="A bookmarked web page; the uri is the page.",
                uri="<url>",
                fields={"content": "The page title when bookmarked."},
                keys={
                    "tags": "User tags.",
                    "visit_count": "Visits recorded by the browser.",
                    "last_visited": "When the page was last visited, ISO 8601 UTC.",
                },
            ),
            "marginalia": Collection(
                records=[
                    {
                        "mimetype": "text/plain",
                        "uri": "bookmark-memex://marginalia/18",
                        "timestamp": "2024-05-01T12:05:00Z",
                        "content": "Section 1.3 has the header layout.",
                        "metadata": {
                            "bookmark_uri": "https://www.sqlite.org/fileformat.html"
                        },
                    }
                ],
                description="A note on a bookmark.",
                uri="bookmark-memex://marginalia/<id>",
            ),
        },
        name="bookmark-memex archive",
        description="2 bookmarks and 1 note exported from bookmark-memex",
        generator="bookmark-memex 0.6.0",
        datetime=STAMP,
    )


BUILDERS = [
    llm_memex,
    photo_memex,
    health_memex,
    mail_memex,
    book_memex,
    bookmark_memex,
]
