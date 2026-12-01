"""Fail-closed SQLite and output-file entry points for private copies only.

Every entry point that can create or modify a file, directory or database calls
:func:`preflight_write_environment` *before its first side effect*.  That single
check:

1. collects the protected inode set, refusing when the protected root is
   missing, cannot be stat'ed or cannot be scanned, or contains a symlinked
   directory (fail closed: no escape and no walk cycle);
2. proves ``/proc/self/fd`` can be listed and read (needed for the post-connect
   identity check), refusing otherwise;
3. verifies the trusted direct parent directory of every target.

A ``WriteEnvironment`` is a snapshot, never a capability: every public write
entry re-runs the check at its own boundary through
:func:`refresh_write_environment`, so a cached environment cannot be trusted
after the protected root or its inode set changed.

The SQLite post-connect identity check (addendum §2.2) is kept as a second line
of defence.  Failures that appear only after ``connect()`` (which already
creates the database file) are refused before the first SQL statement; every
file this call created is removed and a failed removal is reported as
``CLEANUP_FAILED``.  That is best-effort cleanup, not zero side effects: a
process killed before cleanup can leave the empty file behind.  This guard
prevents accidental production writes, not concurrent path replacement by the
same UID or privileged processes; see docs/MIGRATION.md.
"""
from __future__ import annotations

import os
import secrets
import sqlite3
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

PRODUCTION_DIR = Path('/home/ubuntu/data/finance')
PRODUCTION_DB_PATH = PRODUCTION_DIR / 'finance.db'
PRODUCTION_BACKUP_DIR = PRODUCTION_DIR / 'backups'
ERROR_PRODUCTION_PATH_REFUSED = 'PRODUCTION_PATH_REFUSED'
ERROR_CLEANUP_FAILED = 'CLEANUP_FAILED'
ERROR_TARGET_SIDECAR_PRESENT = 'TARGET_SIDECAR_PRESENT'
ERROR_WRITE_PATH_NOT_ALLOWED = 'WRITE_PATH_NOT_ALLOWED'
PROC_FD_DIR = '/proc/self/fd'
_SQLITE_SIDECARS = ('-journal', '-wal', '-shm')


class ProductionPathRefused(RuntimeError):
    code = ERROR_PRODUCTION_PATH_REFUSED


class DatabaseOpenError(RuntimeError):
    code = 'DB_OPEN_ERROR'


class WritePathNotAllowed(DatabaseOpenError):
    """A write target falls outside every configured allow-list root.

    Addendum C §4.3.1: ``open_rw(..., allow_roots=...)`` narrows the write
    surface to an explicit set of absolute directories.  This is a
    *program-level* boundary, because the host's systemd filesystem hardening
    was measured to be ineffective (addendum C §4.0), so it fails closed: a
    relative, missing, unreadable or non-directory root refuses the call
    instead of silently authorizing a smaller set.  The production refusal is
    evaluated first, so a path inside the protected tree can never be
    re-enabled by spelling it as an allow root.
    """

    code = ERROR_WRITE_PATH_NOT_ALLOWED


class TargetSidecarPresent(DatabaseOpenError):
    """A ``-journal``/``-wal``/``-shm`` next to a database target blocks the call.

    R3 §1: any existing sidecar is refused *before the first side effect*; the
    tool never guesses ownership and never deletes a sidecar it did not create.
    """

    code = ERROR_TARGET_SIDECAR_PRESENT

    def __init__(self, message: str, *, code: str | None = None, sidecar: str | None = None):
        if code is not None:
            self.code = code
        self.sidecar = sidecar
        super().__init__(f'{self.code}: {message}')


class CleanupFailed(DatabaseOpenError):
    """A failure path could not remove an artefact this call created."""

    code = ERROR_CLEANUP_FAILED


@dataclass(frozen=True)
class CreatedDatabase:
    """The database artefacts one call is allowed to remove on a failure path.

    ``created_main`` is true only when the main file was created by this call
    (``O_EXCL`` or a pre-connect ``lstat`` proving it did not exist).
    ``owned`` lists the sidecar names that were confirmed *absent* by the
    preflight; only those names may be removed, and only after an ``lstat``
    proves a regular file owned by the current UID.
    """

    path: str | None
    created_main: bool = True
    owned: tuple[str, ...] = ()


class _SidecarOwnership:
    """Opaque evidence that *this* call proved a target's sidecars absent.

    R5 §2.2: ownership is never handed in from outside.  Only
    :func:`assert_target_sidecars_clean` creates instances, and internal
    entries accept this object instead of a caller-supplied tuple of names, so
    a tuple can no longer claim a ``-wal`` that already existed before the
    call as "created by this call".
    """

    __slots__ = ('names',)

    def __init__(self, names: tuple[str, ...]) -> None:
        self.names = tuple(names)

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f'_SidecarOwnership({self.names!r})'


@dataclass(frozen=True)
class PreparedReport:
    """A report written to a same-directory staging file, ready to be renamed."""

    staging: Path
    target: Path
    sha_offset: int | None = None



@dataclass(frozen=True)
class WriteEnvironment:
    """Snapshot returned by :func:`preflight_write_environment`.

    ``protected_inodes`` records the identity set at collection time.  It is
    intentionally *not* a reusable capability: public entries call
    :func:`refresh_write_environment` at their own boundary and never read this
    snapshot as proof that the environment is still valid.
    """

    protected_inodes: frozenset[tuple[int, int]]

    def require_fd_verification(self) -> None:
        """Re-prove ``/proc/self/fd`` is usable immediately before a mutation."""
        _probe_fd_verification()


def _strip_uri(value: str) -> str | None:
    if value[:5].lower() != 'file:':
        return value
    parts = urlsplit(value)
    if parts.scheme != 'file' or (parts.netloc and parts.netloc.lower() != 'localhost'):
        return None
    return unquote(parts.path) or None


