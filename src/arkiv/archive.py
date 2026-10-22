"""Archive-level rules shared by every writer and reader.

Must not import :mod:`arkiv.database`: the database builds on this module.
"""

import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

from .bundle import _collision_key, _member_key, _within, safe_relpath
from .errors import ArkivWarning
from .readme import Readme, parse_readme
from .schema import CollectionSchema, load_schema_yaml

_UNSAFE_NAMES = (
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)

# Top-level directories with a fixed meaning in the archive layout, so no
# collection may take the name (compared after ``_collision_key``).
_RESERVED_NAMES = frozenset({"media", "site"})

# ``arkiv_format`` values a reader accepts (a missing value is accepted too);
# any other value is read as the newest format, with a warning.
_READABLE_FORMATS = ("0.2", "0.3")


def validate_collection_name(name: object) -> str:
    """Validate a collection name is safe for use as a file/directory name."""
    if not isinstance(name, str) or not name or not name.strip():
        raise ValueError(f"Collection name must be a non-empty string: {name!r}")
    if "/" in name or "\\" in name:
        raise ValueError(f"Collection name contains path separator: {name!r}")
    if name.startswith("."):
        raise ValueError(f"Collection name starts with dot: {name!r}")
    if name.lower() in _UNSAFE_NAMES:
        raise ValueError(f"Collection name is OS-reserved: {name!r}")
    return name


def _name_problems(names: Iterable[str]) -> List[str]:
    """Messages for reserved names and names equal under ``_collision_key``."""
    problems: List[str] = []
    seen: Dict[str, str] = {}
    for name in names:
        key = _collision_key(name)
        if key in _RESERVED_NAMES:
            problems.append(f"collection name {name!r} is reserved")
        if key in seen:
            problems.append(
                f"collections {seen[key]!r} and {name!r} are the same name on a "
                "case- or normalization-insensitive filesystem"
            )
        else:
            seen[key] = name
    return problems


def check_writer_names(names: Iterable[str]) -> None:
    """Refuse reserved names and names that collide under ``_collision_key``."""
    problems = _name_problems(names)
    if problems:
        raise ValueError("; ".join(problems))


def warn_reader_names(names: Iterable[str]) -> None:
    """The writer rule as warnings: a reader still reads what it is given."""
    for problem in _name_problems(names):
        warnings.warn(problem, ArkivWarning, stacklevel=2)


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


@dataclass
class CollectionSource:
    """Where one collection's records come from in the directory form."""

    name: str
    path: str  # archive-relative POSIX, e.g. "sub/data.jsonl"
    file: Path
    container: Optional[str]  # container dir ("sub"), None when the root lists it
    listed_description: Optional[str]  # ``description`` of the listing entry
    # ``description`` of the root ``contents`` entry naming the container
    # (``sub/``); None for a collection the root lists itself.
    container_description: Optional[str] = None


@dataclass
class ArchiveLayout:
    """What :func:`discover_layout` found in an archive directory."""

    root: Path
    readme: Optional[Readme]  # root README, None if absent
    containers: Dict[str, Optional[Readme]]  # dir -> its README (None: no README)
    collections: List[CollectionSource]  # in collection order
    # None: the root schema.yaml; a dir: that container's schema.yaml
    schemas: Dict[Optional[str], Dict[str, CollectionSchema]]


def _load_readme(path: Path, root: Path) -> Optional[Readme]:
    """Parse a README that is a regular file inside ``root``, else None."""
    if not path.is_file():
        return None
    # A README can be a symlink to a host file; its text would land in the
    # database and travel on in every export.
    _require_inside(path, root)
    readme = parse_readme(path)
    fmt = readme.frontmatter.get("arkiv_format")
    if fmt is not None and str(fmt) not in _READABLE_FORMATS:
        warnings.warn(
            f"unrecognized arkiv_format {fmt!r} in {path}; reading it as 0.3",
            ArkivWarning,
            stacklevel=3,
        )
    return readme


def _load_schemas(directory: Path, root: Path) -> Optional[Dict[str, CollectionSchema]]:
    """The ``schema.yaml`` in ``directory`` (inside ``root``), or None."""
    path = directory / "schema.yaml"
    if not path.is_file():
        return None
    _require_inside(path, root)
    return load_schema_yaml(path)


def _has_contents(readme: Optional[Readme]) -> bool:
    """True if ``readme`` has a ``contents`` key: present is authoritative
    (even null or ``[]``); only an absent key, or no README, means scan."""
    return readme is not None and "contents" in readme.frontmatter


def _listed_entries(readme: Readme, readme_path: Path) -> Iterator[Dict[str, Any]]:
    """The ``contents`` entries that name a path (anything else is skipped)."""
    for item in _contents_entries(readme.frontmatter, readme_path):
        if isinstance(item, dict) and "path" in item:
            yield item


