"""Compressed bundle support for arkiv archives.

An arkiv directory (README.md + schema.yaml + *.jsonl) can be packed into a
single ``.zip`` or ``.tar.gz`` file for sharing. This module provides
symmetric ``pack_bundle`` / ``unpack_bundle`` helpers, plus an ``is_bundle``
detection function that the CLI uses to decide whether an input/output
path refers to a directory or a compressed bundle.

Compression choices are zip (DEFLATE) and tar.gz (gzip). Both are in the
Python standard library and supported by every OS; we avoid modern formats
like zstd/xz so bundles remain openable on any machine for decades.

Typical flow::

    # Pack a database into a bundle (from arkiv CLI):
    #   arkiv convert archive.db bundle.zip
    # -> library writes the directory form to a tempdir, then packs it.

    # Unpack a bundle into a database (from arkiv CLI):
    #   arkiv convert bundle.zip archive.db
    # -> library extracts bundle.zip to a tempdir, then imports from it.
"""
from __future__ import annotations

import gzip
import io
import json
import os
import secrets
import shutil
import stat
import tarfile
import tempfile
import unicodedata
import zipfile
import zlib
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import (
    IO,
    Any,
    Dict,
    Iterable,
    Iterator,
    Mapping,
    Optional,
    Set,
    Tuple,
    Union,
)

from .record import _json_safe

PathLike = Union[str, Path]


def _format_of(path: PathLike) -> Optional[str]:
    """Return ``'zip'``, ``'tar.gz'``, or None."""
    s = str(path).lower()
    if s.endswith(".zip"):
        return "zip"
    if s.endswith(".tar.gz") or s.endswith(".tgz"):
        return "tar.gz"
    return None


# Bundles may come from untrusted sources (a published SPA's arkiv export,
# a shared .zip), so every read is bounded: a cap on the decompressed size
# of what is read, and on the length of one JSONL line, which is otherwise
# read into memory whole.
_MAX_MEMBER_BYTES = 8 * 1024**3  # 8 GiB decompressed, as for unpack_bundle
_MAX_LINE_CHARS = 64 * 1024**2  # one record

# What the stdlib raises while *reading the data* of a corrupt or truncated
# compressed member (a bad deflate or gzip stream, a short stream, a failed
# zip CRC, a tar member cut short). The one list the streaming path
# (_BoundedReader) and the extraction path (_ARCHIVE_ERRORS) both draw from,
# so they cannot drift.
_CORRUPT_DATA_ERRORS = (
    zlib.error,
    EOFError,
    gzip.BadGzipFile,
    zipfile.BadZipFile,
    tarfile.ReadError,
)
# Everything a corrupt, truncated, or unextractable archive raises.
_ARCHIVE_ERRORS = (OSError, tarfile.TarError) + _CORRUPT_DATA_ERRORS
# What zipfile raises on *opening* a member it cannot decode: an unsupported
# compression method (NotImplementedError) or an encrypted entry
# (RuntimeError, "password required"). RuntimeError is too broad to catch
# anywhere else, so the mapping is confined to those calls (see
# _zip_member_errors).
_ZIP_UNREADABLE_ERRORS = (NotImplementedError, RuntimeError)


class _BoundedReader(io.RawIOBase):
    """A binary stream that raises once more than *limit* bytes are read:
    a guard against decompression bombs in sources with no trustworthy
    declared size (gzip streams above all)."""

    def __init__(self, raw: IO[bytes], limit: int) -> None:
        self._raw = raw
        self._left = limit

    def readable(self) -> bool:
        return True

    def readinto(self, b: Any) -> int:
        try:
            n = self._raw.readinto(b)  # type: ignore[attr-defined]
        except _CORRUPT_DATA_ERRORS as e:
            raise ValueError("corrupt or truncated compressed data") from e
        self._left -= n
        if self._left < 0:
            raise ValueError("bundle member exceeds the decompressed size limit")
        return n


def _text(raw: IO[bytes], limit: int) -> IO[str]:
    # utf-8-sig: a leading byte order mark is dropped rather than left to
    # make the first JSONL line unparseable (hiding its record).
    return io.TextIOWrapper(
        io.BufferedReader(_BoundedReader(raw, limit)), encoding="utf-8-sig"
    )


