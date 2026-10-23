"""The documentation's examples stay true (spec section 8).

README.md's library example must run, and every media mimetype the docs'
JSONL examples use must be one arkiv recommends
(``RECOMMENDED_MEDIA_MIMETYPES``, which test_compliance checks against
longecho's durable list).
"""

import json
import os
from pathlib import Path

from arkiv import Database
from arkiv.archive import RECOMMENDED_MEDIA_MIMETYPES

ROOT = Path(__file__).parent.parent
DOCS = [ROOT / "README.md", ROOT / "SPEC.md"]


def fenced_blocks(path, language):
    """The bodies of the ```<language> fences in a markdown file, in order."""
    blocks, current = [], None
    for line in path.read_text("utf-8").splitlines():
        if current is None:
            if line.strip() == f"```{language}":
                current = []
        elif line.strip() == "```":
            blocks.append("\n".join(current) + "\n")
            current = None
        else:
            current.append(line)
    return blocks


def test_readme_library_example_runs(tmp_path):
    (example,) = [
        b for b in fenced_blocks(ROOT / "README.md", "python") if "write_archive" in b
    ]
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        exec(compile(example, "README.md", "exec"), {"__name__": "readme_example"})
    finally:
        os.chdir(cwd)
    out = tmp_path / "my-archive"
    db = Database(tmp_path / "check.db")
    try:
        assert db.import_directory(out) == 2
        assert db.get_readme().frontmatter["contents"]
    finally:
        db.close()
    assert (out / "media" / "photos" / "talk.png").is_file()


def test_doc_media_mimetypes_recommended():
    scanned = 0
    for doc in DOCS:
        for block in fenced_blocks(doc, "jsonl"):
            for line in block.splitlines():
                record = json.loads(line)
                if not str(record.get("uri", "")).startswith("file://media/"):
                    continue
                scanned += 1
                assert record.get("mimetype") in RECOMMENDED_MEDIA_MIMETYPES, (
                    doc.name,
                    record,
                )
    assert scanned >= 1