def canonical_path(value: str | os.PathLike[str]) -> str | None:
    text = str(value)
    if not text or text == ':memory:':
        return None
    raw = _strip_uri(text)
    if raw is None or raw == ':memory:':
        return None
    return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))


def _filesystem_path(value: str | os.PathLike[str]) -> str | None:
    raw = _strip_uri(str(value))
    if raw is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: invalid path')
    if raw == ':memory:':
        return None
    return os.path.abspath(os.path.expanduser(raw))


def _is_uri(value: str | os.PathLike[str]) -> bool:
    return str(value)[:5].lower() == 'file:'


def _stat_optional(path: str):
    try:
        return os.stat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot stat {path}: {exc}') from exc


def _within(path: str, root: str) -> bool:
    if path == root:
        return True
    prefix = root if root.endswith(os.sep) else root + os.sep
    return path.startswith(prefix)


def _collect_protected_tree(
    root: Path,
    identities: set[tuple[int, int]],
    visited: set[tuple[int, int]],
) -> None:
    """Walk one protected root, following only directory links that stay inside.

    A symlinked directory that resolves outside the root is refused (fail
    closed: it would either hide files from the identity set or pull an
    arbitrary tree into the walk).  A link that stays inside is followed with a
    visited-inode set, so cycles terminate and shared subtrees are scanned
    once.  Root existence/stat/scandir failures are refusals as well.
    """
    root_real = os.path.realpath(str(root))
    stack = [str(root)]
    while stack:
        directory = stack.pop()
        try:
            info = os.stat(directory)
        except OSError as exc:
            raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot stat {directory}: {exc}') from exc
        if not stat.S_ISDIR(info.st_mode):
            raise DatabaseOpenError(f'DB_OPEN_ERROR: protected path is not a directory: {directory}')
        key = (info.st_dev, info.st_ino)
        if key in visited:
            continue  # cycle or a subtree already covered through another link
        visited.add(key)
        identities.add(key)
        try:
            with os.scandir(directory) as entries:
                children = list(entries)
        except OSError as exc:
            raise DatabaseOpenError(
                f'DB_OPEN_ERROR: cannot scan protected directory {directory}: {exc}'
            ) from exc
        for entry in children:
            try:
                if entry.is_symlink():
                    target = os.path.realpath(entry.path)
                    if not _within(target, root_real):
                        if os.path.isdir(target):
                            raise DatabaseOpenError(
                                'DB_OPEN_ERROR: symlinked directory escapes protected tree:'
                                f' {entry.path} -> {target}'
                            )
                        target_info = os.stat(entry.path)  # broken link raises: refuse
                        identities.add((target_info.st_dev, target_info.st_ino))
                    elif os.path.isdir(target):
                        stack.append(entry.path)
                    else:
                        target_info = os.stat(entry.path)
                        identities.add((target_info.st_dev, target_info.st_ino))
                elif entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                else:
                    child_info = entry.stat(follow_symlinks=False)
                    identities.add((child_info.st_dev, child_info.st_ino))
            except OSError as exc:
                raise DatabaseOpenError(
                    f'DB_OPEN_ERROR: cannot inspect protected entry {entry.path}: {exc}'
                ) from exc


def _protected_inodes() -> set[tuple[int, int]]:
    """Collect every protected file identity, including backup hardlinks.

    Any stat or scandir failure propagates as ``DatabaseOpenError`` so an
    unverifiable identity can never be treated as "not protected".  Symlinked
    directories inside a protected tree are followed only while they resolve
    inside that tree (visited-inode cycle protection); anything escaping it is
    refused.  The roots themselves must be real directories, not symlinks.  The
    backup directory may be absent (an absent backup directory has no
    identities).
    """
    identities: set[tuple[int, int]] = set()
    visited: set[tuple[int, int]] = set()
    for root in (PRODUCTION_DIR, PRODUCTION_BACKUP_DIR):
        try:
            info = os.lstat(str(root))
        except FileNotFoundError:
            if root == PRODUCTION_DIR:
                raise DatabaseOpenError('DB_OPEN_ERROR: protected directory unavailable')
            continue
        except OSError as exc:
            raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot stat {root}: {exc}') from exc
        if not stat.S_ISDIR(info.st_mode):
            raise DatabaseOpenError('DB_OPEN_ERROR: protected directory is not a directory')
        _collect_protected_tree(root, identities, visited)
    # Defence in depth (R3 §1): the protected database's own sidecars are
    # protected identities even if a future root layout hides them from the
    # tree walk.
    for candidate in _sidecar_paths(str(PRODUCTION_DB_PATH)):
        try:
            info = os.lstat(candidate)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot stat protected sidecar: {exc}') from exc
        identities.add((info.st_dev, info.st_ino))
    return identities


def _sidecar_paths(path: str) -> tuple[str, ...]:
    """The three SQLite sidecar names next to *path*."""
    return tuple(path + suffix for suffix in _SQLITE_SIDECARS)


def _sidecar_candidates(value: str | os.PathLike[str]) -> tuple[str, ...]:
    """Every sidecar name SQLite may use for *value*: lexical and canonical.

    R5 §2.1: the last component of a write target may not be a symlink, but a
    read-only target (or an intermediate path component) can still spell the
    same file two ways.  ``realpath`` follows symlinks exactly like SQLite
    does, so a ``-wal`` sitting next to the real file is found even when the
    caller spelled an alias.
    """
    path = _filesystem_path(value)
    if path is None:
        return ()
    spellings: list[str] = []
    for spelling in (path, os.path.realpath(path)):
        if spelling not in spellings:
            spellings.append(spelling)
    candidates: list[str] = []
    for spelling in spellings:
        for candidate in _sidecar_paths(spelling):
            if candidate not in candidates:
                candidates.append(candidate)
    return tuple(candidates)