@contextmanager
def _zip_member_errors(zf: zipfile.ZipFile) -> Iterator[None]:
    """Report a zip member that cannot be decoded (unsupported compression,
    encryption) as a ValueError naming the bundle. Wrap only zipfile's open
    and extract calls: a RuntimeError from anywhere else is a real bug."""
    try:
        yield
    except _ZIP_UNREADABLE_ERRORS as e:
        name = Path(zf.filename).name if zf.filename else "bundle"
        raise ValueError(f"cannot read {name}: {e}") from e


# tarfile reads each GNU long-name or pax extended header into memory whole,
# and chains them recursively (every level keeping its buffer) until it
# reaches the member they describe, so a few KB of gzip can expand into
# hundreds of MiB of headers. One member's chain gets a byte budget and a
# depth limit. Global pax headers persist for the rest of the archive (git
# archive writes one), so they get an archive-wide budget of their own.
_MAX_TAR_HEADER_BYTES = 1024 * 1024
_MAX_TAR_HEADER_CHAIN = 8
_XGLTYPE = tarfile.XGLTYPE


class _HeaderBudget:
    """Extended-header accounting for one TarFile being read."""

    __slots__ = ("depth", "member_bytes", "global_bytes")

    def __init__(self) -> None:
        self.depth = 0
        self.member_bytes = 0
        self.global_bytes = 0

    @classmethod
    def of(cls, tf: tarfile.TarFile) -> "_HeaderBudget":
        budget = getattr(tf, "_arkiv_header_budget", None)
        if budget is None:
            budget = cls()
            setattr(tf, "_arkiv_header_budget", budget)
        return budget

    @contextmanager
    def charge(self, size: int, is_global: bool) -> Iterator[None]:
        """Charge one extended header of *size* bytes before tarfile reads
        it; the member budget resets once its whole chain has been read."""
        if self.depth >= _MAX_TAR_HEADER_CHAIN:
            raise ValueError("tar header chain is too long; possible tar bomb")
        spent = (self.global_bytes if is_global else self.member_bytes) + size
        if spent > _MAX_TAR_HEADER_BYTES:
            raise ValueError("tar header exceeds the size limit; possible tar bomb")
        if is_global:
            self.global_bytes = spent
        else:
            self.member_bytes = spent
        self.depth += 1
        try:
            yield
        finally:
            self.depth -= 1
            if self.depth == 0:
                self.member_bytes = 0


class _CappedTarInfo(tarfile.TarInfo):
    """A TarInfo that bounds extended headers (see :class:`_HeaderBudget`)
    and refuses sparse members, all before tarfile reads the bytes involved.

    Overrides tarfile's private header hooks, present from Python 3.8
    through 3.13 (a test asserts they still exist). The chain is tracked in
    the ``_proc_*`` hooks rather than ``fromtarfile`` because 3.12+ recurses
    through ``_fromtarfile``, which an override of ``fromtarfile`` misses.
    """

    def _proc_gnulong(self, tarfile):
        with _HeaderBudget.of(tarfile).charge(self.size, is_global=False):
            return super()._proc_gnulong(tarfile)

    def _proc_pax(self, tarfile):
        is_global = self.type == _XGLTYPE
        with _HeaderBudget.of(tarfile).charge(self.size, is_global=is_global):
            return super()._proc_pax(tarfile)

    # arkiv never writes sparse members, and every sparse variant reads a map
    # of attacker-chosen length (old GNU: chained extension blocks; pax 1.0:
    # the data area), so all of them are refused outright.
    def _refuse_sparse(self, *args, **kwargs):
        raise ValueError("tar sparse members are not supported")

    _proc_sparse = _refuse_sparse
    _proc_gnusparse_00 = _refuse_sparse
    _proc_gnusparse_01 = _refuse_sparse
    _proc_gnusparse_10 = _refuse_sparse


def _member_key(name: str) -> str:
    """The normalized form of a bundle member name (``./a//b`` is ``a/b``),
    as the extractors and :func:`open_member` both see it."""
    return PurePosixPath(name).as_posix()


def _collision_key(key: str) -> str:
    """The key two member names must not share. Case-insensitive (APFS,
    NTFS) and normalization-insensitive (APFS) filesystems store
    ``records.jsonl`` and ``Records.jsonl``, or composed and decomposed
    ``é``, as one file, so extracting both would let the second overwrite
    the first. Only uniqueness folds; names are written as given."""
    return unicodedata.normalize("NFC", key).casefold()


