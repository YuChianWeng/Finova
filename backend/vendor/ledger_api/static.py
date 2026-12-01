"""Static hosting for the Finova SPA under ``/finance/`` (LEDGER-1D).

The same process that answers ``/api/ledger/*`` serves the built front end, so the
page and the API are same-origin (FRONTEND-CONTRACT §0 F-2, Finova
``docs/DEPLOY.md`` §1).

Rules implemented here:

* ``LEDGER_STATIC_DIR`` is the document root; only its contents are reachable.
* ``/finance``, ``/finance/`` and any unmatched ``/finance/*`` path fall back to
  ``index.html`` (history-mode routers need that), **except** ``/finance/assets/*``
  where a missing file is a real 404 (``DEPLOY.md`` §1: "缺檔就 404，不會回 index.html").
* ``Cache-Control`` follows ``DEPLOY.md`` §1: hashed ``assets/`` files are
  immutable for a year, ``index.html`` / ``sw.js`` / ``manifest`` / icons are
  ``no-cache`` so a deploy is picked up on the next open.
* ``sw.js`` carries ``Service-Worker-Allowed: /finance/`` so the worker's scope is
  ``/finance/``.
* Path traversal is rejected: percent-encoding is decoded exactly once, ``..`` /
  ``.`` / empty segments, backslashes and NUL are refused, and the real path
  (after symlink resolution) must stay inside the document root.
* A path that *addresses the API* (``/finance/api/...`` and its encoded or
  duplicate-slash aliases) never reaches the SPA fallback: it gets the router's
  JSON ``NOT_FOUND`` envelope, byte-identical to ``/api/ledger/<missing>``.
  The decision comes from :func:`ledger_api.paths.classify` — the same function
  the server-side guard uses — while this module keeps its own strict,
  single-decode file resolution.  The envelope itself is built in
  :mod:`ledger_api.errors`, not here, so the two 404s cannot drift.
* ``index.html`` goes through the **same** boundary as every other file.  A
  symlink at the document root that points outside it is refused for the direct
  request, for ``/finance/`` and for the SPA fallback alike.
* The boundary checks the descriptor that was actually opened, not the path that
  was checked: after ``os.open`` the file's real location is read back from
  ``/proc/self/fd`` and must still be inside the document root.  A directory
  swapped for an escaping symlink between the check and the open therefore
  yields 404 instead of the outside bytes.  Symlinks *inside* the root keep
  working, which is what ``private-data/finova-dist`` uses for its assets.

Nothing here reads the database, so static requests never touch the integrity
gate.  The module returns plain data; :mod:`ledger_api.server` owns the socket.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass, field
from urllib.parse import unquote

from .errors import json_payload, router_not_found
#: The page prefix (``FRONTEND-CONTRACT`` §0 F-2); ``/finance`` without the
#: trailing slash is a valid entry point too.  Defined next to the
#: classification rules so the guard and the SPA fallback cannot disagree.
from .paths import FINANCE_PREFIX, classify

#: Prefix whose missing files must not fall back to ``index.html``.
ASSETS_SEGMENT = "assets"

#: ``DEPLOY.md`` §1 cache table.
CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
CACHE_NO_CACHE = "no-cache"

#: Every static file this service can emit is served with ``nosniff``; an
#: accurate type is therefore mandatory rather than cosmetic.
CONTENT_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
}
DEFAULT_CONTENT_TYPE = "application/octet-stream"

#: ``DEPLOY.md`` §1: the service worker's scope must be ``/finance/``.
SERVICE_WORKER_SCOPE = FINANCE_PREFIX + "/"


class StaticDirError(RuntimeError):
    """``LEDGER_STATIC_DIR`` cannot be used as a document root."""


@dataclass(frozen=True)
class StaticResult:
    """One resolved static response."""

    status: int
    content_type: str
    cache_control: str
    body: bytes = b""
    extra_headers: dict[str, str] = field(default_factory=dict)


def content_type_for(path: str) -> str:
    return CONTENT_TYPES.get(os.path.splitext(path)[1].lower(), DEFAULT_CONTENT_TYPE)


def _within(root: str, candidate: str) -> bool:
    """True when *candidate* is *root* or lives below it (both already resolved)."""

    return candidate == root or candidate.startswith(root + os.sep)


def _decode(raw: str) -> str | None:
    """Percent-decode exactly once; ``None`` for bytes that are not UTF-8.

    Decoding once is deliberate: ``%252e%252e`` becomes the literal file name
    ``%2e%2e``, which simply does not exist.  Decoding twice would turn it into
    ``..`` and is the classic double-decoding bypass.
    """

    try:
        return unquote(raw, encoding="utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError):
        return None


def _fd_realpath(fd: int) -> str:
    """The real path of an open descriptor.

    ``/proc/self/fd`` is authoritative: it names the object that was opened, so a
    symlink swapped after the containment check cannot redirect the read.  Where
    ``/proc`` is unavailable the caller fails closed (404) rather than trusting a
    path that could have changed since it was checked.
    """

    return os.readlink(f"/proc/self/fd/{fd}")


class StaticRoot:
    """A resolved document root.  Construct through :meth:`open`."""

    def __init__(self, root: str) -> None:
        self.root = root
        self._index = ("index.html",)

    @classmethod
    def open(cls, directory: str) -> StaticRoot:
        """Validate *directory* and return the resolved root.

        Raises :class:`StaticDirError` when the path is not an absolute existing
        directory containing ``index.html``; a deployment that cannot serve the
        SPA must fail at startup rather than answer 500 per request.  A root
        ``index.html`` that is itself a symlink out of the tree fails here too,
        so a misconfigured deployment never starts.
        """

        if not os.path.isabs(directory):
            raise StaticDirError("LEDGER_STATIC_DIR 必須是絕對路徑")
        if ".." in directory.split(os.sep):
            raise StaticDirError("LEDGER_STATIC_DIR 不可包含 ..")
        resolved = os.path.realpath(directory)
        if not os.path.isdir(resolved):
            raise StaticDirError(f"LEDGER_STATIC_DIR 不是目錄：{directory}")
        index = os.path.join(resolved, "index.html")
        if not os.path.isfile(index):
            raise StaticDirError(f"LEDGER_STATIC_DIR 缺少 index.html：{directory}")
        if not _within(resolved, os.path.realpath(index)):
            raise StaticDirError(f"LEDGER_STATIC_DIR 的 index.html 指向目錄外：{directory}")
        return cls(resolved)

    # ------------------------------------------------------------------ public

    def handles(self, path: str) -> bool:
        """True for every path that belongs to the SPA."""

        return path == FINANCE_PREFIX or path.startswith(FINANCE_PREFIX + "/")

    def resolve(self, path: str) -> StaticResult:
        """Map an already-split request path to a response.

        Only called when :meth:`handles` is true, so the result is always a real
        response (never ``None``).

        Classification runs first: an API-addressed path must not reach the
        history-mode fallback below.  It only *adds* a refusal — the file
        resolution that follows keeps its own decode-once, reject-dot-segments
        rules and never consults the classification.
        """

        if classify(path).refuse:
            return api_not_found()
        if path == FINANCE_PREFIX or path == FINANCE_PREFIX + "/":
            return self._serve_index()
        suffix = path[len(FINANCE_PREFIX) + 1 :]
        decoded = _decode(suffix)
        if decoded is None:
            return not_found()
        if "\\" in decoded or "\x00" in decoded:
            return not_found()
        segments = decoded.split("/")
        for segment in segments:
            if segment in ("", ".", ".."):
                return not_found()
        candidate = os.path.join(self.root, *segments)
        try:
            resolved = os.path.realpath(candidate)
        except (OSError, ValueError):
            return not_found()
        if not _within(self.root, resolved):
            # A ``..`` that survived normalisation, or a symlink pointing out of
            # the document root: never read it.
            return not_found()
        if os.path.isdir(resolved):
            return not_found()
        if os.path.isfile(resolved):
            return self._serve_file(segments, decoded)
        if segments[0] == ASSETS_SEGMENT:
            # ``DEPLOY.md`` §1: a missing hashed asset — and the ``assets``
            # directory itself — is a 404, never index.html.
            return not_found()
        return self._serve_index()

    # ----------------------------------------------------------------- private

    def _serve_index(self) -> StaticResult:
        return self._read(self._index, "index.html")

    def _serve_file(self, segments: list[str], decoded: str) -> StaticResult:
        return self._read(tuple(segments), decoded)

    def _read(self, segments: tuple[str, ...], decoded: str) -> StaticResult:
        body = self._read_within_root(segments)
        if body is None:
            return not_found()
        cache = CACHE_IMMUTABLE if decoded.startswith(ASSETS_SEGMENT + "/") else CACHE_NO_CACHE
        extra: dict[str, str] = {}
        if decoded == "sw.js":
            extra["Service-Worker-Allowed"] = SERVICE_WORKER_SCOPE
        return StaticResult(
            status=200,
            content_type=content_type_for(decoded),
            cache_control=cache,
            body=body,
            extra_headers=extra,
        )

    def _read_within_root(self, segments: tuple[str, ...]) -> bytes | None:
        """Read a regular file that provably lives inside the document root.

        Two containment checks are applied to different objects, on purpose:

        1. the pre-open ``realpath`` of the candidate, so an escaping symlink is
           refused without ever being opened;
        2. the post-open descriptor's real path from ``/proc/self/fd``, which is
           the object that will actually be read.  A directory replaced by an
           escaping symlink between (1) and the ``os.open`` is caught here.

        ``O_NOFOLLOW`` is deliberately not used: a symlink whose target is inside
        the root is a supported deployment shape, and refusing it would break the
        build output this server exists to serve.  ``O_NONBLOCK`` + ``S_ISREG``
        keeps a FIFO from blocking the worker; ``O_CLOEXEC`` keeps the descriptor
        out of anything spawned later.
        """

        candidate = os.path.join(self.root, *segments)
        try:
            resolved = os.path.realpath(candidate)
        except (OSError, ValueError):
            return None
        if not _within(self.root, resolved):
            return None

        flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(candidate, flags)
        except OSError:
            return None
        try:
            try:
                info = os.fstat(fd)
            except OSError:
                return None
            if not stat.S_ISREG(info.st_mode):
                return None
            try:
                actual = _fd_realpath(fd)
            except OSError:
                # No ``/proc``: the descriptor cannot be verified, so fail closed.
                return None
            if actual.endswith(" (deleted)"):
                return None
            if not _within(self.root, actual):
                return None
            chunks: list[bytes] = []
            while True:
                try:
                    piece = os.read(fd, 65536)
                except OSError:
                    return None
                if not piece:
                    break
                chunks.append(piece)
            return b"".join(chunks)
        finally:
            os.close(fd)


def api_not_found() -> StaticResult:
    """The router's 404 envelope for a path that addresses the API.

    The bytes come from :func:`ledger_api.errors.router_not_found` — the same
    factory the router raises — so a static-side API miss and
    ``/api/ledger/<missing>`` are the same response by construction, not by a
    copied string.
    """

    return StaticResult(
        status=404,
        content_type="application/json; charset=utf-8",
        cache_control="private, no-store",
        body=json_payload(router_not_found().body()),
    )


def not_found() -> StaticResult:
    """A static miss: the API's JSON envelope, never a page."""

    payload = json.dumps(
        {"version": 1, "error": {"code": "NOT_FOUND", "message": "找不到這個資源"}},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return StaticResult(
        status=404,
        content_type="application/json; charset=utf-8",
        cache_control="private, no-store",
        body=payload,
    )
