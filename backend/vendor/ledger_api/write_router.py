"""P2-C2a: the ledger write router as an in-process WSGI application.

Contract: ``projects/finance-redesign/TECH-SPEC-APPENDIX-C-P2-SANDBOX.md``
§4.1 (env vars and the G0 posture), §7.2 (the six P2 endpoints), §7.4 (write
routing behaviour), §8.2 (the read-station integrity gate is untouched) and
§9 (server-side stamps).

Scope, deliberately: **no socket**.  This module builds a callable that turns
``(method, path, headers, body)`` into the contract's envelope; it never binds,
listens, opens a database or installs a service.  ``ledger_api.server`` is not
modified, so every existing ``GET /api/ledger/*`` answer is byte-for-byte what
it was before this card.  Wiring this app into the HTTP transport (and the
single-threaded read-write connection it needs) is P2-C2b.

Layer discipline (§7.2): a route does exactly three things — parse/validate the
request *shape*, call one :mod:`finance_core.write` operation, and serialise the
result.  No business rule is restated here: amounts, categories, idempotency,
optimistic locking, trash semantics, I1-I6 and every error code come from the
write core.  The only things this module decides are the ones the transport owns
by definition: method/path gating, credentials, body limits, the ``origin``
stamp (§9.4) and the one server-side ``now()`` per request (§9.2).

Authentication (§4.1 / §13.1).  The actor header is **attribution, never
authentication**:

* no token configured (G0) -> every write is refused with ``403 FORBIDDEN``;
  an ``LEDGER_ACTOR_HEADER`` alone never unlocks a write;
* token configured -> the ``Authorization: Bearer`` value is verified first
  (constant-time, against a SHA-256 digest so the stored file never holds a
  value that leaks length through comparison); only then is the actor header
  read;
* the token itself lives in a ``0600`` file (``LEDGER_WRITE_TOKEN_FILE``), not in
  the environment file — §4.1 forbids a token in
  ``~/.config/ledger-sandbox/env``.

Not in this layer, on purpose: ``Origin`` / ``Sec-Fetch-Site`` CSRF checks, the
request timeout and peer-IP capture.  Those belong to the transport that knows
the public origin and the TCP peer; a bearer credential cannot be attached by a
cross-site form post and this app emits no CORS headers, so CSRF is not the
control that stands between a browser and a write here.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import re
import sqlite3
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Iterator, Mapping

from finance_core import errors as core_errors
from finance_core import write as core_write

from .errors import HTTP_STATUS, ApiError, json_payload, router_not_found, validation_error
from .money import SQLITE_INT_MAX
from .timeutil import now_taipei

__all__ = [
    "DEFAULT_MAX_BODY_BYTES",
    "FORBIDDEN_WRITE_ROOTS",
    "MAX_BODY_CEILING",
    "STAGING_WRITE_ROOT",
    "LedgerWriteApp",
    "WriteResponse",
    "WriteSettings",
    "is_header_name",
    "token_sha256",
]

#: §4.1: ``LEDGER_MAX_BODY_BYTES`` default (1 MiB).
DEFAULT_MAX_BODY_BYTES = 1048576

#: An operator typo must not turn one request into an unbounded read.  §4.1
#: only names the default; the ceiling is this build's fail-closed bound.
MAX_BODY_CEILING = 64 * 1024 * 1024

#: §7.4: every response -- success or failure -- carries this, not only errors.
CACHE_CONTROL = "private, no-store"

#: §9.4: the P2 website is one canonical write surface.
WRITE_SOURCE = "web"
WRITE_CLIENT = "wealth-dashboard"

#: §12.2: a client-supplied request id is reused only when it fits this bound.
REQUEST_ID_HEADER = "X-Request-Id"
MAX_REQUEST_ID_LENGTH = 128

AUTH_SCHEME = "bearer"
AUTH_REALM = 'Bearer realm="ledger-write"'

#: ``private-data/ledger-staging`` is the read-only staging copy (§4.1, §13.4).
STAGING_WRITE_ROOT = "/home/ubuntu/services/finance-core/private-data/ledger-staging"

#: §4.1 / §13.4: ``(path, refuse_descendants)``.  A write root that **is** one of
#: these, or that **contains** one of them, is refused: ``/home`` would hand the
#: whole home directory (production included) to the router.  Whether a root
#: *inside* one of them is refused depends on what it is: the appendix's own
#: example root (``.../private-data/ledger-test``) lives inside ``/home/ubuntu``
#: and must stay legal, while nothing may sit inside the production or staging
#: data directories.
FORBIDDEN_WRITE_ROOTS: tuple[tuple[str, bool], ...] = (
    ("/", False),
    ("/home/ubuntu", False),
    ("/home/ubuntu/data/finance", True),
    (STAGING_WRITE_ROOT, True),
)

_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9!#$%&'*+.^_`|~-]{0,63}$")
_ACTOR_RE = re.compile(r"^[\x21-\x7e][\x20-\x7e]{0,199}$")
_JSON_MEDIA_TYPE = "application/json"


def is_header_name(value: str) -> bool:
    """True when *value* is a syntactically valid HTTP field name (§4.1)."""

    return bool(_HEADER_NAME_RE.match(value))



# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------
def token_sha256(token: str) -> bytes:
    """The only form of the write token this process keeps in memory."""

    return hashlib.sha256(token.encode("utf-8")).digest()


@dataclass(frozen=True)
class WriteSettings:
    """Everything the router needs from the environment, resolved at startup.

    :func:`ledger_api.config.load_config` builds this from ``LEDGER_*``; the app
    itself never reads ``os.environ``, so a test can construct one directly and
    a running process cannot be reconfigured under a live request.
    """

    enabled: bool = False
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    allow_roots: tuple[str, ...] = ()
    actor_header: str | None = None
    token_sha256: bytes | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.max_body_bytes, int) or isinstance(self.max_body_bytes, bool):
            raise TypeError("max_body_bytes must be an int")
        if not 0 < self.max_body_bytes <= MAX_BODY_CEILING:
            raise ValueError(f"max_body_bytes must be in 1..{MAX_BODY_CEILING}")
        if self.enabled and not self.allow_roots:
            # §4.1/§4.3.1: an empty allow-list authorises nothing.  Enabling
            # writes without one is a configuration bug, not a permissive mode.
            raise ValueError("LEDGER_WRITE_ENABLED=1 requires a non-empty LEDGER_WRITE_ALLOW_ROOTS")
        if self.token_sha256 is not None and len(self.token_sha256) != 32:
            raise ValueError("token_sha256 must be a SHA-256 digest")
        if self.actor_header is not None and not _HEADER_NAME_RE.match(self.actor_header):
            raise ValueError("actor_header must be an HTTP header name")

    @classmethod
    def from_token(cls, token: str, **values: Any) -> "WriteSettings":
        """Build settings from a plaintext token (tests and the config loader)."""

        return cls(token_sha256=token_sha256(token), **values)

    @property
    def has_credential(self) -> bool:
        """False in G0: no token means no write can ever be authorised."""

        return self.token_sha256 is not None


# ---------------------------------------------------------------------------
# request / response
# ---------------------------------------------------------------------------
class HeaderMap(Mapping[str, str]):
    """Case-insensitive header view (WSGI gives ``HTTP_X_ACTOR`` already split)."""

    __slots__ = ("_values",)

    def __init__(self, values: Mapping[str, str] | None = None) -> None:
        self._values: dict[str, str] = {}
        for key, value in (values or {}).items():
            self._values[str(key).lower()] = str(value)

    def __getitem__(self, key: str) -> str:
        return self._values[str(key).lower()]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def get(self, key: str, default: str | None = None) -> str | None:  # type: ignore[override]
        return self._values.get(str(key).lower(), default)


@dataclass(frozen=True)
class WriteResponse:
    """One write response: status, JSON body and the headers §7.4 requires."""

    status: int
    payload: bytes
    headers: Mapping[str, str]

    def header(self, name: str) -> str | None:
        for key, value in self.headers.items():
            if key.lower() == name.lower():
                return value
        return None

    def json(self) -> dict[str, Any]:
        return json.loads(self.payload.decode("utf-8")) if self.payload else {}


def _json_response(
    status: int,
    body: Mapping[str, Any],
    *,
    extra_headers: Mapping[str, str] | None = None,
) -> WriteResponse:
    payload = json_payload(body)
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Content-Length": str(len(payload)),
        "Cache-Control": CACHE_CONTROL,
        "X-Content-Type-Options": "nosniff",
    }
    if extra_headers:
        headers.update(extra_headers)
    return WriteResponse(status=status, payload=payload, headers=headers)


class _Refusal(ApiError):
    """An envelope that also needs one or more response headers (Allow, WWW-...)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        details: Mapping[str, list[str]] | None = None,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(code, message, status=status, details=details)
        self.extra_headers = dict(extra_headers or {})