def safe_relpath(raw: object) -> PurePosixPath:
    """The one validator for a relative archive path.

    Refuses a non-string, an empty or absolute value, a backslash or NUL, and
    any empty, ``.`` or ``..`` component (``a//b``, ``./a``, ``a/..``,
    ``a/``). The raw string's ``/``-split components are checked, since a
    :class:`PurePosixPath` would silently collapse ``a//b`` and ``./a``.
    Messages are the caller's: callers catch the :class:`ValueError` and
    re-raise with their own text.
    """
    if not isinstance(raw, str) or not raw or "\\" in raw or "\0" in raw:
        raise ValueError(f"invalid relative path: {raw!r}")
    if raw.startswith("/") or any(c in ("", ".", "..") for c in raw.split("/")):
        raise ValueError(f"invalid relative path: {raw!r}")
    return PurePosixPath(raw)


def bundle_format(path: PathLike) -> str:
    """Classify *path* as an arkiv container: ``"zip"``, ``"tar.gz"``,
    ``"jsonl.gz"``, ``"jsonl"``, or ``"dir"``.

    Decided by extension, except that an existing directory is always
    ``"dir"``. Any other path is ``"dir"`` too: the canonical, unpacked
    form, and the one a writer creates for an extension-less output path.
    ``"jsonl"``/``"jsonl.gz"`` are a bare record stream (one collection,
    no README or schema), readable but not a :func:`write_bundle` target.
    """
    if Path(path).is_dir():
        return "dir"
    fmt = _format_of(path)
    if fmt is not None:
        return fmt
    s = str(path).lower()
    if s.endswith(".jsonl.gz"):
        return "jsonl.gz"
    if s.endswith(".jsonl"):
        return "jsonl"
    return "dir"


def is_bundle(path: PathLike) -> bool:
    """True when *path* looks like a packed arkiv bundle by extension."""
    return _format_of(path) is not None


# The derived database form (arkiv.db, or any .db/.sqlite beside README.md)
# is regenerable from the directory and is not part of it: a bundle
# serializes the directory form, not its cache. Only the archive *root* holds
# that cache; a database file deeper down (media/viewer.db from an EHR
# export) is content and must be kept. Dot-prefixed entries (.git,
# .DS_Store, ...) are noise.
_DERIVED_SUFFIXES = {".db", ".sqlite", ".sqlite3"}


def is_source_path(rel: PurePosixPath) -> bool:
    """Whether an archive-relative path is part of the canonical directory
    form (and so belongs in a bundle and in the source fingerprint)."""
    if any(part.startswith(".") for part in rel.parts):
        return False
    return not (len(rel.parts) == 1 and rel.suffix.lower() in _DERIVED_SUFFIXES)


# Files longecho writes inside an archive: ``SHA256SUMS`` from ``seal`` and
# ``site/`` from ``build``. They ship in a bundle (they are part of the
# directory being transported) but are not data, so they must not make
# ``status`` report drift or force a rebuild.
_SUMS_NAME = "SHA256SUMS"
_SITE_DIRNAME = "site"
_MEDIA_TOP = "media"


def is_fingerprinted(rel: PurePosixPath) -> bool:
    """Whether a source path counts toward the content fingerprint and the
    stat signature (the freshness checks), a narrower set than
    :func:`is_source_path`, which decides bundle membership.

    ``SHA256SUMS`` and a ``site/`` subtree are excluded where longecho
    writes them: at the archive root and at the root of every container
    directory (one level down, so ``coll/site/``). Under ``media/`` they are
    ordinary files and count.
    """
    if not is_source_path(rel):
        return False
    parts = rel.parts
    if parts[0] == _MEDIA_TOP and len(parts) > 1:
        return True
    # The directory a generated file would sit in: the root, or a container.
    for depth in (0, 1):
        if len(parts) <= depth:
            break
        name = parts[depth]
        generated_file = len(parts) == depth + 1 and name == _SUMS_NAME
        generated_site = len(parts) > depth + 1 and name == _SITE_DIRNAME
        if generated_file or generated_site:
            return False
    return True