def _refuse_symlinked_database(value: str | os.PathLike[str]) -> None:
    """R5 §2.1: refuse a database path whose *last* component is a symlink.

    SQLite silently opens the link target and uses the target's
    ``-journal``/``-wal``/``-shm``, which makes every check performed against
    the spelled name meaningless (the round-6 reproduction changed the real
    file and deleted the user's WAL/SHM during a dry run).  The refusal
    happens before the first side effect and is reported as ``DB_OPEN_ERROR``
    (CLI exit 3); docs/MIGRATION.md documents the code.
    """
    path = _filesystem_path(value)
    if path is None:
        return
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot inspect database path: {exc}') from exc
    if stat.S_ISLNK(info.st_mode):
        raise DatabaseOpenError(
            f'DB_OPEN_ERROR: database path is a symlink: {value};'
            ' SQLite would open the link target and use its sidecars,'
            ' so the target is refused before any side effect'
        )


def _lstat_sidecar(candidate: str):
    try:
        return os.lstat(candidate)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise TargetSidecarPresent(
            f'cannot inspect sidecar {candidate}: {exc}', sidecar=candidate
        ) from exc


def assert_target_sidecars_clean(
    value: str | os.PathLike[str],
    *,
    environment: WriteEnvironment,
    code: str | None = None,
) -> '_SidecarOwnership':
    """R3 §1 write precondition: no sidecar may exist next to the target.

    Runs before the first side effect.  Any ``-journal``/``-wal``/``-shm``
    (regular, empty, symlink, hardlink, directory ...) is refused; the target
    and the sidecar are left exactly as they were.  The last path component
    may not be a symlink either (R5 §2.1).  Returns the private ownership
    record for the names that were proven absent, which are therefore this
    call's to remove if they appear later.
    """
    path = _filesystem_path(value)
    if path is None:
        return _SidecarOwnership(())
    _refuse_symlinked_database(value)
    owned: list[str] = []
    for candidate in _sidecar_candidates(value):
        info = _lstat_sidecar(candidate)
        if info is None:
            owned.append(candidate)
            continue
        if (info.st_dev, info.st_ino) in environment.protected_inodes:
            raise TargetSidecarPresent(
                f'{candidate} is a protected inode; refusing to touch the target',
                code=code,
                sidecar=candidate,
            )
        if stat.S_ISLNK(info.st_mode):
            reason = 'is a symlink'
        elif not stat.S_ISREG(info.st_mode):
            reason = 'is not a regular file'
        else:
            reason = 'already exists'
        raise TargetSidecarPresent(
            f'target sidecar {candidate} {reason};'
            ' close the database cleanly or remove it yourself',
            code=code,
            sidecar=candidate,
        )
    return _SidecarOwnership(tuple(owned))


def _assert_owned_target_sidecars(
    path: str | os.PathLike[str],
    ownership: '_SidecarOwnership',
    *,
    environment: WriteEnvironment,
    code: str | None = None,
) -> None:
    """R4 §2C: sidecars this call created next to its own target are not blockers.

    The names were proven absent when the call started (one precondition per
    user-provided target), so a regular file at one of those names is this
    call's own artefact.  Anything else -- a path outside the owned set, a
    symlink, a non-regular file, a protected inode or a non-empty rollback
    journal -- is still refused.  ``ownership`` is the private record produced
    by :func:`assert_target_sidecars_clean`; a plain tuple is not accepted
    (R5 §2.2).
    """
    wanted = {os.path.abspath(os.path.expanduser(name)) for name in ownership.names}
    for candidate in _sidecar_candidates(path):
        info = _lstat_sidecar(candidate)
        if info is None:
            continue
        if os.path.abspath(candidate) not in wanted:
            raise TargetSidecarPresent(
                f'{candidate} was not created by this call; refusing the database',
                code=code,
                sidecar=candidate,
            )
        if (info.st_dev, info.st_ino) in environment.protected_inodes:
            raise TargetSidecarPresent(
                f'{candidate} is a protected inode; refusing to touch the target',
                code=code,
                sidecar=candidate,
            )
        if stat.S_ISLNK(info.st_mode):
            raise TargetSidecarPresent(
                f'{candidate} is a symlink; refusing the database', code=code, sidecar=candidate
            )
        if not stat.S_ISREG(info.st_mode):
            raise TargetSidecarPresent(
                f'{candidate} is not a regular file; refusing the database',
                code=code,
                sidecar=candidate,
            )
        if candidate.endswith('-journal') and info.st_size > 0:
            raise TargetSidecarPresent(
                f'{candidate} is a non-empty rollback journal;'
                ' recover it with a read-write open first',
                code=code,
                sidecar=candidate,
            )


def assert_readonly_target_sidecars(
    value: str | os.PathLike[str],
    *,
    environment: WriteEnvironment,
) -> None:
    """R3 §1 read-only rule: no non-regular/protected sidecar, no hot journal.

    A regular ``-wal``/``-shm`` of a live WAL database is normal for a
    read-only open; a hot rollback journal is not: SQLite would try to recover
    it (a write) and surface a misleading native error, so it is reported here
    as ``TARGET_SIDECAR_PRESENT`` instead.  The names checked are the lexical
    *and* canonical spellings (R5 §2.1), so an alias cannot hide a sidecar
    that sits next to the file SQLite really opens.
    """
    path = _filesystem_path(value)
    if path is None:
        return
    for candidate in _sidecar_candidates(value):
        info = _lstat_sidecar(candidate)
        if info is None:
            continue
        if (info.st_dev, info.st_ino) in environment.protected_inodes:
            raise TargetSidecarPresent(
                f'{candidate} is a protected inode; refusing the read-only open',
                sidecar=candidate,
            )
        if stat.S_ISLNK(info.st_mode):
            raise TargetSidecarPresent(
                f'{candidate} is a symlink; refusing the read-only open', sidecar=candidate
            )
        if not stat.S_ISREG(info.st_mode):
            raise TargetSidecarPresent(
                f'{candidate} is not a regular file; refusing the read-only open',
                sidecar=candidate,
            )
        if candidate.endswith('-journal') and info.st_size > 0:
            raise TargetSidecarPresent(
                f'{candidate} is a non-empty rollback journal;'
                ' recover it with a read-write open first',
                sidecar=candidate,
            )