def _method_not_allowed(allow: str, message: str) -> _Refusal:
    """§7.4: JSON envelope, ``Allow`` for this route, private no-store."""

    return _Refusal(
        "METHOD_NOT_ALLOWED",
        message,
        status=HTTP_STATUS["METHOD_NOT_ALLOWED"],
        extra_headers={"Allow": allow},
    )


def _too_large(limit: int) -> ApiError:
    """§4.1: over ``LEDGER_MAX_BODY_BYTES`` -> 413 with ``VALIDATION_ERROR``."""

    return ApiError(
        "VALIDATION_ERROR",
        "請求內容超過上限",
        status=413,
        details={"body": [f"body 不可超過 {limit} bytes"]},
    )


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _Route:
    method: str
    pattern: re.Pattern[str]
    action: str

    @property
    def has_id(self) -> bool:
        return "id" in self.pattern.groupindex


#: §7.2: the six P2 endpoints, exactly.  Paths are matched literally (no
#: normalisation, no dot-segment collapsing): an unknown spelling is a 404, never
#: a silently different route.
ROUTES: tuple[_Route, ...] = (
    _Route("POST", re.compile(r"^/api/ledger/transactions$"), "create"),
    _Route("POST", re.compile(r"^/api/ledger/transfers$"), "transfer"),
    _Route("POST", re.compile(r"^/api/ledger/transactions/bulk$"), "bulk"),
    _Route("PATCH", re.compile(r"^/api/ledger/transactions/(?P<id>[^/]+)$"), "update"),
    _Route("DELETE", re.compile(r"^/api/ledger/transactions/(?P<id>[^/]+)$"), "delete"),
    _Route("POST", re.compile(r"^/api/ledger/trash/transactions/(?P<id>[^/]+)/restore$"), "restore"),
)