def _within(child: Path, root: Path) -> bool:
    """True if ``child`` resolves to a location inside ``root``.

    Fails closed: a path that cannot be resolved (symlink loop, over-long name,
    embedded NUL) is not within ``root``.
    """
    try:
        child.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def iter_source_files(source_dir: PathLike) -> Iterator[Tuple[str, Path]]:
    """Yield ``(relposix, path)`` for each canonical source file.

    Walks *source_dir* recursively in sorted order, skipping the derived
    database at the root and dot-prefixed entries (:func:`is_source_path`).
    This is the set of files that constitute the authoritative directory
    form: README, schema.yaml, the JSONL collections, and the media/ subtree.
    It is the single walk shared by the source fingerprint, asset import, and
    :func:`pack_bundle`.

    Symlinks are never followed or yielded: an archive from an untrusted
    source could point a link at /dev/zero (DoS) or at a file outside the
    archive (information leak into the database and back out on export). A
    symlink is not part of the canonical directory form, so even a link that
    stays inside the archive is skipped (its real target is yielded in its
    own right). Each path is also resolved and contained, so the guarantee
    never depends on how ``rglob`` treats symlinked directories.
    """
    source_dir = Path(source_dir)
    for p in sorted(source_dir.rglob("*")):
        if p.is_symlink() or not _within(p, source_dir):
            continue
        if not p.is_file():
            continue
        rel = PurePosixPath(p.relative_to(source_dir).as_posix())
        if is_source_path(rel):
            yield rel.as_posix(), p


def iter_media_files(archive_root: PathLike) -> Iterator[Tuple[str, Path]]:
    """Yield ``(relposix, path)`` for each file of the archive's ``media/``
    subtree, as :func:`iter_source_files` walks the archive root: the one
    media walk, shared by asset import and re-export pruning. Walking from
    the root matters: ``media/viewer.db`` is content, while the same file
    walked from ``media/`` itself would look like the root's derived
    database and be skipped."""
    prefix = _MEDIA_TOP + "/"
    for rel, path in iter_source_files(archive_root):
        if rel.startswith(prefix):
            yield rel, path


# Fixed member metadata, so packing identical content yields identical
# bytes: zip's earliest representable date (it cannot store 1970), tar's
# epoch, and no owner identity (which would also leak the packer's uid).
_ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
_FILE_MODE = 0o644


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=_ZIP_DATE_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = _FILE_MODE << 16
    return info


def _tar_info(name: str, size: int) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.size = size
    info.mtime = 0
    info.mode = _FILE_MODE
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


@contextmanager
def _open_tar_gz_for_write(output: Path) -> Iterator[tarfile.TarFile]:
    """A tar.gz writer whose gzip header is fixed too: ``tarfile.open(
    "w:gz")`` would stamp the wall-clock time and the output file name
    into it."""
    with open(output, "wb") as raw:
        with gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w", tarinfo=_CappedTarInfo) as tf:
                yield tf


def _new_file_mode(directory: Path) -> int:
    """The permission bits a new file created in *directory* gets: 0o666
    less the umask (and as a default ACL there shapes it), which is what
    open() or sqlite would give the output.

    Measured with an empty probe file instead of read with os.umask(),
    which can only read the umask by setting it: a process-wide change that
    races with files other threads create meanwhile. Python 3.8 has no
    os.getumask, and /proc/self/status is Linux-only; the probe works on
    Linux, macOS, and Windows alike.
    """
    while True:
        probe = directory / f".arkiv-{secrets.token_hex(4)}.mode"
        try:
            fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        except FileExistsError:
            continue
        try:
            return stat.S_IMODE(os.fstat(fd).st_mode)
        finally:
            os.close(fd)
            os.unlink(probe)


@contextmanager
def _atomic_replace(output: Path, suffix: str = "") -> Iterator[Path]:
    """Yield a temporary file to write in place of *output*. On success it
    replaces *output* in one step; on any exception it is removed, so a
    failed write never leaves a partial file nor damages an existing one.

    The one replace policy for every arkiv output (databases and bundles):

    - a symlinked *output* has its target replaced and the link kept;
    - the target's directory must exist (``FileNotFoundError``);
    - the temp is ``.arkiv-<random><suffix>`` beside the target: short, so
      it fits NAME_MAX whatever the output is called, and dot-prefixed, so
      no source walk or fingerprint sees it. Its name never reaches the
      bytes written;
    - the temp is private (0o600) while it is written, and the result
      keeps the mode of the file it replaces, or, for a new file, gets the
      mode a new file in that directory gets (:func:`_new_file_mode`).
    """
    target = output.resolve() if output.is_symlink() else output
    if not target.parent.is_dir():
        raise FileNotFoundError(f"Output directory does not exist: {target.parent}")
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".arkiv-", suffix=suffix)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        yield tmp
        if target.exists():
            shutil.copymode(target, tmp)
        else:
            os.chmod(tmp, _new_file_mode(target.parent))
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _check_member_name(name: str) -> str:
    """Reject member names that are absolute, climb out of the archive, or
    hold a backslash or NUL (zipfile truncates a name at NUL)."""
    if not name:
        raise ValueError(f"invalid bundle member name: {name!r}")
    key = _member_key(name)
    # A tar ``./`` directory entry normalizes to the bare archive root.
    if key != ".":
        try:
            safe_relpath(key)
        except ValueError:
            raise ValueError(f"invalid bundle member name: {name!r}") from None
    return key