def _probe_fd_verification() -> None:
    """Prove that ``/proc/self/fd`` can be listed and read; refuse otherwise."""
    try:
        names = os.listdir(PROC_FD_DIR)
    except OSError as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot inspect /proc/self/fd: {exc}') from exc
    if not names:
        raise DatabaseOpenError('DB_OPEN_ERROR: /proc/self/fd is empty')
    try:
        with os.scandir(PROC_FD_DIR) as entries:
            for entry in entries:
                try:
                    entry.stat()
                except FileNotFoundError:
                    continue  # the descriptor of the enumeration itself vanished
                return
    except OSError as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot read /proc/self/fd: {exc}') from exc
    raise DatabaseOpenError('DB_OPEN_ERROR: no readable /proc/self/fd entry')


def _fd_snapshot() -> dict[int, tuple[int, int]]:
    try:
        result: dict[int, tuple[int, int]] = {}
        for name in os.listdir(PROC_FD_DIR):
            try:
                info = os.fstat(int(name))
            except OSError as exc:
                if exc.errno != 9:
                    raise
                continue  # fd for the enumeration itself has closed
            result[int(name)] = (info.st_dev, info.st_ino)
        return result
    except (OSError, ValueError) as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot inspect /proc/self/fd: {exc}') from exc


def production_refusal_reason(
    value: str | os.PathLike[str],
    *,
    environment: WriteEnvironment | None = None,
) -> str | None:
    # Fail closed before anything else: the identity of every protected path
    # must be determinable even when *value* does not exist yet.
    protected_inodes = (
        environment.protected_inodes if environment is not None else _protected_inodes()
    )
    canon = canonical_path(value)
    if canon is None:
        return None
    for root in (PRODUCTION_DIR, PRODUCTION_BACKUP_DIR):
        protected = os.path.realpath(root).casefold()
        if canon.casefold() == protected or canon.casefold().startswith(protected + os.sep):
            return 'production directory'
    info = _stat_optional(canon)
    if info is not None and (info.st_dev, info.st_ino) in protected_inodes:
        return 'protected inode'
    return None


def assert_writable_target(
    value: str | os.PathLike[str],
    *,
    environment: WriteEnvironment | None = None,
) -> None:
    reason = production_refusal_reason(value, environment=environment)
    if reason:
        raise ProductionPathRefused(f'{ERROR_PRODUCTION_PATH_REFUSED}: {reason}: {value}')
    text = str(value)
    if _is_uri(text) or not os.path.isabs(text) or '..' in Path(text).parts:
        raise DatabaseOpenError('DB_OPEN_ERROR: write targets require absolute paths without URI or ..')
    if canonical_path(value) is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')


def _resolve_allow_roots(allow_roots: object) -> tuple[str, ...]:
    """Resolve the allow-list roots; refuse anything this call cannot prove.

    Addendum C §4.3.1: every entry must be an absolute path to an existing
    directory.  A root is never created here -- a missing root is a
    configuration error, not an invitation to widen the surface later, so the
    call is refused instead of authorizing the remaining roots.  A bare string
    is refused as well: iterating it character by character would authorize
    nonsense.  No filesystem state is modified.
    """
    if isinstance(allow_roots, (str, bytes, bytearray, os.PathLike)):
        raise WritePathNotAllowed(
            f'{ERROR_WRITE_PATH_NOT_ALLOWED}: allow_roots must be a tuple/list of'
            ' absolute directory paths, not a single path'
            ' (a bare string would be read one character at a time)'
        )
    if not isinstance(allow_roots, (tuple, list)):
        raise WritePathNotAllowed(
            f'{ERROR_WRITE_PATH_NOT_ALLOWED}: allow_roots must be a tuple/list of'
            f' absolute directory paths, not {type(allow_roots).__name__}'
        )
    if not allow_roots:
        raise WritePathNotAllowed(
            f'{ERROR_WRITE_PATH_NOT_ALLOWED}: allow_roots is empty;'
            ' no write target is permitted'
        )
    roots: list[str] = []
    for entry in allow_roots:
        if isinstance(entry, (bytes, bytearray)) or not isinstance(entry, (str, os.PathLike)):
            raise WritePathNotAllowed(
                f'{ERROR_WRITE_PATH_NOT_ALLOWED}: allow root is not a path: {entry!r}'
            )
        text = os.path.expanduser(str(entry))
        if not text or not os.path.isabs(text):
            raise WritePathNotAllowed(
                f'{ERROR_WRITE_PATH_NOT_ALLOWED}: allow root must be an absolute path:'
                f' {entry!r}'
            )
        root = os.path.realpath(os.path.abspath(text))
        try:
            info = os.stat(root)
        except OSError as exc:
            raise WritePathNotAllowed(
                f'{ERROR_WRITE_PATH_NOT_ALLOWED}: allow root cannot be used'
                f' (missing or unreadable): {text}: {exc}'
            ) from exc
        if not stat.S_ISDIR(info.st_mode):
            raise WritePathNotAllowed(
                f'{ERROR_WRITE_PATH_NOT_ALLOWED}: allow root is not a directory: {text}'
            )
        if root not in roots:
            roots.append(root)
    return tuple(roots)


def assert_write_path_allowed(
    value: str | os.PathLike[str],
    allow_roots: tuple[str | os.PathLike[str], ...] | list[str | os.PathLike[str]],
) -> None:
    """Addendum C §4.3.1: one definition of the program-level write allow-list.

    The target is resolved with ``realpath`` -- so ``..`` and every symlinked
    component are resolved before the comparison -- and must sit at or below
    one of the roots.  Roots are resolved, de-duplicated and validated once;
    nothing is created.  Other write entry points are expected to reuse this
    helper instead of re-deriving the rule, so the rule cannot drift between
    entry points.
    """
    roots = _resolve_allow_roots(allow_roots)
    canon = canonical_path(value)
    if canon is None:
        raise WritePathNotAllowed(
            f'{ERROR_WRITE_PATH_NOT_ALLOWED}: write target has no filesystem path: {value}'
        )
    if not any(_within(canon, root) for root in roots):
        raise WritePathNotAllowed(
            f'{ERROR_WRITE_PATH_NOT_ALLOWED}: write target is outside allow_roots:'
            f' {canon} is not below {roots}'
        )