#: Paths where the read transport already answers ``GET``; only these may list
#: ``GET`` in ``Allow`` (§7.4 "Allow 依路由").  The id form is numeric on purpose:
#: ``/transactions/bulk`` is not a transaction, so it must not advertise GET.
READ_PATHS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^/api/ledger/transactions$"),
    re.compile(r"^/api/ledger/transactions/\d+$"),
)

_ALLOW_ORDER = ("GET", "POST", "PATCH", "DELETE")


def _candidates(path: str) -> tuple[_Route, ...]:
    """Routes whose *path* matches, exact paths before id-bearing ones."""

    exact = tuple(route for route in ROUTES if not route.has_id and route.pattern.match(path))
    if exact:
        return exact
    return tuple(route for route in ROUTES if route.pattern.match(path))


def _allowed_methods(path: str, candidates: tuple[_Route, ...]) -> str:
    methods = {route.method for route in candidates}
    if any(pattern.match(path) for pattern in READ_PATHS):
        methods.add("GET")
    return ", ".join(method for method in _ALLOW_ORDER if method in methods)


def _transaction_id(value: str) -> int:
    """A path id is a positive integer SQLite can bind as int64.

    The int64 ceiling is enforced here, not in the core: an out-of-range id can
    only fail when SQLite binds it (``OverflowError``), which would reach the
    HTTP boundary as an opaque 500 instead of §9's ``VALIDATION_ERROR``.  The
    ``int()`` conversion is guarded too, because CPython refuses integer string
    literals longer than 4300 digits with a plain ``ValueError``.
    """

    if not value.isascii() or not value.isdigit():
        raise validation_error({"id": ["id 必須是正整數"]})
    try:
        identifier = int(value)
    except ValueError as exc:  # CPython caps int/str conversion at 4300 digits
        raise validation_error({"id": [f"id 必須介於 1 與 {SQLITE_INT_MAX}"]}) from exc
    if not 1 <= identifier <= SQLITE_INT_MAX:
        raise validation_error({"id": [f"id 必須介於 1 與 {SQLITE_INT_MAX}"]})
    return identifier