def _scanned_jsonl(directory: Path, root: Path) -> List[Path]:
    """Root-level ``*.jsonl`` files of ``directory`` in name order: regular,
    non-hidden files that are not symlinks and stay inside ``root``."""
    return sorted(
        (
            p
            for p in directory.iterdir()
            if p.suffix == ".jsonl"
            and not p.name.startswith(".")
            and not p.is_symlink()
            and p.is_file()
            and _within(p, root)
        ),
        key=lambda p: p.name,
    )


def _entry_description(item: Optional[Dict[str, Any]]) -> Optional[str]:
    """The ``description`` of a ``contents`` entry, if it is a string."""
    description = item.get("description") if item is not None else None
    return description if isinstance(description, str) else None


class _LayoutBuilder:
    """Accumulates collections, refusing a name that appears twice (C10)."""

    def __init__(self, root: Path, readme: Optional[Readme]) -> None:
        self.layout = ArchiveLayout(root, readme, {}, [], {})
        self._seen: Dict[str, str] = {}

    def add(
        self,
        file: Path,
        container: Optional[str],
        item: Optional[Dict[str, Any]],
        container_item: Optional[Dict[str, Any]] = None,
    ) -> None:
        name = validate_collection_name(file.stem)
        path = file.relative_to(self.layout.root).as_posix()
        if name in self._seen:
            first = self._seen[name]
            why = (
                f"{path} is listed more than once"
                if first == path
                else f"{first}  and  {path}\n  both map to collection {name!r}. "
                "Rename one so each collection is unique within the archive."
            )
            raise ValueError(f"collection name collision: {name!r}\n  {why}")
        self._seen[name] = path
        self.layout.collections.append(
            CollectionSource(
                name=name,
                path=path,
                file=file,
                container=container,
                listed_description=_entry_description(item),
                container_description=_entry_description(container_item),
            )
        )

    def add_container(self, directory: Path, item: Dict[str, Any]) -> None:
        """Add the collections of a container directory (one level only);
        ``item`` is the root ``contents`` entry that names it."""
        root = self.layout.root
        container = directory.relative_to(root).as_posix()
        sub_path = directory / "README.md"
        sub = _load_readme(sub_path, root)
        self.layout.containers[container] = sub
        if sub is None or not _has_contents(sub):
            # No README, or none listing contents: same rule as the root.
            for file in _scanned_jsonl(directory, root):
                self.add(file, container, None, item)
        else:
            for sub_item in _listed_entries(sub, sub_path):
                entry = _resolve_contents_entry(directory, root, sub_item["path"])
                if entry == directory:
                    continue
                if entry.is_dir():
                    warnings.warn(
                        f"{sub_path}: directory entry {sub_item['path']!r} inside a "
                        "container is not imported (containers nest one level)",
                        ArkivWarning,
                        stacklevel=3,
                    )
                elif entry.suffix == ".jsonl" and entry.is_file():
                    self.add(entry, container, sub_item, item)
        schemas = _load_schemas(directory, root)
        if schemas is not None:
            self.layout.schemas[container] = schemas


def discover_layout(root: Path, readme: Optional[Path] = None) -> ArchiveLayout:
    """The one definition of what a collection is (spec section 4).

    - A ``contents`` key in the root README is authoritative: its ``.jsonl``
      file entries (case-sensitive) are collections, in listed order, and its
      directory entries are containers, expanded in place. A container's own
      README lists its ``.jsonl`` files; a container with no README falls
      back to its root ``*.jsonl`` files. ``contents: []`` (or null) means no
      collections.
    - With no ``contents`` key, or no README, every root-level ``*.jsonl``
      file is a collection, in name order.
    - Any other entry (``notes.pdf``, ``schema.yaml``, ``x.jsonl.gz``, a
      missing path) is informational and silently ignored.

    A collection is named by its file stem. The same name twice raises
    ``ValueError``. Reserved (``media``, ``site``) and case-colliding names
    are read with a warning, as are an unrecognized ``arkiv_format`` and a
    directory entry inside a container README. ``readme`` defaults to
    ``root / "README.md"``.
    """
    root = Path(root)
    readme_path = root / "README.md" if readme is None else Path(readme)
    root_readme = _load_readme(readme_path, root)
    builder = _LayoutBuilder(root, root_readme)

    if root_readme is not None and _has_contents(root_readme):
        for item in _listed_entries(root_readme, readme_path):
            entry = _resolve_contents_entry(root, root, item["path"])
            if entry == root:
                continue
            if entry.is_dir():
                builder.add_container(entry, item)
            elif entry.suffix == ".jsonl" and entry.is_file():
                builder.add(entry, None, item)
    else:
        for file in _scanned_jsonl(root, root):
            builder.add(file, None, None)

    schemas = _load_schemas(root, root)
    if schemas is not None:
        builder.layout.schemas[None] = schemas
    warn_reader_names(c.name for c in builder.layout.collections)
    return builder.layout