def _assert_readable_target(
    value: str | os.PathLike[str],
    *,
    environment: WriteEnvironment,
) -> None:
    """Read-only targets may use a ``file:`` URI but must resolve to a real path."""
    reason = production_refusal_reason(value, environment=environment)
    if reason:
        raise ProductionPathRefused(f'{ERROR_PRODUCTION_PATH_REFUSED}: {reason}: {value}')
    if not _is_uri(value):
        text = str(value)
        if not os.path.isabs(text) or '..' in Path(text).parts:
            raise DatabaseOpenError('DB_OPEN_ERROR: read targets require absolute paths without ..')
    if canonical_path(value) is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')


def trusted_parent(value: str | os.PathLike[str]) -> int:
    """Return an open, verified direct parent directory fd; caller closes it."""
    path = _filesystem_path(value)
    if path is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')
    parent = os.path.dirname(path)
    try:
        info = os.lstat(parent)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise DatabaseOpenError(f'DB_OPEN_ERROR: untrusted parent: {parent}')
        fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        actual = os.fstat(fd)
        if (info.st_dev, info.st_ino) != (actual.st_dev, actual.st_ino):
            os.close(fd)
            raise DatabaseOpenError('DB_OPEN_ERROR: parent changed')
        return fd
    except OSError as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot verify parent: {parent}: {exc}') from exc


def preflight_write_environment(
    *targets: str | os.PathLike[str] | None,
    allow_uri: bool = False,
    allow_roots: tuple[str | os.PathLike[str], ...] | list[str | os.PathLike[str]] | None = None,
) -> WriteEnvironment:
    """The single pre-write check shared by every write entry point.

    Call this before the first side effect (``sqlite3.connect`` on a new path,
    ``os.open`` with ``O_CREAT``, ``mkdir``, ``mkdtemp``, ``rmtree`` ...).
    It raises ``ProductionPathRefused`` for protected targets and
    ``DatabaseOpenError`` when the environment cannot be verified.

    ``allow_roots`` (addendum C §4.3.1) adds the program-level write
    allow-list.  Per target the order is fixed: production refusal, then the
    lexical path rule, then the allow-list, then the parent-trust check -- so
    a target outside the allow-list is reported as
    ``WRITE_PATH_NOT_ALLOWED`` even when its parent directory would also be
    refused.  Read-only targets may not carry an allow-list; that combination
    is refused rather than silently ignored.
    """
    if allow_roots is not None and allow_uri:
        raise DatabaseOpenError(
            'DB_OPEN_ERROR: allow_roots applies to write targets only;'
            ' a read-only preflight cannot carry it'
        )
    protected = frozenset(_protected_inodes())
    _probe_fd_verification()
    environment = WriteEnvironment(protected_inodes=protected)
    for target in targets:
        if target is None:
            continue
        if allow_uri:
            _assert_readable_target(target, environment=environment)
        else:
            assert_writable_target(target, environment=environment)
            if allow_roots is not None:
                assert_write_path_allowed(target, allow_roots)
        parent_fd = trusted_parent(target)
        os.close(parent_fd)
    return environment


def refresh_write_environment(
    environment: WriteEnvironment | None,
    *targets: str | os.PathLike[str] | None,
    allow_uri: bool = False,
    allow_roots: tuple[str | os.PathLike[str], ...] | list[str | os.PathLike[str]] | None = None,
) -> WriteEnvironment:
    """Re-verify the environment at a *public write boundary*.

    ``environment`` is accepted for API compatibility and deliberately not
    trusted: the protected root, its inode set and ``/proc/self/fd`` are all
    re-collected here, immediately before this boundary's first side effect.
    This is what closes the round-3 "cached environment survives a vanished
    protected root" gap for every entry that accepts an environment.
    ``allow_roots`` is passed through to :func:`preflight_write_environment`
    and is likewise never read back from ``environment``.
    """
    del environment
    return preflight_write_environment(
        *targets, allow_uri=allow_uri, allow_roots=allow_roots
    )


def _refuse_protected_ancestor(value: str | os.PathLike[str]) -> None:
    """Refuse a directory that is a protected root or contains one.

    ``assert_writable_target`` only refuses targets *inside* the protected
    tree; deleting an ancestor would take the whole tree with it.
    """
    canonical = canonical_path(value)
    if canonical is None:
        return
    target = os.path.realpath(canonical)
    for root in (PRODUCTION_DIR, PRODUCTION_BACKUP_DIR):
        protected = os.path.realpath(root)
        if protected == target or protected.startswith(target + os.sep):
            raise ProductionPathRefused(
                f'{ERROR_PRODUCTION_PATH_REFUSED}: protected ancestor: {value}'
            )


def _write_all(fd: int, payload: bytes) -> None:
    view = memoryview(payload)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise DatabaseOpenError('DB_OPEN_ERROR: short write to private file')
        view = view[written:]


def _remove_created_file(path: str | os.PathLike[str] | None) -> None:
    """Unlink a file this call created; a failed removal is reported, not hidden."""
    if path is None:
        return
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise CleanupFailed(f'{ERROR_CLEANUP_FAILED}: cannot inspect {path}: {exc}') from exc
    if not stat.S_ISREG(info.st_mode):
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise CleanupFailed(f'{ERROR_CLEANUP_FAILED}: cannot remove {path}: {exc}') from exc


