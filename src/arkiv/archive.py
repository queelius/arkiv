"""Archive-level rules shared by every writer and reader.

Must not import :mod:`arkiv.database`: the database builds on this module.
"""

import warnings
from typing import Dict, Iterable, List

from .bundle import _collision_key
from .errors import ArkivWarning

_UNSAFE_NAMES = (
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)

# Top-level directories with a fixed meaning in the archive layout, so no
# collection may take the name (compared after ``_collision_key``).
_RESERVED_NAMES = frozenset({"media", "site"})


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