# A member's content: bytes held in memory, or a file streamed from disk (so
# large media is never read whole).
Member = Union[bytes, Path]


@contextmanager
def _member_source(data: Member) -> Iterator[Tuple[IO[bytes], int]]:
    """Open a member's content for reading: ``(stream, size in bytes)``."""
    if isinstance(data, Path):
        with open(data, "rb") as src:
            yield src, os.fstat(src.fileno()).st_size
    else:
        yield io.BytesIO(data), len(data)


def _normalized_members(members: Mapping[str, Member]) -> Dict[str, Member]:
    """*members* keyed by normalized name, after the checks every writer
    applies: names unpack would refuse, names that collide after
    normalization (:func:`_collision_key`), a name that is also another
    member's directory (``a`` beside ``a/b``: no directory form holds both,
    and a bundle that did would not unpack), and content that is neither
    bytes nor a :class:`~pathlib.Path`."""
    unique: Dict[str, Member] = {}
    seen: Set[str] = set()
    for n, data in members.items():
        key = _check_member_name(n)
        if _collision_key(key) in seen:
            raise ValueError(f"duplicate bundle member name after normalization: {n!r}")
        if not isinstance(data, (bytes, Path)):
            raise TypeError(
                f"bundle member {n!r} must be bytes or a Path, not {type(data).__name__}"
            )
        seen.add(_collision_key(key))
        unique[key] = data
    dirs: Dict[str, str] = {}
    for key in unique:
        parts = PurePosixPath(key).parts
        for i in range(1, len(parts)):
            dirs.setdefault(_collision_key("/".join(parts[:i])), key)
    for key in unique:
        holder = dirs.get(_collision_key(key))
        if holder is not None:
            raise ValueError(
                f"cannot write {key!r} and {holder!r}: the first would have to "
                "be a directory holding the second"
            )
    return unique


def _write_packed(tmp: Path, fmt: str, named: Iterable[Tuple[str, Member]]) -> None:
    """Write *named* members, in the order given, as a ``zip`` or ``tar.gz``
    file at *tmp*, streaming each one. Member metadata is fixed, so the
    bytes depend only on the names and contents."""
    if fmt == "zip":
        with zipfile.ZipFile(tmp, "w") as zf:
            for name, data in named:
                with _member_source(data) as (src, size):
                    info = _zip_info(name)
                    # zipfile streams a member of unknown size as non-zip64;
                    # declaring it up front lets it switch to zip64 over 2 GiB.
                    info.file_size = size
                    with zf.open(info, "w") as dst:
                        shutil.copyfileobj(src, dst)
    else:
        with _open_tar_gz_for_write(tmp) as tf:
            for name, data in named:
                with _member_source(data) as (src, size):
                    tf.addfile(_tar_info(name, size), src)