def _remove_created_sidecar(path: str) -> bool:
    """Remove one sidecar this call created; never unlink anything else.

    The name was proven absent by :func:`assert_target_sidecars_clean`, so a
    regular file owned by this UID at that name is ours.  Anything else (a
    symlink, a directory, another user's file) is refused and reported.
    Returns ``True`` when the path no longer exists afterwards.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise CleanupFailed(f'{ERROR_CLEANUP_FAILED}: cannot inspect {path}: {exc}') from exc
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise CleanupFailed(
            f'{ERROR_CLEANUP_FAILED}: refusing to remove a sidecar this call did not create: {path}'
        )
    try:
        os.unlink(path)
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise CleanupFailed(f'{ERROR_CLEANUP_FAILED}: cannot remove {path}: {exc}') from exc
    return True


def _remove_created_database(created: CreatedDatabase | None) -> None:
    """Remove only the database artefacts this call created and registered."""
    if created is None or created.path is None:
        return
    if created.created_main:
        _remove_created_file(created.path)
    for candidate in created.owned:
        _remove_created_sidecar(candidate)


def _remove_empty_created_directory(path: str | os.PathLike[str] | None) -> None:
    """rmdir a directory this call created; never recursive, never a symlink."""
    if path is None:
        return
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise CleanupFailed(f'{ERROR_CLEANUP_FAILED}: cannot inspect {path}: {exc}') from exc
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise CleanupFailed(f'{ERROR_CLEANUP_FAILED}: unsafe directory: {path}')
    try:
        os.rmdir(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise CleanupFailed(f'{ERROR_CLEANUP_FAILED}: cannot remove {path}: {exc}') from exc


def _create_private_file(
    value: str | os.PathLike[str],
    mode: int,
    environment: WriteEnvironment,
) -> int:
    assert_writable_target(value, environment=environment)
    path = _filesystem_path(value)
    if path is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')
    environment.require_fd_verification()
    parent_fd = trusted_parent(path)
    try:
        fd = os.open(
            os.path.basename(path),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            mode,
            dir_fd=parent_fd,
        )
    finally:
        os.close(parent_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise DatabaseOpenError('DB_OPEN_ERROR: unsafe created file')
        os.fchmod(fd, mode)
    except BaseException:
        os.close(fd)
        _remove_created_file(path)
        raise
    return fd


def create_private_file(
    value: str | os.PathLike[str],
    mode: int = 0o600,
    *,
    environment: WriteEnvironment | None = None,
) -> int:
    if mode != 0o600:
        raise DatabaseOpenError('DB_OPEN_ERROR: private files must use mode 0600')
    env = refresh_write_environment(environment, value)
    return _create_private_file(value, mode, env)


def write_private_bytes(
    value: str | os.PathLike[str],
    payload: bytes,
    mode: int = 0o600,
    *,
    environment: WriteEnvironment | None = None,
) -> Path:
    """Create a private file (``O_EXCL``, ``0600``) and write *payload* once."""
    if mode != 0o600:
        raise DatabaseOpenError('DB_OPEN_ERROR: private files must use mode 0600')
    env = refresh_write_environment(environment, value)
    fd = _create_private_file(value, mode, env)
    path = _filesystem_path(value)
    try:
        _write_all(fd, payload)
    except BaseException as exc:
        os.close(fd)
        try:
            _remove_created_file(path)
        except CleanupFailed as cleanup_error:
            raise cleanup_error from exc
        raise
    os.close(fd)
    return Path(value)


def ensure_private_directory(
    value: str | os.PathLike[str],
    mode: int = 0o700,
    *,
    environment: WriteEnvironment | None = None,
) -> bool:
    """Create exactly one private directory level; return True when created."""
    if mode != 0o700:
        raise DatabaseOpenError('DB_OPEN_ERROR: private directories must use mode 0700')
    env = refresh_write_environment(environment, value)
    assert_writable_target(value, environment=env)
    path = _filesystem_path(value)
    if path is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')
    env.require_fd_verification()
    if os.path.lexists(path):
        info = os.lstat(path)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o022
        ):
            raise DatabaseOpenError(f'DB_OPEN_ERROR: untrusted directory: {path}')
        return False
    parent_fd = trusted_parent(path)
    try:
        os.mkdir(os.path.basename(path), mode, dir_fd=parent_fd)
    except OSError as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot create directory: {path}: {exc}') from exc
    finally:
        os.close(parent_fd)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        try:
            _remove_empty_created_directory(path)
        except CleanupFailed as cleanup_error:
            raise cleanup_error from exc
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot verify created directory: {path}: {exc}') from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise DatabaseOpenError('DB_OPEN_ERROR: unsafe created directory')
        os.fchmod(fd, mode)
    except BaseException as exc:
        os.close(fd)
        try:
            _remove_empty_created_directory(path)
        except CleanupFailed as cleanup_error:
            raise cleanup_error from exc
        raise
    else:
        os.close(fd)
    return True


def create_private_tempdir(
    parent: str | os.PathLike[str],
    prefix: str,
    *,
    environment: WriteEnvironment | None = None,
) -> Path:
    """Create a private temporary directory under a verified parent."""
    probe = Path(parent) / f'{prefix}probe'
    env = refresh_write_environment(environment, probe)
    assert_writable_target(probe, environment=env)
    parent_path = _filesystem_path(parent)
    if parent_path is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')
    env.require_fd_verification()
    parent_fd = trusted_parent(probe)
    os.close(parent_fd)
    try:
        created = tempfile.mkdtemp(prefix=prefix, dir=parent_path)
    except OSError as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot create temporary directory: {exc}') from exc
    created_path = Path(created)
    try:
        os.chmod(created_path, 0o700)
    except OSError as exc:
        try:
            _remove_empty_created_directory(created_path)
        except CleanupFailed as cleanup_error:
            raise cleanup_error from exc
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot secure temporary directory: {exc}') from exc
    return created_path


def remove_private_directory(
    value: str | os.PathLike[str],
    *,
    only_if_empty: bool = False,
    environment: WriteEnvironment | None = None,
) -> bool:
    """Remove an *empty* private directory.

    There is deliberately no recursive deletion: a protected root, one of its
    ancestors, or a directory this call did not create can never be removed.
    ``only_if_empty`` turns "not empty" into ``False`` instead of an error.
    """
    env = refresh_write_environment(environment, value)
    assert_writable_target(value, environment=env)
    _refuse_protected_ancestor(value)
    path = _filesystem_path(value)
    if path is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')
    env.require_fd_verification()
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot inspect directory: {path}: {exc}') from exc
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise DatabaseOpenError(f'DB_OPEN_ERROR: unsafe directory: {path}')
    try:
        os.rmdir(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        if only_if_empty:
            return False  # cleanup-only: a non-empty directory is left alone
        raise DatabaseOpenError(
            f'DB_OPEN_ERROR: refusing to remove non-empty directory: {path}: {exc}'
        ) from exc
    return True


def _connect_verified(
    target: str,
    *,
    uri: bool,
    expected: tuple[int, int] | None,
    readonly: bool,
    environment: WriteEnvironment,
    owned: tuple[str, ...] = (),
) -> sqlite3.Connection:
    # Snapshot immediately before connect(): SQLite creates an empty database
    # file for a new path, so a post-connect failure must not leave it behind.
    before = _fd_snapshot()
    path = _filesystem_path(target)
    existed_before = path is not None and _identity(path) is not None

    def cleanup_created() -> None:
        try:
            _remove_created_database(
                CreatedDatabase(path, created_main=not existed_before, owned=owned)
            )
        except CleanupFailed as cleanup_error:
            raise cleanup_error from None

    try:
        connection = sqlite3.connect(target, uri=uri, isolation_level=None, timeout=30.0)
    except sqlite3.Error as exc:
        if not readonly:
            try:
                cleanup_created()
            except CleanupFailed as cleanup_error:
                raise cleanup_error from exc
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot open database: {exc}') from exc
    try:
        after = _fd_snapshot()
        opened = {identity for fd, identity in after.items() if before.get(fd) != identity}
        if opened & environment.protected_inodes:
            raise ProductionPathRefused(f'{ERROR_PRODUCTION_PATH_REFUSED}: opened protected inode')
        if expected is not None and expected not in opened:
            raise DatabaseOpenError('DB_OPEN_ERROR: SQLite main-file inode could not be verified')
        if expected is None:
            current = None if path is None else _identity(path)
            if current is None or current not in opened:
                raise DatabaseOpenError('DB_OPEN_ERROR: SQLite main-file fd not found')
        # First SQL statement: everything above this line only inspects fds.
        connection.execute('PRAGMA query_only=ON' if readonly else 'PRAGMA foreign_keys=ON')
        return connection
    except BaseException as exc:
        connection.close()
        if not readonly:
            try:
                cleanup_created()
            except CleanupFailed as cleanup_error:
                raise cleanup_error from exc
        raise


def _identity(path: str) -> tuple[int, int] | None:
    info = _stat_optional(path)
    return None if info is None else (info.st_dev, info.st_ino)


def _readonly_uri(value: str | os.PathLike[str]) -> tuple[str, bool]:
    text = str(value)
    if _is_uri(text):
        parts = urlsplit(text)
        if _strip_uri(text) is None:
            raise DatabaseOpenError('DB_OPEN_ERROR: invalid URI')
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != 'mode']
        query.append(('mode', 'ro'))
        return urlunsplit(('file', parts.netloc, parts.path, urlencode(query), parts.fragment)), True
    path = _filesystem_path(value)
    if path is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')
    return f"file:{quote(path, safe='/')}?mode=ro", True


def open_readonly(
    value: str | os.PathLike[str],
    *,
    environment: WriteEnvironment | None = None,
) -> sqlite3.Connection:
    """Open a database read-only after this call's own entry precondition.

    R5 §2.2: there is deliberately no ``owned_sidecars`` parameter.  The
    read-only rule (no symlinked/non-regular/protected sidecar, no hot
    rollback journal) is always applied here; a caller cannot hand in names
    that suppress it.
    """
    env = refresh_write_environment(environment, value, allow_uri=True)
    _assert_readable_target(value, environment=env)
    path = _filesystem_path(value)
    if path is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')
    assert_readonly_target_sidecars(value, environment=env)
    expected = _identity(path)
    target, uri = _readonly_uri(value)
    return _connect_verified(
        target, uri=uri, expected=expected, readonly=True, environment=env
    )


def open_rw(
    value: str | os.PathLike[str],
    *,
    environment: WriteEnvironment | None = None,
    allow_roots: tuple[str | os.PathLike[str], ...] | list[str | os.PathLike[str]] | None = None,
) -> sqlite3.Connection:
    """Open a private database for writing after its entry precondition.

    R5 §2.2: the public signature carries no ownership argument.  Internal
    orchestration that already performed the one entry check passes the
    private :class:`_SidecarOwnership` record to :func:`_open_rw_owned`; a
    caller-supplied tuple can no longer be mistaken for "created by this
    call".

    Program-level allow-list (addendum C §4.3.1 / 附錄 C §4.3.1):
    ``allow_roots`` narrows where a write may land to an explicit tuple/list
    of absolute directory roots.  ``None`` keeps the historical behaviour --
    only the production guard applies -- and is the default, so every existing
    caller is unaffected.  When supplied:

    * roots must already exist and be directories; a missing root refuses the
      call (:class:`WritePathNotAllowed`) and is never created, and an empty
      list authorizes nothing (fail closed);
    * the ``realpath``-resolved target -- ``..`` and every symlinked component
      are resolved before the comparison -- must sit below one of the roots,
      otherwise ``WRITE_PATH_NOT_ALLOWED`` is raised;
    * the production refusal is evaluated *first* (inside
      :func:`refresh_write_environment`) and can never be re-enabled by
      listing a production directory here; ``environment`` is re-collected,
      never trusted, so it cannot widen or bypass either check.
    """
    env = refresh_write_environment(environment, value, allow_roots=allow_roots)
    return _open_rw_verified(value, environment=env, ownership=None)


def _open_rw_owned(
    value: str | os.PathLike[str],
    *,
    environment: WriteEnvironment | None = None,
    ownership: '_SidecarOwnership',
) -> sqlite3.Connection:
    """Internal entry: reuse the ownership record from this command's entry check."""
    env = refresh_write_environment(environment, value)
    return _open_rw_verified(value, environment=env, ownership=ownership)


