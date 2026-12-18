"""Archive-level rules shared by every writer and reader.

Must not import :mod:`arkiv.database`: the database builds on this module.
"""

import json
import os
import tempfile
import warnings
from dataclasses import dataclass, field
from datetime import datetime as _datetime
from datetime import timezone
from pathlib import Path, PurePosixPath
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Set,
    Tuple,
    Union,
)

import yaml

from . import __version__
from .bundle import (
    _MEDIA_TOP,
    Member,
    PathLike,
    _collision_key,
    _member_key,
    _normalized_members,
    _within,
    bundle_format,
    iter_media_files,
    safe_relpath,
    write_bundle,
)
from .errors import ArkivWarning
from .readme import Readme, parse_readme, render_readme
from .record import _STRING_FIELDS, Record, _json_safe, parse_record
from .render import inject_schema_block, render_schema_details, render_schema_summary
from .schema import (
    CollectionSchema,
    FieldEntry,
    SchemaAccumulator,
    SchemaEntry,
    load_schema_yaml,
    merge_collection,
    render_schema_yaml,
)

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

# The ``arkiv_format`` every writer stamps.
ARKIV_FORMAT = "0.3"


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
    rel = contents_relpath(raw)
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


def contents_relpath(raw: object) -> str:
    """The one rule for a ``contents`` entry's ``path``, shared by the reader
    (:func:`_resolve_contents_entry`) and the writers' template check.

    Normalize like a bundle member name (``./a`` and ``a//b`` as 0.4.1 read
    them; ``a/`` is a directory entry), then validate with ``safe_relpath``.
    The bare ``.`` (from ``""``, ``"."`` or ``"./"``) is the base directory
    itself, which callers ignore. A non-string, absolute, ``..``-containing,
    backslash or NUL path raises ``ValueError``.
    """
    unsafe = ValueError(f"unsafe contents path (must stay inside the archive): {raw!r}")
    if not isinstance(raw, str):
        raise unsafe
    rel = _member_key(raw)
    if rel != ".":
        try:
            safe_relpath(rel)
        except ValueError:
            raise unsafe from None
    return rel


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


