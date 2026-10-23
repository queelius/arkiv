"""Universal record format."""

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple, Union


def canonical_timestamp(ts: Any) -> Optional[str]:
    """The canonical UTC form of a zoned timestamp, or None if *ts* is not zoned.

    Canonical is ``YYYY-MM-DDTHH:MM:SS.ffffffZ``, rendered with explicit field
    formatting (never ``isoformat()``) and parsed with ``strptime`` (never
    ``fromisoformat``), so the accepted set and the output are the same on
    every supported Python. "Zoned" means RFC 3339 date-time with three
    relaxations: a space in place of ``T``, a fraction of 1 to 9 digits
    (cut, not rounded, to 6), and a lowercase ``z``. Anything else (naive,
    date-only, ISO basic format, ``+0500``, out-of-range fields, a year that
    leaves 0001-9999 once converted to UTC) is not zoned.
    """
    if not isinstance(ts, str) or len(ts) < 20:
        return None
    # Work on a copy: normalize the separator and the Z.
    s = ts
    if s[10] == " ":
        s = s[:10] + "T" + s[11:]
    if s[-1] == "z":
        s = s[:-1] + "Z"
    # Zone: "Z" or +HH:MM / -HH:MM, found by position.
    if s[-1] == "Z":
        body, zone = s[:-1], "Z"
    elif s[-6] in "+-" and s[-3] == ":":
        body, zone = s[:-6], s[-6:]
        if not (zone[1:3] + zone[4:6]).isascii():
            return None
    else:
        return None
    # Fraction: a "." at position 19 followed by 1 to 9 ASCII digits.
    fmt = "%Y-%m-%dT%H:%M:%S"
    if len(body) > 19:
        frac = body[20:]
        if body[19] != "." or not 1 <= len(frac) <= 9:
            return None
        if not frac.isascii() or not frac.isdigit():
            return None
        body = body[:20] + frac[:6]
        fmt += ".%f"
    try:
        dt = datetime.strptime(body + zone, fmt + "%z")
        # strptime is lenient (unpadded fields, non-ASCII digits): require the
        # date and time to read back exactly as written.
        if body[:19] != (
            f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}"
            f"T{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}"
        ):
            return None
        u = dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None
    return (
        f"{u.year:04d}-{u.month:02d}-{u.day:02d}"
        f"T{u.hour:02d}:{u.minute:02d}:{u.second:02d}.{u.microsecond:06d}Z"
    )


def normalize_timestamp(ts: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Normalize a zoned ISO 8601 timestamp to canonical UTC.

    Returns ``(canonical, original_if_changed)``:

    - A timestamp carrying a timezone (see ``canonical_timestamp`` for the
      accepted grammar) is converted to UTC and rendered as
      ``YYYY-MM-DDTHH:MM:SS.ffffffZ``; the exact original string is returned
      alongside it so callers can preserve it losslessly.
    - A naive (zoneless) timestamp cannot be normalized without assuming a
      zone, so it is returned unchanged with ``original = None``. So is a
      date-only value, an empty/None value, or an unparseable string.
    - A timestamp already in canonical form is returned unchanged with
      ``original = None``.

    Normalizing the stored timestamp is what makes lexicographic ordering
    equal chronological ordering and makes ``--since``/``--until`` slices
    correct across timezone offsets.
    """
    if not ts or not isinstance(ts, str):
        return ts, None
    canonical = canonical_timestamp(ts)
    if canonical is None or canonical == ts:
        return ts, None
    return canonical, ts


def _json_safe(value: Any) -> Any:
    """A copy of *value* that strict JSON can represent.

    Every non-finite float (``nan``, ``inf``, ``-inf``) inside mappings,
    lists, and tuples is replaced by ``str(value)``: ``json.dumps`` would
    otherwise write the non-standard ``NaN``/``Infinity`` tokens, which
    strict readers (JavaScript's ``JSON.parse``, jq, most other languages)
    reject. Callers serialize the result with ``allow_nan=False`` so nothing
    slips through. Any ``Mapping`` (a ``MappingProxyType``, say) becomes a
    ``dict``, as JSON holds it.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Mapping):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


@dataclass
class Record:
    """A single arkiv record.

    All fields optional. Any valid JSON object is a valid record.
    """

    mimetype: Optional[str] = None
    uri: Optional[str] = None
    content: Optional[str] = None
    timestamp: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dict, excluding None fields."""
        return {
            f.name: getattr(self, f.name)
            for f in fields(self)
            if getattr(self, f.name) is not None
        }

    def json_safe(self) -> "Record":
        """This record as its JSON line holds it: the values :meth:`to_json`
        serializes, with every non-finite float as its string
        (``_json_safe``). Schema discovery takes this form, so a schema
        describes exactly what the JSONL holds."""
        return Record(**_json_safe(self.to_dict()))

    def to_json(self) -> str:
        """Serialize to JSON string."""
        return json.dumps(
            _json_safe(self.to_dict()), ensure_ascii=False, allow_nan=False
        )


KNOWN_FIELDS = {f.name for f in fields(Record)}

# The known fields that must be strings: every Record field but ``metadata``.
_STRING_FIELDS = tuple(f.name for f in fields(Record) if f.name != "metadata")


def parse_record(data: Dict[str, Any]) -> Record:
    """Parse a dict into a Record.

    Known fields (mimetype, uri, content, timestamp, metadata) are
    extracted. Unknown fields are merged into metadata, but an explicit
    ``metadata`` object wins over a colliding top-level field: the
    structured value is authoritative and is never silently clobbered by a
    stray field of the same name. (Use ``arkiv detect`` to surface such
    collisions.)

    Input is permissive: a known field with the wrong type is kept, never
    fatal. A ``null`` known field is the same as an absent one. A
    ``metadata`` that is not an object, or a string field (mimetype, uri,
    content, timestamp) that is not a string, is treated as an unknown
    field: it is moved into metadata under its own name and the record
    field is left ``None``. The same precedence applies to these moved
    fields.
    """
    explicit: Dict[str, Any] = {}
    extra: Dict[str, Any] = {}
    raw_metadata = data.get("metadata")
    if isinstance(raw_metadata, dict):
        explicit = dict(raw_metadata)
    elif raw_metadata is not None:
        extra["metadata"] = raw_metadata

    strings: Dict[str, Optional[str]] = {}
    for name in _STRING_FIELDS:
        value = data.get(name)
        if value is None or isinstance(value, str):
            strings[name] = value
        else:
            strings[name] = None
            extra[name] = value

    # Collect unknown fields too; explicit metadata keys take precedence.
    unknown = {k: v for k, v in data.items() if k not in KNOWN_FIELDS}
    metadata = {**unknown, **extra, **explicit}

    return Record(metadata=metadata or None, **strings)


def parse_jsonl(path: Union[str, Path]) -> Iterator[Record]:
    """Parse a JSONL file, yielding Records.

    Skips blank lines and invalid JSON. A leading UTF-8 byte order mark
    (written by some Windows editors) is ignored, not read as part of the
    first record.
    """
    with open(path, "r", encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                yield parse_record(data)