def _open_rw_verified(
    value: str | os.PathLike[str],
    *,
    environment: WriteEnvironment,
    ownership: '_SidecarOwnership | None',
) -> sqlite3.Connection:
    assert_writable_target(value, environment=environment)
    path = _filesystem_path(value)
    if path is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')
    # R3 §1 / R4 §2C: one precondition per user-provided target.  When the
    # caller passes the record that was proven absent at entry, sidecars that
    # appeared since are this call's own artefacts, not a foreign blocker.
    if ownership is None:
        ownership = assert_target_sidecars_clean(value, environment=environment)
    else:
        _assert_owned_target_sidecars(value, ownership, environment=environment)
    environment.require_fd_verification()
    fd = trusted_parent(path)
    os.close(fd)
    expected = _identity(path)
    return _connect_verified(
        path,
        uri=False,
        expected=expected,
        readonly=False,
        environment=environment,
        owned=ownership.names,
    )


def open_new_file(
    value: str | os.PathLike[str],
    mode: int = 0o600,
    *,
    environment: WriteEnvironment | None = None,
) -> sqlite3.Connection:
    if mode != 0o600:
        raise DatabaseOpenError('DB_OPEN_ERROR: private files must use mode 0600')
    env = refresh_write_environment(environment, value)
    path = _filesystem_path(value)
    if path is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')
    # R3 §1: a new target may not inherit someone else's sidecars either.
    ownership = assert_target_sidecars_clean(value, environment=env)
    fd = _create_private_file(value, mode, env)
    try:
        info = os.fstat(fd)
        return _connect_verified(
            str(value),
            uri=False,
            expected=(info.st_dev, info.st_ino),
            readonly=False,
            environment=env,
            owned=ownership.names,
        )
    except BaseException as exc:
        try:
            _remove_created_database(CreatedDatabase(path, True, ownership.names))
        except CleanupFailed as cleanup_error:
            raise cleanup_error from exc
        raise
    finally:
        os.close(fd)