class _LayoutBuilder:
    """Accumulates collections, refusing a name that appears twice (C10)."""

    def __init__(self, root: Path, readme: Optional[Readme], schemas: bool) -> None:
        self.layout = ArchiveLayout(root, readme, {}, [], {})
        self._seen: Dict[str, str] = {}
        self._schemas = schemas

    def add(
        self, file: Path, container: Optional[str], item: Optional[Dict[str, Any]]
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
        description = item.get("description") if item is not None else None
        self.layout.collections.append(
            CollectionSource(
                name=name,
                path=path,
                file=file,
                container=container,
                listed_description=(
                    description if isinstance(description, str) else None
                ),
            )
        )

    def add_container(self, directory: Path) -> None:
        """Add the collections of a container directory (one level only)."""
        root = self.layout.root
        container = directory.relative_to(root).as_posix()
        sub_path = directory / "README.md"
        sub = _load_readme(sub_path, root)
        self.layout.containers[container] = sub
        if sub is None or not _has_contents(sub):
            # No README, or none listing contents: same rule as the root.
            for file in _scanned_jsonl(directory, root):
                self.add(file, container, None)
        else:
            for item in _listed_entries(sub, sub_path):
                entry = _resolve_contents_entry(directory, root, item["path"])
                if entry == directory:
                    continue
                if entry.is_dir():
                    warnings.warn(
                        f"{sub_path}: directory entry {item['path']!r} inside a "
                        "container is not imported (containers nest one level)",
                        ArkivWarning,
                        stacklevel=3,
                    )
                elif entry.suffix == ".jsonl" and entry.is_file():
                    self.add(entry, container, item)
        if self._schemas:
            schemas = _load_schemas(directory, root)
            if schemas is not None:
                self.layout.schemas[container] = schemas


def discover_layout(
    root: Path, readme: Optional[Path] = None, *, schemas: bool = True
) -> ArchiveLayout:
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
    ``root / "README.md"``. With ``schemas=False`` no ``schema.yaml`` is
    read (``ArchiveLayout.schemas`` stays empty): pruning needs only the
    collections, and an unreadable old schema must not block the write
    that replaces it.
    """
    root = Path(root)
    readme_path = root / "README.md" if readme is None else Path(readme)
    root_readme = _load_readme(readme_path, root)
    builder = _LayoutBuilder(root, root_readme, schemas)

    if root_readme is not None and _has_contents(root_readme):
        for item in _listed_entries(root_readme, readme_path):
            entry = _resolve_contents_entry(root, root, item["path"])
            if entry == root:
                continue
            if entry.is_dir():
                builder.add_container(entry)
            elif entry.suffix == ".jsonl" and entry.is_file():
                builder.add(entry, None, item)
    else:
        for file in _scanned_jsonl(root, root):
            builder.add(file, None, None)

    if schemas:
        root_schemas = _load_schemas(root, root)
        if root_schemas is not None:
            builder.layout.schemas[None] = root_schemas
    warn_reader_names(c.name for c in builder.layout.collections)
    return builder.layout


# -- the member builder (spec sections 1, 2) ----------------------------------


@dataclass
class CollectionSpec:
    """One collection to write: its records and its curated documentation."""

    name: str
    path: str  # archive-relative, decision 14
    records: Iterable[Record]
    description: Optional[str] = None
    uri: Optional[str] = None
    field_docs: Dict[str, str] = field(default_factory=dict)
    key_docs: Dict[str, SchemaEntry] = field(default_factory=dict)  # curated only


@dataclass
class ArchiveSpec:
    """Everything :func:`build_members` needs to produce an archive."""

    frontmatter: Dict[str, Any]  # root frontmatter; "contents" is ignored, rebuilt
    body: str
    collections: List[CollectionSpec]  # in collection order
    contents: Optional[List[Any]] = None  # root contents template (decision 5)
    containers: Dict[str, Optional[Readme]] = field(default_factory=dict)
    media: Mapping[str, Member] = field(default_factory=dict)  # keys "media/..."
    forced_layout: bool = False


@dataclass
class BuiltArchive:
    """The member set of an archive, with what was learned writing it."""

    members: Dict[str, Member]
    schemas: Dict[str, CollectionSchema]  # in collection order
    record_counts: Dict[str, int]


def _check_collection_path(name: str, raw: object) -> PurePosixPath:
    """Decision 14: a safe relative path ``<dirs>/<name>.jsonl``, outside the
    reserved ``media/`` and ``site/`` directories."""
    try:
        rel = safe_relpath(raw)
    except ValueError:
        raise ValueError(f"collection {name!r}: unsafe path {raw!r}") from None
    if rel.suffix != ".jsonl" or rel.stem != name:
        raise ValueError(
            f"collection {name!r}: path {raw!r} must end in {name + '.jsonl'!r}"
        )
    if len(rel.parts) > 1 and _collision_key(rel.parts[0]) in _RESERVED_NAMES:
        raise ValueError(
            f"collection {name!r}: path {raw!r} is inside the reserved "
            f"{rel.parts[0]}/ directory"
        )
    return rel


def _check_container_dir(raw: object) -> PurePosixPath:
    try:
        rel = safe_relpath(raw)
    except ValueError:
        raise ValueError(f"unsafe container directory: {raw!r}") from None
    if _collision_key(rel.parts[0]) in _RESERVED_NAMES:
        raise ValueError(f"container directory {raw!r} is reserved")
    return rel


def _check_contents_template(contents: object, where: str) -> None:
    """A ``contents`` template is a list (or None) whose entries' ``path``,
    where present, passes the reader's rule (:func:`contents_relpath`);
    anything else would be written back as a README the next import
    refuses."""
    if contents is None:
        return
    if not isinstance(contents, list):
        raise ValueError(
            f"{where} contents must be a list, not {type(contents).__name__}"
        )
    for item in contents:
        if isinstance(item, dict) and "path" in item:
            try:
                contents_relpath(item["path"])
            except ValueError as e:
                raise ValueError(f"{where}: {e}") from None


def check_media_path(raw: object) -> PurePosixPath:
    """The one media-path rule: a safe relative path (``safe_relpath``)
    naming a file below ``media/``. Checked on the raw string, before any
    filesystem access, so ``media/../x``, ``media//x`` and ``./media/x`` are
    refused. Raises ``ValueError``; callers may re-raise with their own
    message."""
    try:
        rel = safe_relpath(raw)
    except ValueError:
        raise ValueError(f"unsafe media path: {raw!r}") from None
    if len(rel.parts) < 2 or rel.parts[0] != _MEDIA_TOP:
        raise ValueError(f"media path must be under {_MEDIA_TOP}/: {raw!r}")
    return rel


def collection_path(name: str, nested: bool) -> str:
    """Where a forced layout puts a collection: ``<name>/<name>.jsonl``
    in its own container when ``nested``, else ``<name>.jsonl`` at the root.
    Shared by ``write_archive`` and ``Database.export``."""
    return f"{name}/{name}.jsonl" if nested else f"{name}.jsonl"


def container_readme(name: str, description: Optional[str]) -> Readme:
    """The README template of the per-collection container a nested layout
    creates: the collection's ``name``, and its ``description`` when it has
    text. Shared by ``write_archive`` and ``Database.export``."""
    frontmatter: Dict[str, Any] = {"name": name}
    if isinstance(description, str) and description:
        frontmatter["description"] = description
    return Readme(frontmatter=frontmatter, body="")


def _container_of(path: PurePosixPath, containers: Iterable[str]) -> Optional[str]:
    """Decision 3: the container whose directory is a proper prefix of
    ``path`` (the deepest one, if several are), or None for the root."""
    best: Optional[PurePosixPath] = None
    for raw in containers:
        d = PurePosixPath(raw)
        n = len(d.parts)
        if n < len(path.parts) and path.parts[:n] == d.parts:
            if best is None or n > len(best.parts):
                best = d
    return None if best is None else best.as_posix()


def _entry_path(item: Any) -> Optional[str]:
    if isinstance(item, dict):
        path = item.get("path")
        if isinstance(path, str):
            return path
    return None


def _merged(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    """``old`` regenerated from ``new``: keys keep their position, ``old``'s
    other keys survive, and a ``description`` ``new`` lacks is removed."""
    out = {}
    for key, value in old.items():
        if key in new:
            out[key] = new[key]
        elif key != "description":
            out[key] = value
    for key, value in new.items():
        out.setdefault(key, value)
    return out


def merge_contents(
    template: Optional[List[Any]],
    collection_entries: List[Dict[str, Any]],
    container_entries: List[Dict[str, Any]],
    *,
    forced: bool,
    dirs_are_containers: bool,
) -> List[Any]:
    """A README's ``contents``: the template merged with what is written
    (decision 5; the one merge, for root and container READMEs alike).

    ``collection_entries`` are the collections this README lists and
    ``container_entries`` the containers it lists (``{"path": "dir/"}``),
    each in collection order. Template entries keep their position:

    - a ``.jsonl`` entry is regenerated from the collection of the same name
      (its other keys kept, a description the new entry lacks removed), or
      dropped if that collection is not listed here;
    - with ``dirs_are_containers`` (the root README, where every directory
      entry is a container, spec section 4), a directory entry is one ending
      in ``/`` or naming a listed container. One naming a listed container
      is kept verbatim (its description is the user's); any other is a
      container that is gone, and is dropped. An entry without the slash
      that names no listed container cannot be told from a file, and is
      kept verbatim;
    - without it (a container README, where containers nest one level),
      directory entries are informational and kept verbatim, forced layout
      or not;
    - every other entry is kept verbatim.

    Under a forced layout the template's ``.jsonl`` entries and, with
    ``dirs_are_containers``, its directory entries are dropped, and only its
    other entries are kept. Collections, then containers, not yet placed
    are appended in the order given.
    """
    if template is not None and not isinstance(template, list):
        raise ValueError(
            f"contents must be a list, not {type(template).__name__}: {template!r}"
        )
    collections = {PurePosixPath(e["path"]).stem: dict(e) for e in collection_entries}
    containers = {_member_key(e["path"]): dict(e) for e in container_entries}
    placed: Set[str] = set()
    placed_dirs: Set[str] = set()
    out: List[Any] = []
    for item in template or []:
        path = _entry_path(item)
        if path is not None:
            key = _member_key(path)
            if key.endswith(".jsonl") and not path.endswith("/"):
                name = PurePosixPath(key).stem
                if not forced and name in collections and name not in placed:
                    out.append(_merged(item, collections[name]))
                    placed.add(name)
                continue
            if dirs_are_containers and (key in containers or path.endswith("/")):
                if not forced and key in containers and key not in placed_dirs:
                    out.append(item)
                    placed_dirs.add(key)
                continue
        out.append(item)
    out.extend(e for name, e in collections.items() if name not in placed)
    out.extend(e for key, e in containers.items() if key not in placed_dirs)
    return out


def _stamped(frontmatter: Mapping[str, Any], contents: List[Any]) -> Dict[str, Any]:
    """``frontmatter`` with arkiv's keys set, each in place if present, else
    appended in the order ``arkiv_format``, ``contents``, ``arkiv_writer``."""
    out = dict(frontmatter)
    out["arkiv_format"] = ARKIV_FORMAT
    out["contents"] = contents
    out["arkiv_writer"] = f"arkiv {__version__}"
    return out


def _collection_entry(path: str, schema: CollectionSchema) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"path": path}
    if schema.description:
        entry["description"] = schema.description
    return entry


def _container_entry(directory: str, readme: Optional[Readme]) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"path": f"{directory}/"}
    description = readme.frontmatter.get("description") if readme else None
    if isinstance(description, str):
        entry["description"] = description
    return entry


def _curated(spec: CollectionSpec) -> CollectionSchema:
    return CollectionSchema(
        description=spec.description,
        uri=spec.uri,
        fields={n: FieldEntry(description=d) for n, d in spec.field_docs.items()},
        metadata_keys=dict(spec.key_docs),
    )


def _write_jsonl(spec: CollectionSpec, out: Path) -> CollectionSchema:
    """Stream ``spec.records`` once into ``out``, discovering the schema in
    the same pass from exactly what is written (``Record.json_safe``: a
    ``nan`` is described as the string ``"nan"`` the line holds)."""
    acc = SchemaAccumulator()
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:
        for record in spec.records:
            safe = record.json_safe()
            f.write(safe.to_json().encode("utf-8") + b"\n")
            acc.add(safe)
    return merge_collection(acc.result(), _curated(spec))


def build_members(spec: ArchiveSpec, stage_dir: Path) -> BuiltArchive:
    """The one member builder, shared by ``write_archive`` and
    ``Database.export`` (spec section 1).

    Validates everything first (collection names and paths, container
    directories, media keys, member names), raising ``ValueError`` before
    anything is written. Then streams each collection's records once into
    ``stage_dir / path``, feeding schema discovery as it goes, and renders
    the root README and ``schema.yaml`` and those of every container that
    has a README template. JSONL members are :class:`~pathlib.Path` objects
    under ``stage_dir``; media members are passed through as given.

    The README frontmatter is ``spec.frontmatter`` with ``arkiv_format``,
    ``contents`` (from :func:`merge_contents`) and ``arkiv_writer`` set.
    ``generator``, ``datetime`` and any opening paragraph are the caller's.
    A container's ``record_count`` is dropped (decision 6). A container whose
    template is ``None`` has no README (decision 2): it is listed in the root
    ``contents`` and its collections, which must sit directly in it, are
    found by the directory scan on import.
    """
    stage_dir = Path(stage_dir)
    collections = spec.collections
    for c in collections:
        validate_collection_name(c.name)
    check_writer_names(c.name for c in collections)
    for directory in spec.containers:
        _check_container_dir(directory)
    placement: Dict[str, Optional[str]] = {}
    for c in collections:
        rel = _check_collection_path(c.name, c.path)
        container = _container_of(rel, spec.containers)
        if container is not None and spec.containers[container] is None:
            if rel.parent.as_posix() != container:
                raise ValueError(
                    f"collection {c.name!r} at {c.path!r} is below {container}/, "
                    "which has no README, so it would not be found on import"
                )
        placement[c.name] = container
    for key in spec.media:
        check_media_path(key)
    _check_contents_template(spec.contents, "README")
    for directory, template in spec.containers.items():
        if template is not None:
            _check_contents_template(
                template.frontmatter.get("contents"), f"{directory}/README.md"
            )
    written = [d for d, readme in spec.containers.items() if readme is not None]
    planned: Dict[str, Member] = {c.path: b"" for c in collections}
    for prefix in ["", *(f"{d}/" for d in written)]:
        planned[f"{prefix}README.md"] = b""
        planned[f"{prefix}schema.yaml"] = b""
    planned.update(spec.media)
    _normalized_members(planned)  # names and content types, before writing

    members: Dict[str, Member] = {}
    schemas: Dict[str, CollectionSchema] = {}
    counts: Dict[str, int] = {}
    for c in collections:
        out = stage_dir / c.path
        schemas[c.name] = _write_jsonl(c, out)
        counts[c.name] = schemas[c.name].record_count
        members[c.path] = out

    # Containers in collection order (each at its first collection), then
    # any that hold none, in the order given.
    order: List[str] = [d for d in placement.values() if d is not None]
    order.extend(spec.containers)
    container_dirs = list(dict.fromkeys(order))
    root_contents = merge_contents(
        spec.contents,
        [
            _collection_entry(c.path, schemas[c.name])
            for c in collections
            if placement[c.name] is None
        ],
        [_container_entry(d, spec.containers[d]) for d in container_dirs],
        forced=spec.forced_layout,
        dirs_are_containers=True,
    )
    root = Readme(
        _stamped(spec.frontmatter, root_contents),
        inject_schema_block(
            spec.body, render_schema_summary(schemas, heading="## Collections")
        ),
    )
    members["README.md"] = render_readme(root).encode("utf-8")
    members["schema.yaml"] = render_schema_yaml(schemas).encode("utf-8")

    for d, template in spec.containers.items():
        if template is None:
            continue
        inside = [c for c in collections if placement[c.name] == d]
        own = {c.name: schemas[c.name] for c in inside}
        frontmatter = dict(template.frontmatter)
        frontmatter.pop("record_count", None)  # live data, kept in schema.yaml
        contents = merge_contents(
            template.frontmatter.get("contents"),
            [
                _collection_entry(
                    PurePosixPath(c.path).relative_to(d).as_posix(), schemas[c.name]
                )
                for c in inside
            ],
            [],
            forced=spec.forced_layout,
            dirs_are_containers=False,
        )
        readme = Readme(
            _stamped(frontmatter, contents),
            inject_schema_block(template.body, render_schema_details(own)),
        )
        members[f"{d}/README.md"] = render_readme(readme).encode("utf-8")
        members[f"{d}/schema.yaml"] = render_schema_yaml(own).encode("utf-8")

    members.update(spec.media)
    return BuiltArchive(members=members, schemas=schemas, record_counts=counts)


# -- re-export into an existing directory (spec section 2) --------------------


@dataclass
class StalePaths:
    """What a re-export removes from the directory it writes over."""

    files: List[str]  # previous collection JSONL and media files not in the new set
    containers: List[str]  # previous container dirs no longer written (decision 8)


def _member_dirs(names: Iterable[str]) -> Set[str]:
    """Every directory that holds a member, at any depth."""
    dirs: Set[str] = set()
    for name in names:
        parts = PurePosixPath(_member_key(name)).parts
        for i in range(1, len(parts)):
            dirs.add("/".join(parts[:i]))
    return dirs


def previous_layout(target: Path) -> Optional[ArchiveLayout]:
    """The collections and containers of the arkiv archive already at
    ``target``, or None when there is none to prune: no ``README.md``, or
    one whose frontmatter has no ``contents`` key (a hand-written README
    says nothing about which files are collections; decision 7, tightened
    by final review F7). No ``schema.yaml`` is read (F9). An existing README
    that cannot be read raises ``ValueError``: pruning blind could leave a
    stale collection behind."""
    target = Path(target)
    readme_path = target / "README.md"
    if not readme_path.is_file():
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            if not _has_contents(_load_readme(readme_path, target)):
                return None
            return discover_layout(target, schemas=False)
    except ValueError as e:
        raise ValueError(
            f"the existing archive at {target} cannot be read to re-export "
            f"over it: {e}"
        ) from e


def stale_paths(target: Path, members: Mapping[str, Member]) -> StalePaths:
    """What writing ``members`` over ``target`` leaves stale.

    Only an existing arkiv archive is pruned: without a ``target/README.md``
    whose frontmatter has a ``contents`` key, nothing is stale (decision 7,
    tightened by F7; see :func:`previous_layout`). Otherwise the stale files
    are the previous collection files (by :func:`discover_layout`) and the
    files under ``media/`` (:func:`~arkiv.bundle.iter_media_files`) that are
    not members, and the stale containers are the previous container
    directories that hold no member. Every other file
    (a listed ``notes.pdf``, ``SHA256SUMS``, ``site/``) is user data and
    never stale. An existing README that cannot be read raises
    ``ValueError`` (see :func:`previous_layout`).
    """
    target = Path(target)
    layout = previous_layout(target)
    if layout is None:
        return StalePaths(files=[], containers=[])
    # Compared under ``_collision_key``: on a case- or normalization-
    # insensitive filesystem (APFS, NTFS) ``Books.jsonl`` *is* the
    # ``books.jsonl`` just written, and deleting it would delete the new file.
    new = {_member_key(n) for n in members}
    new_keys = {_collision_key(n) for n in new}
    files = [
        c.path for c in layout.collections if _collision_key(c.path) not in new_keys
    ]
    for name, _ in iter_media_files(target):
        if _collision_key(name) not in new_keys:
            files.append(name)
    used = {_collision_key(d) for d in _member_dirs(new)}
    containers = [d for d in layout.containers if _collision_key(d) not in used]
    return StalePaths(files=list(dict.fromkeys(files)), containers=containers)


# What arkiv itself writes into a container directory (decision 8).
_CONTAINER_FILES = frozenset({"README.md", "schema.yaml"})


def _plain_path(target: Path, rel: str) -> Optional[Path]:
    """``target / rel`` if no component below ``target`` is a symlink and it
    stays inside ``target``; else None, so nothing is deleted through a
    link."""
    path = target
    for part in PurePosixPath(rel).parts:
        path = path / part
        if path.is_symlink():
            return None
    return path if _within(path, target) else None


def _remove_empty_dirs(target: Path, parts: Iterable[str]) -> None:
    """Remove ``target/<parts>`` and then its parents while they are empty,
    stopping at (and never removing) ``target``."""
    parts = tuple(parts)
    for i in range(len(parts), 0, -1):
        directory = target.joinpath(*parts[:i])
        if directory.is_symlink():
            return
        try:
            os.rmdir(directory)
        except OSError:  # not empty, or not there
            return


def _emptied_container_files(directory: Path, gone: Set[str]) -> List[Path]:
    """Decision 8: the ``README.md`` and ``schema.yaml`` of a stale container
    if nothing else is left in it once the entries named in ``gone`` are
    removed, else none (they may describe user files). A subdirectory always
    counts as left, so this never claims more than is deleted."""
    entries = [p for p in directory.iterdir() if p.name not in gone]
    if not {p.name for p in entries} <= _CONTAINER_FILES:
        return []
    return [p for p in entries if not p.is_symlink() and p.is_file()]


def planned_deletions(target: Path, stale: StalePaths) -> List[str]:
    """The files :func:`write_directory` deletes from ``target`` for
    ``stale``, as archive-relative paths, computed before anything is
    written: the stale files that exist (reached without a symlink), then
    the ``README.md`` and ``schema.yaml`` of each stale container left with
    nothing else (decision 8)."""
    target = Path(target)
    files: List[str] = []
    for rel in stale.files:
        path = _plain_path(target, rel)
        if path is not None and path.is_file():
            files.append(rel)
    out = list(files)
    for rel in stale.containers:
        directory = _plain_path(target, rel)
        if directory is None or not directory.is_dir():
            continue
        here = PurePosixPath(rel)
        gone = {PurePosixPath(f).name for f in files if PurePosixPath(f).parent == here}
        out.extend(
            (here / p.name).as_posix()
            for p in _emptied_container_files(directory, gone)
        )
    return out


def _check_media_members(target: Path, members: Mapping[str, Member]) -> None:
    """Refuse a ``media/`` member that would land outside ``target/media``
    (through a symlink inside it, or a symlinked ``media/`` itself), where it
    could overwrite ``README.md`` or a collection file."""
    media = target / _MEDIA_TOP
    for name in members:
        if PurePosixPath(_member_key(name)).parts[0] != _MEDIA_TOP:
            continue
        if media.is_symlink() or not _within(target / name, media):
            raise ValueError(f"unsafe asset path (escapes {_MEDIA_TOP}/): {name!r}")


def write_directory(
    target: Path, members: Mapping[str, Member], stale: StalePaths
) -> None:
    """Write ``members`` into the directory ``target`` and prune ``stale``.

    Each member is replaced atomically (:func:`write_bundle`). Then the
    stale files are deleted and directories left empty by that removed,
    stopping at ``target``. Last, a stale container loses its ``README.md``
    and ``schema.yaml`` only if nothing else is left in it (decision 8),
    since otherwise they may describe user files. Nothing outside
    ``target`` is touched and no symlink is followed; a stale path that is
    not a safe relative path, or a ``media/`` member that resolves outside
    ``target/media``, raises ``ValueError`` before anything is written.
    """
    target = Path(target)
    for rel in [*stale.files, *stale.containers]:
        try:
            safe_relpath(rel)
        except ValueError:
            raise ValueError(f"unsafe stale path: {rel!r}") from None
    _check_media_members(target, members)
    write_bundle(target, members)
    for rel in stale.files:
        path = _plain_path(target, rel)
        if path is not None and path.is_file():
            path.unlink()
            _remove_empty_dirs(target, PurePosixPath(rel).parts[:-1])
    for rel in stale.containers:
        directory = _plain_path(target, rel)
        if directory is None or not directory.is_dir():
            continue
        emptied = _emptied_container_files(directory, set())
        if not emptied and any(directory.iterdir()):
            continue
        for path in emptied:
            path.unlink()
        _remove_empty_dirs(target, PurePosixPath(rel).parts)


# -- write_archive (spec section 2) -------------------------------------------

# Media types a reader can be expected to open decades from now. Advice for
# producers, not a rule: arkiv checks nothing at runtime, and longecho keeps
# the authoritative list of durable formats.
RECOMMENDED_MEDIA_MIMETYPES: Tuple[str, ...] = (
    "image/png",
    "image/jpeg",
    "image/svg+xml",
    "application/pdf",
    "audio/flac",
    "audio/wav",
    "video/mp4",
    "text/plain",
    "text/markdown",
)

# Frontmatter keys arkiv sets itself; a producer's extras may not reuse them.
_OWN_FRONTMATTER = (
    "name",
    "description",
    "datetime",
    "generator",
    "arkiv_format",
    "contents",
    "arkiv_writer",
)

_STAGE_PREFIX = ".arkiv-stage-"


@dataclass(frozen=True)
class Collection:
    """One collection for :func:`write_archive`: its records and docs."""

    records: Iterable[Mapping[str, Any]]
    description: Optional[str] = None
    uri: Optional[str] = None  # URI template, e.g. "mail-memex://email/<message_id>"
    fields: Mapping[str, str] = field(default_factory=dict)  # mimetype/uri/... docs
    keys: Mapping[str, str] = field(default_factory=dict)  # metadata dotted paths


@dataclass(frozen=True)
class ArchiveResult:
    """What :func:`write_archive` wrote."""

    path: Path
    form: str  # "directory" | "zip" | "tar.gz"
    record_counts: Mapping[str, int]


def plain_paragraph(name: str, generator: str) -> str:
    """The opening paragraph of a README body, for a reader with no tools.

    One paragraph: what the archive is, who wrote it, and how to read it.
    Shared by :func:`write_archive` and ``Database.export``.
    """
    return (
        f"This is {name}, a personal data archive written by {generator} in "
        "the arkiv format. Each .jsonl file is one collection, with one JSON "
        "object per line, and any text editor can open it; schema.yaml "
        "describes the fields."
    )


def _check_yaml_extra(key: object, value: object) -> None:
    """A frontmatter extra must be a string key with a plain YAML value, or
    the README would not read back (``parse_readme`` uses ``safe_load``)."""
    if not isinstance(key, str):
        raise ValueError(f"frontmatter key {key!r} must be a string")
    try:
        yaml.safe_dump({key: value})
    except yaml.YAMLError:
        raise ValueError(
            f"frontmatter {key!r}: {type(value).__name__} is not plain YAML data"
        ) from None


def _check_identity(name: object, description: object, generator: object) -> None:
    """``name``, ``description`` and ``generator`` are each non-empty text;
    ``name`` and ``generator`` are one line, since :func:`plain_paragraph`
    puts them in one paragraph."""
    given = {"name": name, "description": description, "generator": generator}
    for arg, value in given.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{arg} must be a non-empty string, not {value!r}")
    for arg in ("name", "generator"):
        if "\n" in given[arg] or "\r" in given[arg]:
            raise ValueError(f"{arg} must be one line: {given[arg]!r}")


def _check_collection_docs(name: str, coll: "Collection") -> None:
    """A :class:`Collection`'s documentation is text, and ``fields`` names
    only the known string fields (metadata keys go in ``keys``)."""
    for attr in ("description", "uri"):
        value = getattr(coll, attr)
        if value is not None and not isinstance(value, str):
            raise ValueError(
                f"collection {name!r}: {attr} must be a string or None, "
                f"not {type(value).__name__}"
            )
    unknown = [key for key in coll.fields if key not in _STRING_FIELDS]
    if unknown:
        raise ValueError(
            f"collection {name!r}: fields documents the record fields "
            f"{', '.join(_STRING_FIELDS)}, not {unknown}; document metadata "
            "keys in keys"
        )


def _utc_stamp() -> str:
    return _datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalized(name: str, records: Iterable[Mapping[str, Any]]) -> Iterator[Record]:
    """Decision 10: each record as JSON would hold it, then as a ``Record``,
    one at a time, so the schema describes exactly what the JSONL holds."""
    for i, raw in enumerate(records):
        try:
            data = json.loads(json.dumps(_json_safe(raw), default=str))
        except (TypeError, ValueError) as e:
            # A key JSON cannot hold (a tuple), or a circular reference.
            raise ValueError(f"collection {name!r}: record {i}: {e}") from None
        if not isinstance(data, dict):
            raise ValueError(
                f"collection {name!r}: record {i} is not an object "
                f"({type(raw).__name__})"
            )
        yield parse_record(data)


def _collection_spec(name: str, coll: Collection, nested: bool) -> CollectionSpec:
    return CollectionSpec(
        name=name,
        path=collection_path(name, nested),
        records=_normalized(name, coll.records),
        description=coll.description,
        uri=coll.uri,
        field_docs=dict(coll.fields),
        key_docs={
            key: SchemaEntry(type="string", count=0, description=text)
            for key, text in coll.keys.items()
        },
    )


def _media_members(media: Mapping[str, Union[bytes, PathLike]]) -> Dict[str, Member]:
    out: Dict[str, Member] = {}
    for key, value in media.items():
        try:
            rel = safe_relpath(key)
        except ValueError:
            raise ValueError(f"unsafe media path: {key!r}") from None
        if isinstance(value, bytes):
            out[f"{_MEDIA_TOP}/{rel.as_posix()}"] = value
            continue
        try:
            source = Path(value)
        except TypeError:
            raise ValueError(
                f"media {key!r}: expected bytes or a path, got {type(value).__name__}"
            ) from None
        if not source.is_file():
            raise FileNotFoundError(f"media {key!r}: no such file: {source!s}")
        out[f"{_MEDIA_TOP}/{rel.as_posix()}"] = source
    return out


def _missing_ancestors(path: Path) -> List[Path]:
    """``path`` and its parents that do not exist yet, shallowest first."""
    missing: List[Path] = []
    for p in [path, *path.parents]:
        if p.exists():
            break
        missing.append(p)
    return missing[::-1]


def write_spec(
    path: PathLike,
    spec: ArchiveSpec,
    *,
    before_write: Optional[Callable[[StalePaths], None]] = None,
) -> Tuple[BuiltArchive, str]:
    """Write ``spec`` at ``path``: the one write pipeline, shared by
    :func:`write_archive` and ``Database.export``.

    The form follows the extension (``.zip``, ``.tar.gz``, ``.tgz`` give a
    bundle, anything else a directory). Members are built by
    :func:`build_members` into a ``.arkiv-stage-*`` directory (inside the
    target directory, or beside the bundle; decision 9), then written with
    :func:`write_directory` or :func:`write_bundle`. In the directory form a
    previous archive is pruned (:func:`stale_paths`), and ``before_write``,
    if given, is called with what will be pruned before anything is
    written; it may raise to stop the write. A bundle is not pruned and
    ``before_write`` is not called. The stage directory never survives, nor
    does a directory this call created when it fails. Returns the built
    archive and the form, ``"directory"``, ``"zip"`` or ``"tar.gz"``.
    """
    target = Path(path)
    fmt = bundle_format(target)
    if fmt not in ("dir", "zip", "tar.gz"):
        raise ValueError(f"cannot write {fmt!r} output: {target!s}")
    if fmt == "dir":
        if target.exists() and not target.is_dir():
            raise ValueError(f"not a directory: {target!s}")
        previous_layout(target)  # unreadable README: fail before any record is read
    holder = target if fmt == "dir" else target.parent
    created = _missing_ancestors(holder)
    try:
        holder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=holder, prefix=_STAGE_PREFIX) as stage:
            built = build_members(spec, Path(stage))
            if fmt == "dir":
                stale = stale_paths(target, built.members)
                if before_write is not None:
                    before_write(stale)
                write_directory(target, built.members, stale)
            else:
                write_bundle(target, built.members)
    except BaseException:
        for directory in reversed(created):
            try:
                directory.rmdir()
            except OSError:  # not empty, or already gone
                break
        raise
    return built, "directory" if fmt == "dir" else fmt


def write_archive(
    path: PathLike,
    collections: Mapping[str, Union[Collection, Iterable[Mapping[str, Any]]]],
    *,
    name: str,
    description: str,
    generator: str,
    readme_body: Optional[str] = None,
    frontmatter: Optional[Mapping[str, Any]] = None,
    media: Optional[Mapping[str, Union[bytes, PathLike]]] = None,
    nested: bool = False,
    datetime: Optional[str] = None,
) -> ArchiveResult:
    """Write an arkiv archive at ``path``; the one producer entry point.

    ``collections`` maps a collection name to a :class:`Collection`, or to a
    plain iterable of record mappings. Records are streamed once, each into
    its JSONL file and schema discovery together, so a generator is never
    materialized. Each record is normalized to the five known fields
    (unknown keys go into ``metadata``), and values JSON cannot hold
    (``datetime``, ``Decimal``, ``nan``) are written as strings, so every
    line is strict JSON. A declared collection with no records is written as
    an empty file.

    The form follows the extension: ``.zip``, ``.tar.gz`` and ``.tgz`` give
    a bundle, anything else a directory. The directory is the form to keep.
    A bundle is transport, not a source: to be seen by longecho, put it in a
    directory with a README. ``.jsonl`` and ``.jsonl.gz`` are refused.

    The README carries ``name``, ``description``, ``datetime`` (the current
    UTC time unless given; pass it for byte-identical output),
    ``generator``, ``arkiv_format``, ``contents`` and ``arkiv_writer``, then
    ``frontmatter`` extras such as ``{"uri_scheme": "mail-memex"}``; an extra
    that reuses one of those keys raises ``ValueError``. The body opens with
    :func:`plain_paragraph`, then ``readme_body``, then the schema summary.
    With ``nested`` each collection gets its own subdirectory, README and
    ``schema.yaml``.

    ``media`` maps a path relative to ``media/`` to the file's bytes or a
    path to read (streamed, never held whole). Prefer the types in
    :data:`RECOMMENDED_MEDIA_MIMETYPES`; longecho holds the durable list, and
    arkiv does not check.

    Writing over an existing arkiv directory (one whose README frontmatter
    has a ``contents`` key) is a re-export: the previous README's collection
    files that are no longer written are deleted, and
    ``media/`` ends up holding exactly ``media``. Every other file
    (``site/``, a listed ``notes.pdf``) is kept. A surviving
    ``SHA256SUMS`` now names changed files; ``longecho seal --update``
    renews it.

    ``name``, ``description`` and ``generator`` must be non-empty strings,
    and ``name`` and ``generator`` one line. A :class:`Collection`'s
    ``description`` and ``uri`` are strings or None, and its ``fields`` keys
    are known string fields (``mimetype``, ``uri``, ``content``,
    ``timestamp``). Names, paths, media keys, documentation and frontmatter
    are validated before any record is read. Files are written atomically, a bundle as a whole; a failure
    leaves no stage directory and no directory this call created.
    """
    target = Path(path)
    _check_identity(name, description, generator)
    extras = dict(frontmatter or {})
    clash = [k for k in extras if k in _OWN_FRONTMATTER]
    if clash:
        raise ValueError(
            f"frontmatter keys {clash} are set by write_archive; "
            "pass them as arguments or leave them out"
        )
    for key, value in extras.items():
        _check_yaml_extra(key, value)
    body = plain_paragraph(name, generator)
    if readme_body:
        body += "\n\n" + readme_body
    docs = {
        n: v if isinstance(v, Collection) else Collection(records=v)
        for n, v in collections.items()
    }
    for n, c in docs.items():
        _check_collection_docs(n, c)
    spec = ArchiveSpec(
        frontmatter={
            "name": name,
            "description": description,
            "datetime": datetime if datetime is not None else _utc_stamp(),
            "generator": generator,
            **extras,
        },
        body=body,
        collections=[_collection_spec(n, c, nested) for n, c in docs.items()],
        containers=(
            {n: container_readme(n, c.description) for n, c in docs.items()}
            if nested
            else {}
        ),
        media=_media_members(media or {}),
    )
    built, form = write_spec(target, spec)
    return ArchiveResult(path=target, form=form, record_counts=built.record_counts)