def write_bundle(path: PathLike, members: Mapping[str, Member]) -> None:
    """Write *members* (archive-relative POSIX name -> content) as an arkiv
    archive at *path*: a directory, or a ``.zip`` / ``.tar.gz`` / ``.tgz``
    bundle chosen by extension (see :func:`bundle_format`).

    A member's content is ``bytes``, or a :class:`~pathlib.Path` whose file
    is streamed in, never read whole. Bundles are byte-reproducible: members
    are written in sorted order with fixed timestamps, modes, and ownership,
    so exporting identical records twice yields identical files, whichever
    form each member's content took. A bundle is written atomically; in the
    directory form each file is replaced atomically (:func:`_atomic_replace`),
    so a failure leaves every file either old or new, never partial. Parent
    directories of *path* are created.
    """
    path = Path(path)
    fmt = bundle_format(path)
    if fmt not in ("dir", "zip", "tar.gz"):
        raise ValueError(f"write_bundle: cannot write a bundle as {fmt!r}: {path!s}")
    named = sorted(_normalized_members(members).items())
    if fmt == "dir":
        for name, _ in named:
            dest = path / name
            # Never write through a symlink: an existing link at the member
            # path, or a linked parent directory, could point outside *path*.
            if dest.is_symlink() or not _within(dest, path):
                raise ValueError(
                    f"write_bundle: {name!r} would be written outside {path!s}"
                )
        for name, data in named:
            dest = path / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with _member_source(data) as (src, _), _atomic_replace(dest) as tmp:
                with open(tmp, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with _atomic_replace(path, "." + fmt) as tmp:
        _write_packed(tmp, fmt, named)


def records_to_jsonl(records: Iterable[Mapping[str, Any]]) -> bytes:
    """Serialize records as UTF-8 JSONL, one object per line.

    Non-ASCII text is kept as is, and values JSON cannot represent
    (datetimes, Decimals, ...) are written via ``str``, as are NaN and
    infinite floats, so the output is always strict JSON.
    """
    return "".join(
        json.dumps(_json_safe(rec), ensure_ascii=False, default=str, allow_nan=False)
        + "\n"
        for rec in records
    ).encode("utf-8")


@contextmanager
def open_member(
    path: PathLike, member: str, *, max_bytes: int = _MAX_MEMBER_BYTES
) -> Iterator[IO[str]]:
    """Open one member of the arkiv archive at *path* for reading as text.

    Works on every :func:`bundle_format`: a directory, a zip, or a tar.gz
    is read in place (streamed, never extracted). A bare ``.jsonl`` or
    ``.jsonl.gz`` *is* its one member, so *member* is ignored for it.

    Raises :class:`FileNotFoundError` when the member is absent or is not a
    regular file inside the archive (a tar link, or a directory-bundle
    symlink, which could point anywhere), and :class:`ValueError` once more
    than *max_bytes* decompressed bytes are read (bomb protection; zip and
    tar members whose declared size is over the limit are refused upfront).
    """
    fmt = bundle_format(path)
    if fmt == "jsonl.gz":
        with open(path, "rb") as raw, gzip.GzipFile(fileobj=raw) as gz:
            with _text(gz, max_bytes) as f:
                yield f
        return
    if fmt in ("jsonl", "dir"):
        target = Path(path)
        if fmt == "dir":
            target = target / _check_member_name(member)
            if target.is_symlink() or not _within(target, Path(path)):
                raise FileNotFoundError(f"{member!r} is not a regular file in {path!s}")
        with open(target, "rb") as raw, _text(raw, max_bytes) as f:
            yield f
        return
    # Opening the archive and finding the member are wrapped so a file that
    # is not the archive it claims to be (or is cut short) is a ValueError.
    # The yield is not: errors raised by the caller's own code pass through.
    bundle = Path(path)
    if fmt == "zip":
        with _extract_errors(bundle, "read"):
            zf = zipfile.ZipFile(path)
        with zf:
            with _extract_errors(bundle, "read"):
                try:
                    info = zf.getinfo(_check_member_name(member))
                except KeyError:
                    raise FileNotFoundError(f"{member!r} not in {path!s}") from None
                if info.file_size > max_bytes:
                    raise ValueError(f"{member!r} in {path!s} exceeds the size limit")
                with _zip_member_errors(zf):
                    raw = zf.open(info)
            with raw, _text(raw, max_bytes) as f:
                yield f
        return
    wanted = _check_member_name(member)
    with open(path, "rb") as raw, gzip.GzipFile(fileobj=raw) as gz:
        bounded = io.BufferedReader(_BoundedReader(gz, max_bytes))
        with _extract_errors(bundle, "read"):
            tf = tarfile.open(fileobj=bounded, mode="r|", tarinfo=_CappedTarInfo)
        with tf:
            with _extract_errors(bundle, "read"):
                raw_tar = _find_tar_member(tf, wanted, member, path, max_bytes)
            with raw_tar, _text(raw_tar, max_bytes) as f:
                yield f


def _find_tar_member(
    tf: tarfile.TarFile, wanted: str, member: str, path: PathLike, max_bytes: int
) -> IO[bytes]:
    """The data of the first tar member named *wanted*, from a streaming
    TarFile.

    Streams the tar instead of tf.getmember(), which parses every header in
    the archive before returning (unbounded for a crafted tar of millions of
    tiny entries). The scan stops at the first match, counts entries, and
    reads through a bounded stream, so headers and skipped members alike are
    charged against max_bytes.
    """
    for count, tinfo in enumerate(tf, 1):
        if count > _MAX_BUNDLE_ENTRIES:
            raise ValueError(f"{path!s} has too many entries; possible tar bomb")
        if _member_key(tinfo.name) != wanted:
            continue
        raw_tar = tf.extractfile(tinfo) if tinfo.isfile() else None
        if raw_tar is None:
            raise FileNotFoundError(f"{member!r} in {path!s} is not a regular file")
        if tinfo.size > max_bytes:
            raise ValueError(f"{member!r} in {path!s} exceeds the size limit")
        return raw_tar
    raise FileNotFoundError(f"{member!r} not in {path!s}")


def iter_jsonl(
    path: PathLike,
    member: str = "records.jsonl",
    *,
    max_bytes: int = _MAX_MEMBER_BYTES,
    max_line_chars: int = _MAX_LINE_CHARS,
) -> Iterator[Dict[str, Any]]:
    """Yield the JSON objects in one JSONL member of an arkiv archive.

    Blank lines, lines that are not valid JSON, and JSON values that are
    not objects are skipped: a record is an object. Missing members raise
    :class:`FileNotFoundError`, and oversized input (more than *max_bytes*
    in all, or one line longer than *max_line_chars*) raises
    :class:`ValueError` rather than being read into memory (see
    :func:`open_member`).
    """
    with open_member(path, member, max_bytes=max_bytes) as f:
        while True:
            line = f.readline(max_line_chars + 1)
            if not line:
                return
            if len(line) > max_line_chars:
                raise ValueError(f"a line in {member!r} exceeds {max_line_chars} characters")
            line = line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                yield value


# Detection reads one record, so it gets a far smaller budget.
_PEEK_MAX_BYTES = 64 * 1024**2


def peek_jsonl(path: PathLike, member: str = "records.jsonl") -> Optional[Dict[str, Any]]:
    """The first record of a JSONL member, or None if there is none or the
    archive cannot be read at all (missing, corrupt or truncated, encrypted
    or compressed by an unsupported method, not UTF-8, or the first record
    lies beyond a small read budget). Meant for format detection,
    where unreadable input is simply "not ours"."""
    try:
        records = iter_jsonl(
            path, member, max_bytes=_PEEK_MAX_BYTES, max_line_chars=_PEEK_MAX_BYTES
        )
        return next(records, None)
    except (ValueError,) + _ARCHIVE_ERRORS:
        return None


def pack_bundle(directory: PathLike, output: PathLike) -> None:
    """Pack an arkiv directory into a compressed bundle.

    The bundle format is chosen by the output extension:
    ``.zip``/``.tar.gz``/``.tgz``. Files in *directory* (recursively) are
    added with paths relative to the directory as archive names, EXCEPT
    derived database files (``.db``/``.sqlite``/``.sqlite3``) and
    dot-prefixed entries, which are regenerable or noise and do not belong
    in a transport container.

    Like :func:`write_bundle`, the result is byte-reproducible: members go
    in sorted order with fixed timestamps, modes, and ownership.
    """
    directory = Path(directory)
    output = Path(output)
    fmt = _format_of(output)
    if fmt is None:
        raise ValueError(
            f"pack_bundle: {output!s} has no recognized bundle extension "
            f"(want .zip, .tar.gz, or .tgz)"
        )
    if not directory.is_dir():
        raise NotADirectoryError(str(directory))

    with _atomic_replace(output, "." + fmt) as tmp:
        _write_packed(tmp, fmt, iter_source_files(directory))


# Bundles may come from untrusted sources, so extraction is bounded to
# resist zip/tar bombs: a cap on the number of entries and on the total
# uncompressed size (both read from archive metadata before extracting).
_MAX_BUNDLE_ENTRIES = 200_000
_MAX_BUNDLE_BYTES = 8 * 1024**3  # 8 GiB uncompressed


def unpack_bundle(
    bundle: PathLike,
    target_dir: PathLike,
    *,
    max_entries: int = _MAX_BUNDLE_ENTRIES,
    max_total_bytes: int = _MAX_BUNDLE_BYTES,
) -> None:
    """Extract a bundle (zip or tar.gz) into *target_dir*.

    Rejects entries that would escape *target_dir*, and refuses archives
    whose entry count or total uncompressed size exceed the given limits
    (bomb protection).
    """
    bundle = Path(bundle)
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    fmt = _format_of(bundle)
    if fmt is None:
        raise ValueError(
            f"unpack_bundle: {bundle!s} has no recognized bundle extension"
        )
    with _extract_errors(bundle):
        if fmt == "zip":
            with zipfile.ZipFile(bundle) as zf:
                _safe_extract_zip(zf, target_dir, max_entries, max_total_bytes)
        else:
            with tarfile.open(bundle, "r:gz", tarinfo=_CappedTarInfo) as tf:
                _safe_extract_tar(tf, target_dir, max_entries, max_total_bytes)


@contextmanager
def _extract_errors(bundle: Path, action: str = "extract") -> Iterator[None]:
    """Report a failure to open, read, or extract *bundle* (corrupt or
    truncated data, not an archive at all, a name too long for the
    filesystem, a full disk) as a ValueError, which the CLI prints as an
    error rather than a traceback. A missing bundle or member stays a
    FileNotFoundError."""
    try:
        yield
    except FileNotFoundError:
        raise
    except _ARCHIVE_ERRORS as e:
        raise ValueError(f"cannot {action} {bundle.name}: {e}") from e


def _check_unique(key: str, seen: Set[str]) -> None:
    """Refuse a second member with the same normalized name, compared as a
    case- and normalization-insensitive filesystem would (see
    :func:`_collision_key`): extraction would keep the last copy while
    :func:`open_member` streams the first, so the two would disagree about
    the archive's content."""
    folded = _collision_key(key)
    if folded in seen:
        raise ValueError(f"bundle has duplicate member {key!r}")
    seen.add(folded)


def _safe_extract_zip(
    zf: zipfile.ZipFile,
    target_dir: Path,
    max_entries: int,
    max_total_bytes: int,
) -> None:
    """Extract a zip, rejecting path-escape entries, invalid or duplicate
    names (as :func:`_check_member_name` normalizes them), and bombs."""
    infos = zf.infolist()
    if len(infos) > max_entries:
        raise ValueError(
            f"bundle has too many entries ({len(infos)} > {max_entries}); "
            f"possible zip bomb"
        )
    total = 0
    seen: Set[str] = set()
    for info in infos:
        dest = target_dir / info.filename
        if not _within(dest, target_dir):
            raise ValueError(
                f"unsafe zip entry (path escape): {info.filename!r}"
            )
        _check_unique(_check_member_name(info.filename), seen)
        total += info.file_size
        if total > max_total_bytes:
            raise ValueError(
                f"bundle uncompressed size exceeds limit "
                f"({max_total_bytes} bytes); possible zip bomb"
            )
    with _zip_member_errors(zf):
        zf.extractall(target_dir)


def _safe_extract_tar(
    tf: tarfile.TarFile,
    target_dir: Path,
    max_entries: int,
    max_total_bytes: int,
) -> None:
    """Extract a tar, rejecting path-escape entries, invalid or duplicate
    names, links and other non-file members, and bombs.

    Members are checked as they stream in, so a crafted tar of millions of
    entries is refused after *max_entries*, not after parsing them all.
    """
    checked = []
    total = 0
    seen: Set[str] = set()
    for i, member in enumerate(tf, 1):
        if i > max_entries:
            raise ValueError(
                f"bundle has too many entries (more than {max_entries}); "
                f"possible tar bomb"
            )
        dest = target_dir / member.name
        if not _within(dest, target_dir):
            raise ValueError(
                f"unsafe tar entry (path escape): {member.name!r}"
            )
        key = _check_member_name(member.name)
        # Only regular files and directories belong to the directory form.
        # Links are refused even when they stay inside the archive (and
        # open_member refuses them too); FIFOs and devices always are.
        if member.issym() or member.islnk():
            raise ValueError(f"bundle has a link member: {member.name!r}")
        if not (member.isfile() or member.isdir()):
            raise ValueError(
                f"bundle has a special member (not a file or directory): "
                f"{member.name!r}"
            )
        _check_unique(key, seen)
        total += member.size
        if total > max_total_bytes:
            raise ValueError(
                f"bundle uncompressed size exceeds limit "
                f"({max_total_bytes} bytes); possible tar bomb"
            )
        checked.append(member)
    # Where tarfile has extraction filters (3.12+, and late 3.8-3.11 security
    # releases), filter="data" adds native protection and silences the 3.14
    # deprecation warning. The checks above run first on every version.
    if hasattr(tarfile, "data_filter"):
        tf.extractall(target_dir, members=checked, filter="data")
    else:
        tf.extractall(target_dir, members=checked)