def _atomic_replace_verified(
    source: str | os.PathLike[str],
    target: str | os.PathLike[str],
    *,
    environment: WriteEnvironment | None = None,
    on_replaced: Callable[[], None] | None = None,
) -> None:
    """Atomically ``os.replace`` a verified staging file onto *target*.

    Both paths must live in the same trusted directory (that is what makes the
    rename atomic), the source must be a regular ``0600`` file owned by this
    UID with ``nlink == 1``, and the target may not traverse a symlink.

    ``on_replaced`` runs immediately after ``os.replace`` returns, inside this
    controlled boundary and *before* the fd cleanup below (R5 §2.4).  It lets
    the restore caller advance its phase on the replace line itself, so an
    interruption in the cleanup is reported as a post-commit report failure
    instead of being mistaken for an unchanged target.
    """
    env = refresh_write_environment(environment, source, target)
    assert_writable_target(source, environment=env)
    assert_writable_target(target, environment=env)
    source_path = _filesystem_path(source)
    target_path = _filesystem_path(target)
    if source_path is None or target_path is None:
        raise DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')
    if os.path.dirname(source_path) != os.path.dirname(target_path):
        raise DatabaseOpenError('DB_OPEN_ERROR: staging and target must share a directory')
    if os.path.realpath(source_path) != source_path or os.path.realpath(target_path) != target_path:
        raise DatabaseOpenError('DB_OPEN_ERROR: symlink in replace paths')
    source_fd = trusted_parent(source_path)
    target_fd = trusted_parent(target_path)
    try:
        info = os.lstat(source_path)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise DatabaseOpenError('DB_OPEN_ERROR: unsafe staging file')
        try:
            os.replace(source_path, target_path)
        except OSError as exc:
            raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot replace target: {exc}') from exc
        if on_replaced is not None:
            on_replaced()  # the commit boundary: never after the cleanup below
    finally:
        for fd in (source_fd, target_fd):
            try:
                os.close(fd)
            except OSError:
                pass


def _report_staging_path(target: str) -> str:
    """Allocate a same-directory staging name for a report (no side effect)."""
    parent = os.path.dirname(target)
    name = os.path.basename(target)
    for _ in range(16):
        candidate = os.path.join(
            parent, f'.{name}.report-{os.getpid()}-{secrets.token_hex(8)}.tmp'
        )
        if not os.path.lexists(candidate):
            return candidate
    raise DatabaseOpenError('DB_OPEN_ERROR: cannot allocate a report staging name')


def _fsync_file(path: str | os.PathLike[str]) -> None:
    """fsync an already-written staging file so ENOSPC is seen before a commit."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot open staging file: {exc}') from exc
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
        ):
            raise DatabaseOpenError('DB_OPEN_ERROR: unsafe staging file')
        os.fsync(fd)
    except OSError as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot fsync staging file: {exc}') from exc
    finally:
        os.close(fd)


def _pwrite_file(path: str | os.PathLike[str], offset: int, payload: bytes) -> None:
    """Overwrite a fixed-width placeholder in an existing staging file."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot reopen staging file: {exc}') from exc
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
        ):
            raise DatabaseOpenError('DB_OPEN_ERROR: unsafe staging file')
        if os.pwrite(fd, payload, offset) != len(payload):
            raise DatabaseOpenError('DB_OPEN_ERROR: short write to staging file')
        os.fsync(fd)
    except OSError as exc:
        raise DatabaseOpenError(f'DB_OPEN_ERROR: cannot write staging file: {exc}') from exc
    finally:
        os.close(fd)