def _check_bulk_ids(payload: Mapping[str, Any]) -> None:
    """Refuse bulk ids SQLite cannot bind, before the core sees the request.

    Only the int64 domain is decided here -- it belongs to the storage
    boundary, not to a business rule.  ``finance_core`` still owns the shape,
    emptiness, duplicate and ``BULK_LIMIT`` checks, and their error messages.
    """

    value = payload.get("ids")
    if not isinstance(value, (list, tuple)):
        return
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int):
            continue
        if not 1 <= item <= SQLITE_INT_MAX:
            raise validation_error({"ids": [f"ids 必須介於 1 與 {SQLITE_INT_MAX}"]})


def _environ_headers(environ: Mapping[str, Any]) -> HeaderMap:
    values: dict[str, str] = {}
    for key, value in environ.items():
        if key.startswith("HTTP_"):
            values[key[5:].replace("_", "-")] = str(value)
    for key in ("CONTENT_TYPE", "CONTENT_LENGTH"):
        if environ.get(key) is not None and str(environ.get(key)) != "":
            values[key.replace("_", "-")] = str(environ[key])
    return HeaderMap(values)


def _request_id(headers: HeaderMap) -> str:
    candidate = (headers.get(REQUEST_ID_HEADER) or "").strip()
    if candidate and len(candidate) <= MAX_REQUEST_ID_LENGTH and candidate.isascii():
        if all(0x20 <= ord(character) <= 0x7E for character in candidate):
            return candidate
    return str(uuid.uuid4())


def _is_json_content_type(headers: HeaderMap) -> bool:
    raw = headers.get("Content-Type")
    if not raw:
        return False
    media, _, _parameters = raw.partition(";")
    return media.strip().lower() == _JSON_MEDIA_TYPE


# ---------------------------------------------------------------------------
# the app
# ---------------------------------------------------------------------------
Runner = Callable[[Callable[[sqlite3.Connection], Any]], Any]


