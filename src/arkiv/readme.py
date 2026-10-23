"""README.md with YAML frontmatter for arkiv archives."""

import yaml
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple, Union

from .render import BEGIN_SENTINEL, END_SENTINEL


@dataclass
class Readme:
    """An arkiv archive README: YAML frontmatter + markdown body.

    Frontmatter is a plain dict; all keys are preserved on roundtrip. Known
    keys by convention: name, description, datetime, generator, arkiv_format,
    contents.
    """

    frontmatter: Dict[str, Any] = field(default_factory=dict)
    body: str = ""


def split_frontmatter(text: str) -> Tuple[str, str]:
    """Split text into (frontmatter_str, body_str).

    Frontmatter is delimited by --- on its own line at the start.
    Returns ("", text) if no frontmatter found.
    """
    lines = text.split("\n")

    # Must start with ---
    if not lines or lines[0].strip() != "---":
        return ("", text)

    # Find closing ---
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            fm = "\n".join(lines[1:i])
            body = "\n".join(lines[i + 1 :])
            # Strip leading newline from body
            if body.startswith("\n"):
                body = body[1:]
            return (fm, body)

    # No closing delimiter — treat entire content as body
    return ("", text)


def parse_readme(path: Union[str, Path]) -> Readme:
    """Parse a README.md with YAML frontmatter.

    Invalid YAML in the frontmatter raises ``ValueError``.
    """
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    fm_str, body = split_frontmatter(text)

    try:
        frontmatter = yaml.safe_load(fm_str) if fm_str else {}
    except yaml.YAMLError as e:
        raise ValueError(f"invalid YAML in {path}: {e}") from None
    if not isinstance(frontmatter, dict):
        frontmatter = {}

    return Readme(frontmatter=frontmatter, body=body)


def render_readme(readme: Readme) -> str:
    """Render README.md text: YAML frontmatter, a blank line, the body."""
    parts = []

    if readme.frontmatter:
        parts.append("---")
        parts.append(
            yaml.safe_dump(
                readme.frontmatter,
                default_flow_style=False,
                allow_unicode=True,
                sort_keys=False,
            ).rstrip()
        )
        parts.append("---")
        if readme.body:
            parts.append("")

    if readme.body:
        parts.append(readme.body)

    text = "\n".join(parts)
    if not text.endswith("\n"):
        text += "\n"
    return text


def save_readme(readme: Readme, path: Union[str, Path]) -> None:
    """Write README.md with YAML frontmatter."""
    Path(path).write_text(render_readme(readme), encoding="utf-8")


def _text(value: Any) -> Optional[str]:
    """``value`` when it is a non-empty string, else None."""
    return value if isinstance(value, str) and value else None


def _prose_lines(body: str) -> Iterator[str]:
    """The body's lines outside the schema block (inclusive of its sentinels).

    A sentinel counts only on its own line, as in ``render.inject_schema_block``;
    a begin sentinel with no end after it opens no block.
    """
    lines = body.splitlines()
    ends = [i for i, line in enumerate(lines) if line.strip() == END_SENTINEL]
    skip_until = -1
    for i, line in enumerate(lines):
        if i <= skip_until:
            continue
        if line.strip() == BEGIN_SENTINEL:
            end = next((e for e in ends if e > i), None)
            if end is not None:
                skip_until = end
                yield ""  # a block ends whatever paragraph precedes it
                continue
        yield line


def _is_heading(line: str) -> bool:
    return line.startswith("#")


def _first_heading(body: str) -> Optional[str]:
    """The text of the first level-one heading (``# `` and exactly one ``#``)."""
    for line in _prose_lines(body):
        if line.startswith("# "):
            text = line[2:].strip()
            if text:
                return text
    return None


def _first_paragraph(body: str) -> Optional[str]:
    """The first run of non-blank, non-heading lines, joined with spaces."""
    run: List[str] = []
    for line in _prose_lines(body):
        if line.strip() and not _is_heading(line):
            run.append(line.strip())
        elif run:
            break
    return " ".join(run) or None


def archive_identity(
    readme: Optional[Readme], dirname: str
) -> Tuple[str, Optional[str]]:
    """The one name and description cascade, as ``(name, description)``.

    Name: frontmatter ``name``, then the first level-one heading of the body,
    then ``dirname``. Description: frontmatter ``description``, then the first
    paragraph of the body, else None. A frontmatter value counts only when it
    is a non-empty string. The auto-generated schema block is skipped.
    """
    frontmatter = readme.frontmatter if readme else {}
    body = readme.body if readme else ""
    name = _text(frontmatter.get("name")) or _first_heading(body) or dirname
    description = _text(frontmatter.get("description")) or _first_paragraph(body)
    return name, description