class LedgerWriteApp:
    """The six §7.2 write endpoints as one callable; no socket, no listener.

    ``runner`` is the only way this app reaches SQLite: it is called once per
    request with a callback that receives the connection to use, exactly like
    :meth:`ledger_api.db.Database.run`.  In C2a's tests it is a direct call on a
    synthetic connection; C2b supplies the single-threaded read-write
    connection.  Nothing here opens, closes or reconfigures a database.

    Two entry points, one implementation: :meth:`handle` for WSGI environ and
    :meth:`dispatch` for a transport that already has method/path/headers (the
    existing ``http.server`` handler).  ``dispatch`` enforces every gate before
    it asks ``read_body`` for a single byte, so a rejected request is never read.
    """

    def __init__(
        self,
        runner: Runner,
        settings: WriteSettings,
        *,
        now: Callable[[], datetime] | None = None,
        session_authenticate: Callable[[HeaderMap], str] | None = None,
        access_authenticate: Callable[[HeaderMap], str] | None = None,
    ) -> None:
        if not callable(runner):
            raise TypeError("runner must be callable")
        self._runner = runner
        self._settings = settings
        self._clock = now or now_taipei
        self._session_authenticate = session_authenticate
        self._access_authenticate = access_authenticate

    # -- entry points --------------------------------------------------------
    def __call__(self, environ: Mapping[str, Any], start_response: Callable[..., Any]) -> list[bytes]:
        response = self.handle(environ)
        reason = http.client.responses.get(response.status, "Unknown")
        start_response(f"{response.status} {reason}", list(response.headers.items()))
        return [response.payload]

    def handle(self, environ: Mapping[str, Any]) -> WriteResponse:
        method = str(environ.get("REQUEST_METHOD") or "").strip().upper()
        path = environ.get("PATH_INFO")
        path = "/" if not path else str(path)
        stream = environ.get("wsgi.input")
        read_body: Callable[[int], bytes] | None = None
        if stream is not None:
            read_body = stream.read
        return self.dispatch(method, path, _environ_headers(environ), read_body=read_body)

    def dispatch(
        self,
        method: str,
        path: str,
        headers: Mapping[str, str] | None = None,
        *,
        read_body: Callable[[int], bytes] | None = None,
    ) -> WriteResponse:
        method = str(method).strip().upper()
        path = str(path)
        resolved = headers if isinstance(headers, HeaderMap) else HeaderMap(headers)
        request_id = _request_id(resolved)
        try:
            if method == "HEAD":
                # §7.4: HEAD is always 405 (health checks use GET).
                raise _method_not_allowed("GET", "本 API 只支援 GET")
            if not self._settings.enabled:
                # §7.4 staging row: everything that is not GET is 405 + Allow:
                # GET, including unknown paths -- the disabled state decides
                # before routing, so it cannot leak which paths would exist.
                raise _method_not_allowed("GET", "本 API 只支援 GET")
            if method == "GET":
                # The read transport owns GET; this app is mounted for non-GET
                # only.  Reaching here means a wiring error, and the answer stays
                # the one staging gives today rather than a fabricated 200.
                raise _method_not_allowed("GET", "本 API 只支援 GET")

            candidates = _candidates(path)
            if not candidates:
                raise router_not_found()
            route = next((item for item in candidates if item.method == method), None)
            if route is None:
                raise _method_not_allowed(
                    _allowed_methods(path, candidates), f"此端點不支援 {method}"
                )

            # Credential first, attribution second: the actor header is never
            # consulted while the token is unverified.
            actor = self._authenticate(resolved)
            body = self._read_body(resolved, read_body)
            payload = self._parse_body(body, resolved)
            if route.action == "bulk":
                _check_bulk_ids(payload)
            origin = {
                "source": WRITE_SOURCE,
                "client": WRITE_CLIENT,
                "actor": actor,
                "request_id": request_id,
            }
            transaction_id: int | None = None
            if route.has_id:
                match = route.pattern.match(path)
                assert match is not None  # _candidates matched the same pattern
                transaction_id = _transaction_id(match.group("id"))
            # §9.2: one server-side clock for the whole request.
            stamp = self._clock()
            data = self._runner(
                lambda connection: self._operate(
                    connection, route.action, payload, transaction_id, origin, stamp
                )
            )
            return _json_response(
                200, {"version": 1, "data": data}, extra_headers={REQUEST_ID_HEADER: request_id}
            )
        except _Refusal as exc:
            return self._failure(exc, request_id=request_id, extra=exc.extra_headers)
        except ApiError as exc:
            return self._failure(exc, request_id=request_id)
        except core_errors.WriteError as exc:
            return self._failure(self._core_error(exc), request_id=request_id)
        except sqlite3.OperationalError as exc:
            message = str(exc).casefold()
            if "locked" in message or "busy" in message:
                return self._failure(
                    ApiError("DB_BUSY", "資料庫忙碌，請稍後重試"), request_id=request_id
                )
            _log_internal(path, exc)
            return self._failure(
                ApiError("INTERNAL_ERROR", "伺服器內部錯誤"), request_id=request_id
            )
        except Exception as exc:  # noqa: BLE001 - one HTTP boundary
            _log_internal(path, exc)
            return self._failure(
                ApiError("INTERNAL_ERROR", "伺服器內部錯誤"), request_id=request_id
            )

    # -- gate: credentials ---------------------------------------------------
    def _authenticate(self, headers: HeaderMap) -> str:
        """Verify the token, then read the actor header; return the actor stamp.

        Raises ``_Refusal`` (401/403) instead of returning a sentinel so the
        ordering below cannot be reversed by a caller.
        """

        # The explicit remote gate wins before every legacy credential path.
        # It derives attribution exclusively from a verified user JWT.
        if self._access_authenticate is not None:
            return self._access_authenticate(headers)
        settings = self._settings
        if settings.token_sha256 is None:
            # §4.1 G0: no token configured means no write is authorised, and an
            # actor header on its own is not a credential.
            raise _Refusal(
                "FORBIDDEN",
                "此部署未設定寫入憑證（G0），寫入一律拒絕",
                status=HTTP_STATUS["FORBIDDEN"],
            )
        raw = (headers.get("Authorization") or "").strip()
        if headers.get('Authorization') is None and self._session_authenticate is not None:
            return self._session_authenticate(headers)
        if not raw:
            raise _Refusal(
                "AUTH_EXPIRED",
                "需要寫入憑證",
                status=HTTP_STATUS["AUTH_EXPIRED"],
                extra_headers={"WWW-Authenticate": AUTH_REALM},
            )
        scheme, _, presented = raw.partition(" ")
        presented = presented.strip()
        if scheme.lower() != AUTH_SCHEME or not presented:
            raise _Refusal(
                "AUTH_EXPIRED",
                "寫入憑證無效",
                status=HTTP_STATUS["AUTH_EXPIRED"],
                extra_headers={"WWW-Authenticate": AUTH_REALM},
            )
        if not hmac.compare_digest(token_sha256(presented), settings.token_sha256):
            raise _Refusal(
                "AUTH_EXPIRED",
                "寫入憑證無效",
                status=HTTP_STATUS["AUTH_EXPIRED"],
                extra_headers={"WWW-Authenticate": AUTH_REALM},
            )
        if settings.actor_header is None:
            # No attribution header configured: a non-secret fingerprint of the
            # verified credential keeps history traceable without recording it.
            return f"{WRITE_SOURCE}:bearer:{settings.token_sha256.hex()[:8]}"
        value = (headers.get(settings.actor_header) or "").strip()
        if not value:
            raise _Refusal(
                "FORBIDDEN",
                f"缺少 {settings.actor_header}，無法記錄寫入者",
                status=HTTP_STATUS["FORBIDDEN"],
            )
        if not _ACTOR_RE.match(value):
            raise _Refusal(
                "FORBIDDEN",
                f"{settings.actor_header} 不合法",
                status=HTTP_STATUS["FORBIDDEN"],
            )
        return f"{WRITE_SOURCE}:{value}"

    # -- gate: body ----------------------------------------------------------
    def _read_body(self, headers: HeaderMap, read_body: Callable[[int], bytes] | None) -> bytes:
        """Read at most ``limit + 1`` bytes, so an over-limit body is never held.

        A declared ``Content-Length`` over the limit is refused before the
        stream is touched; an undeclared or lying stream is capped by the read
        itself.
        """

        limit = self._settings.max_body_bytes
        declared = headers.get("Content-Length")
        if declared is not None:
            text = declared.strip()
            if not text.isascii() or not text.isdigit():
                raise validation_error({"Content-Length": ["Content-Length 不合法"]})
            if int(text) > limit:
                raise _too_large(limit)
        if read_body is None:
            return b""
        body = read_body(limit + 1)
        if body is None:  # pragma: no cover - non-conforming stream
            return b""
        body = bytes(body)
        if len(body) > limit:
            raise _too_large(limit)
        return body

    def _parse_body(self, body: bytes, headers: HeaderMap) -> dict[str, Any]:
        if not body:
            return {}
        if not _is_json_content_type(headers):
            raise validation_error({"Content-Type": ["必須是 application/json"]})
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise validation_error({"body": ["body 必須是 UTF-8"]}) from exc
        try:
            value = json.loads(text)
        except (ValueError, RecursionError) as exc:
            # JSONDecodeError is a ValueError, and CPython >= 3.11 also raises a
            # plain ValueError when an integer literal exceeds 4300 digits.
            # Deeply nested input raises RecursionError from the C scanner; a
            # ~195 KB body is enough, so it must not escape as a 500.
            raise validation_error({"body": ["body 必須是合法 JSON"]}) from exc
        if not isinstance(value, dict):
            raise validation_error({"body": ["body 必須是 JSON 物件"]})
        return value

    # -- operations ----------------------------------------------------------
    def _operate(
        self,
        connection: sqlite3.Connection,
        action: str,
        payload: Mapping[str, Any],
        transaction_id: int | None,
        origin: Mapping[str, Any],
        stamp: datetime,
    ) -> dict[str, Any]:
        """One core call per action, then serialise what the core returned."""

        if action == "create":
            data = dict(payload)
            data["origin"] = origin
            result = core_write.create_transaction(connection, data, now=stamp)
            return {"status": result.status, "transaction": _leg(result.ids, result.version)}
        if action == "transfer":
            data = dict(payload)
            data["origin"] = origin
            result = core_write.create_transfer(connection, data, now=stamp)
            return {
                "status": result.status,
                "legs": [_leg((identifier,), result.version) for identifier in result.ids],
                "fee": None,
            }
        if action == "update":
            assert transaction_id is not None
            result = core_write.update_transaction(
                connection, transaction_id, payload, now=stamp, origin=origin
            )
            data: dict[str, Any] = {"changed_fields": list(result.changed_fields)}
            if len(result.ids) == 1:
                data["transaction"] = _leg(result.ids, result.version)
            else:
                data["legs"] = [_leg((identifier,), result.version) for identifier in result.ids]
            return data
        if action == "delete":
            assert transaction_id is not None
            result = core_write.delete_transaction(
                connection,
                transaction_id,
                expected_version=payload.get("expected_version"),
                reason=payload.get("reason"),
                now=stamp,
                origin=origin,
            )
            return {
                "deleted_ids": [int(identifier) for identifier in result.ids],
                "purge_after": result.purge_after,
            }
        if action == "restore":
            assert transaction_id is not None
            if payload:
                # The contract's restore body is empty; refusing beats silently
                # ignoring a field the client believed was applied (§9.2).
                raise validation_error({key: ["restore 端點不接受這個欄位"] for key in payload})
            result = core_write.restore_transaction(
                connection, transaction_id, now=stamp, origin=origin
            )
            return {"restored": [_leg((identifier,), result.version) for identifier in result.ids]}
        if action == "bulk":
            choice = payload.get("action")
            if choice == "update":
                result = core_write.bulk_update(
                    connection,
                    payload.get("ids"),  # type: ignore[arg-type]
                    payload.get("patch"),  # type: ignore[arg-type]
                    now=stamp,
                    origin=origin,
                )
            elif choice == "delete":
                result = core_write.bulk_delete(
                    connection,
                    payload.get("ids"),  # type: ignore[arg-type]
                    reason=payload.get("reason"),
                    now=stamp,
                    origin=origin,
                )
            else:
                raise validation_error({"action": ["bulk action 必須是 update 或 delete"]})
            return {"affected": result.affected}
        raise AssertionError(f"unknown write action: {action}")  # pragma: no cover

    # -- envelopes -----------------------------------------------------------
    def _core_error(self, exc: core_errors.WriteError) -> ApiError:
        if exc.code == core_errors.INVARIANT_VIOLATION:
            # §11.2: the rule id is a server-log fact, not a client-facing code.
            rules = ",".join(exc.details.get("rule", [])) if exc.details else ""
            print(f"INTEGRITY_VIOLATION rule={rules}", file=sys.stderr, flush=True)
        return ApiError(exc.api_code, exc.message, details=exc.details, current=exc.current)

    def _failure(
        self,
        exc: ApiError,
        *,
        request_id: str | None = None,
        extra: Mapping[str, str] | None = None,
    ) -> WriteResponse:
        headers = dict(extra or {})
        if request_id:
            headers[REQUEST_ID_HEADER] = request_id
        return _json_response(exc.status, exc.body(), extra_headers=headers)


def _leg(ids: tuple[int, ...] | list[int], version: int) -> dict[str, Any]:
    """The §7.5 compact ``Transaction``: the id and the version it now has."""

    return {"id": int(ids[0]) if ids else None, "version": int(version)}


def _log_internal(path: str, exc: BaseException) -> None:
    """Fixed diagnostics: route and exception type only, never row values."""

    print(f"ERROR {path} {type(exc).__name__}", file=sys.stderr, flush=True)
