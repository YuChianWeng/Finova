"""HTTP server: ThreadingHTTPServer bound to 127.0.0.1 only."""

from __future__ import annotations

import csv
import io
import signal
import sqlite3
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from finance_core import db as core_db

from . import integrity
from .browser_auth import BrowserSessions, SESSION_PATHS
from .config import Config, ConfigError, check_access_configuration, check_schema_version, load_config
from .cf_access import AccessVerifier, TrustUnavailable
from .db import Database
from .errors import ApiError, json_payload, router_not_found
from .integrity import IntegrityGate
from .paths import FINANCE_PREFIX, classify
from .router import resolve
from .service import LedgerService
from .static import StaticDirError, StaticResult, StaticRoot
from .write_db import WriteDatabase
from .write_router import HeaderMap, LedgerWriteApp, WriteResponse

SERVER_VERSION = "ledger-api/0.1"

#: Every ``/api/*`` path outside :data:`ledger_api.paths.LEDGER_PREFIX` is a 404
#: with the contract envelope, never the SPA fallback (LEDGER-1D §1).
#: :func:`ledger_api.paths.classify` decides which paths those are: the raw,
#: once-decoded and twice-decoded forms are all checked, and ``/finance/api/*``
#: is part of the same API surface.  The method guard runs before any of this,
#: so a ``POST`` to an API path stays ``405`` rather than ``404``.
API_PREFIX = "/api"

#: Parser-level rejections happen before routing, so they never reach
#: ``ApiError``.  R4 §2 P1-10 / R5 §3 #6 require the same JSON envelope,
#: content type and ``Cache-Control`` headers for them; the error code is the
#: contract's existing ``VALIDATION_ERROR`` (no new parser-only code), while
#: the HTTP status keeps the parser's 400/414/431/505 meaning.
PARSER_ERRORS: dict[int, tuple[str, str]] = {
    400: ("VALIDATION_ERROR", "請求格式錯誤"),
    414: ("VALIDATION_ERROR", "請求位址過長"),
    431: ("VALIDATION_ERROR", "請求標頭過大"),
    505: ("VALIDATION_ERROR", "不支援的 HTTP 版本"),
    405: ("METHOD_NOT_ALLOWED", "本 API 只支援 GET"),
    501: ("METHOD_NOT_ALLOWED", "本 API 只支援 GET"),
}
PARSER_ERROR_FALLBACK = ("INTERNAL_ERROR", "請求無法處理")


class CsvResult:
    def __init__(self, content: str, filename: str = "ledger-export.csv") -> None:
        self.content = content
        self.filename = filename


def _csv_for_rows(rows: list[sqlite3.Row], service: LedgerService) -> CsvResult:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        [
            "日期",
            "時間",
            "類型",
            "帳戶",
            "主分類",
            "子分類",
            "商家",
            "備註",
            "金額",
            "幣別",
            "標籤",
            "專案",
            "來源",
            "id",
        ]
    )
    tags_by_transaction, _, _ = service._page_extras(rows)
    for row in rows:
        transaction_id = int(row["id"])
        occurred = str(row["timestamp"])
        date_value = str(row["date"] or occurred[:10])
        time_value = occurred[11:19] if len(occurred) >= 19 else ""
        category = row["category_key"]
        main_name = ""
        sub_name = ""
        if category and category in service.meta.categories:
            info = service.meta.categories[str(category)]
            if info.parent_key and info.parent_key in service.meta.categories:
                main_name = service.meta.categories[info.parent_key].name
                sub_name = info.name
            else:
                main_name = info.name
        account_info = service.meta.accounts.get(str(row["account_key"]))
        account_name = account_info.name if account_info else str(row["account_key"])
        tags = "、".join(item["name"] for item in tags_by_transaction.get(transaction_id, []))
        amount = row["amount_minor"]
        from .money import format_amount

        amount_text = format_amount(
            abs(int(amount)) if amount is not None else None,
            abs(row["amount"]) if row["amount"] is not None else None,
            service.meta.exponent(str(row["currency"])),
        )
        writer.writerow(
            [
                date_value,
                time_value,
                str(row["transaction_type"]),
                account_name,
                main_name,
                sub_name,
                "" if row["merchant"] is None else str(row["merchant"]),
                "" if row["note"] is None else str(row["note"]),
                amount_text,
                str(row["currency"]),
                tags,
                "" if row["project_name"] is None else str(row["project_name"]),
                str(row["source"]),
                transaction_id,
            ]
        )
    return CsvResult("\ufeff" + buffer.getvalue())


def _split_request_target(target: str) -> tuple[str, str]:
    """Return ``(path, query)`` for a request target without losing ``//``.

    ``urlsplit("//api/ledger/accounts")`` treats ``api`` as a network location
    and returns ``/ledger/accounts`` — a proxy-style path would then be routed
    as a *different* path than the one on the wire, and a guard that inspects
    ``parts.path`` would inspect the wrong string.  Origin-form targets (the
    only form this server is meant to receive) are therefore split on the first
    ``?`` by hand; absolute-form targets keep ``urlsplit``, which is what it is
    for.
    """

    if target.startswith("/"):
        path, _, query = target.partition("?")
        return path, query
    parts = urlsplit(target)
    return parts.path, parts.query


def make_handler(
    config: Config,
    static_root: StaticRoot | None = None,
    write_app: LedgerWriteApp | None = None,
    browser_auth: BrowserSessions | None = None,
    access_verifier: AccessVerifier | None = None,
) -> type[BaseHTTPRequestHandler]:
    class LedgerHandler(BaseHTTPRequestHandler):
        server_version = SERVER_VERSION
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def parse_request(self) -> bool:
            accepted = super().parse_request()
            if not accepted or access_verifier is None:
                return accepted
            # One additive gate before ANY route/method/static/redirect/DB read.
            # The literal-loopback BrowserSessions boundary stays unchanged.
            self.close_connection = True
            try:
                if self.request_version == 'HTTP/0.9':
                    self.request_version = self.protocol_version
                    raise ApiError('VALIDATION_ERROR', '請求格式錯誤')
                headers = self._access_headers()
                if not self.path.startswith('/') or self.path.startswith('//'):
                    raise ApiError('VALIDATION_ERROR', '請求格式錯誤')
                access_verifier.authenticate(
                    headers, unsafe=self.command not in ('GET', 'HEAD', 'OPTIONS')
                )
            except ApiError as exc:
                self._send_json(exc.status, exc.body(), extra_headers={'Connection': 'close'})
                return False
            return True

        def _access_headers(self) -> HeaderMap:
            # Reject duplicates before a Mapping can collapse them. Reject
            # folded/control-valued or malformed fields, not just JWT duplicates.
            names = set()
            if self.headers.defects:
                raise ApiError('VALIDATION_ERROR', '請求標頭格式錯誤')
            for name, value in self.headers.raw_items():
                lower = name.lower()
                if (lower in names or not name.isascii() or '_' in name
                        or any(ord(c) < 0x21 or ord(c) > 0x7e for c in name)
                        or any(ord(c) < 0x20 or ord(c) == 0x7f for c in value)):
                    raise ApiError('VALIDATION_ERROR', '不可重複或折疊驗證標頭')
                names.add(lower)
            return HeaderMap(dict(self.headers.items()))

        def do_GET(self) -> None:  # noqa: N802 - http.server naming
            self._handle_get()

        def do_POST(self) -> None:  # noqa: N802 - http.server naming
            self._handle_write()

        def do_PATCH(self) -> None:  # noqa: N802 - http.server naming
            self._handle_write()

        def do_DELETE(self) -> None:  # noqa: N802 - http.server naming
            self._handle_write()

        def setup(self) -> None:
            """Bound one socket read by ``LEDGER_REQUEST_TIMEOUT`` (§4.1).

            A slow or stalled client cannot pin an HTTP thread indefinitely; the
            timeout answers ``503 DB_BUSY`` from the write path and closes the
            connection on the read path, which is the contract's retryable
            answer (there is deliberately no 504).
            """

            super().setup()
            self.connection.settimeout(config.request_timeout)

        def __getattr__(self, name: str) -> Any:
            """Catch every method the class did not define.

            ``BaseHTTPRequestHandler`` looks up ``do_<COMMAND>`` and would send
            its stdlib 501 HTML page for anything else.  The contract requires
            every non-GET verb (including arbitrary tokens) to receive the same
            405 JSON envelope, so any ``do_*`` lookup resolves to the rejection
            handler.  ``__getattr__`` only runs when normal lookup fails.
            """

            if name.startswith("do_"):
                return self._method_not_allowed
            raise AttributeError(name)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Never log the raw request line: query strings may contain search
            # terms.  ``_log`` writes method, route and status only.
            return

        def _method_not_allowed(self) -> None:
            self.close_connection = True
            self._send_json(
                405,
                ApiError("METHOD_NOT_ALLOWED", "本 API 只支援 GET").body(),
                extra_headers={"Allow": "GET"},
            )

        def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:  # noqa: ARG002
            """Single exit for parser-level failures.

            ``BaseHTTPRequestHandler`` calls this for a request line/header/
            version that never reaches ``do_GET`` (414, 431, 400 malformed,
            505, ...) and the stdlib default writes an HTML page without
            ``Cache-Control``.  The contract's "all responses" rule and R4 §2
            P1-10 require the same JSON envelope and private, no-store headers
            as every other failure, so the stdlib body is replaced here.  The
            supplied ``message``/``explain`` may quote the raw request line, so
            they are never echoed.
            """

            error_code, text = PARSER_ERRORS.get(code, PARSER_ERROR_FALLBACK)
            payload = json_payload({"version": 1, "error": {"code": error_code, "message": text}})
            self.close_connection = True
            # ``parse_request`` can leave ``request_version`` at HTTP/0.9 (or
            # empty), and ``send_response_only`` would then omit the status
            # line entirely.  This is a real HTTP/1.1 reply, so pin it.
            self.request_version = self.protocol_version
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "private, no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                if error_code == "METHOD_NOT_ALLOWED":
                    self.send_header("Allow", "GET")
                self.end_headers()
                if getattr(self, "command", None) != "HEAD":
                    self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _handle_get(self) -> None:
            started = time.monotonic()
            status = 500
            log_target = "unmatched"
            try:
                if getattr(self, "request_version", "") == "HTTP/0.9":
                    # R5 §3 #7: a request line with no version token is
                    # HTTP/0.9.  ``send_response`` would emit no status line
                    # and ``send_header`` no Cache-Control, so the stdlib
                    # path leaked the body without the private, no-store
                    # protection.  Reject it before routing or reading data,
                    # pinning HTTP/1.1 so the 400 is a real HTTP reply.
                    log_target = "transport"
                    self.close_connection = True
                    self.request_version = self.protocol_version
                    self._send_json(
                        400, ApiError("VALIDATION_ERROR", "請求格式錯誤").body()
                    )
                    status = 400
                    return
                raw_path, raw_query = _split_request_target(self.path)
                if browser_auth is not None:
                    headers = self._browser_headers()
                    browser_auth.boundary(headers)
                    if raw_path in SESSION_PATHS:
                        response = browser_auth.dispatch('GET', raw_path, headers)
                        self._send_write_response(response)
                        status = response.status
                        return
                decision = classify(raw_path)
                if static_root is not None and raw_path == "/":
                    # LEDGER-STAGING: the bare listener root is a way in, not an
                    # endpoint.  Only deployed when the SPA is configured; the
                    # API-only service keeps its 404 contract at ``/``.
                    log_target = "root"
                    self._send_bytes(
                        302,
                        b"",
                        content_type="text/plain; charset=utf-8",
                        extra_headers={"Location": FINANCE_PREFIX + "/"},
                    )
                    status = 302
                    return
                if decision.refuse:
                    # The SPA fallback must never answer for an API path, and a
                    # prefix guard written against the raw string misses
                    # ``//``, ``%61pi`` and ``%2561pi``.  ``classify`` checks the
                    # raw and every bounded decoded form, and this branch only
                    # adds a refusal — delete it and the static resolver below
                    # still refuses traversal with its own rules.
                    log_target = "api-guard"
                    raise router_not_found()
                if static_root is not None and static_root.handles(raw_path):
                    # The SPA is served from the same origin as the API
                    # (FRONTEND-CONTRACT §0 F-2) but reads no database, so it
                    # stays outside the integrity gate.  Resolution receives the
                    # raw path: classification never opens a file.
                    log_target = "static"
                    result = static_root.resolve(raw_path)
                    self._send_static(result)
                    status = result.status
                    return
                if decision.ledger:
                    # R5 §2: a request must never receive a number derived from
                    # data outside the supported range.  The gate re-audits only
                    # when another connection committed since the cached run and
                    # raises the fixed INTERNAL_ERROR while the audit fails, so
                    # this covers unknown paths too.  The decision uses the
                    # classified path, so ``//api/ledger/...`` cannot skip it.
                    log_target = "integrity-gate"
                    self.server.database.run(self.server.integrity.check)  # type: ignore[attr-defined]
                    log_target = "unmatched"
                route, match, params = resolve(decision.collapsed, raw_query)
                log_target = route.name

                def query(connection: sqlite3.Connection) -> Any:
                    service = LedgerService(connection, now=config.now)  # type: ignore[arg-type]
                    result = route.handler(service, match, params)
                    if route.name == "export":
                        return _csv_for_rows(result, service)
                    return result

                result = self.server.database.run(query)  # type: ignore[attr-defined]
                if isinstance(result, CsvResult):
                    self._send_bytes(
                        200,
                        result.content.encode("utf-8"),
                        content_type="text/csv; charset=utf-8",
                        extra_headers={
                            "Content-Disposition": f'attachment; filename="{result.filename}"'
                        },
                    )
                else:
                    self._send_json(200, {"version": 1, "data": result})
                status = 200
            except ApiError as exc:
                status = exc.status
                self._send_json(status, exc.body())
            except (BrokenPipeError, ConnectionResetError):
                status = 499
            except sqlite3.OperationalError as exc:
                message = str(exc).casefold()
                if "locked" in message or "busy" in message:
                    status = 503
                    self._send_json(503, ApiError("DB_BUSY", "資料庫忙碌，請稍後重試").body())
                else:
                    status = 500
                    self._send_json(500, ApiError("INTERNAL_ERROR", "伺服器內部錯誤").body())
                    _log_internal(log_target, exc)
            except Exception as exc:  # noqa: BLE001 - one HTTP boundary
                status = 500
                self._send_json(500, ApiError("INTERNAL_ERROR", "伺服器內部錯誤").body())
                _log_internal(log_target, exc)
            finally:
                duration_ms = round((time.monotonic() - started) * 1000, 1)
                print(
                    f"{self.command} {log_target} {status} {duration_ms}ms",
                    file=sys.stderr,
                    flush=True,
                )

        def _handle_write(self) -> None:
            """Route one non-GET request through the C2a write app (§7.4).

            The write app owns every gate (enabled state, credentials, body
            limit, routing, validation); this method owns only the transport:
            the socket read, the JSON reply and the fixed log line.  It also
            closes the connection after every write, so a body declared shorter
            than it really is cannot desynchronise the next request on a
            keep-alive connection.
            """

            started = time.monotonic()
            status = 500
            log_target = "write"
            try:
                if write_app is None:
                    # Staging (LEDGER_WRITE_ENABLED unset/0): the pre-C2b answer,
                    # byte for byte -- 405 with ``Allow: GET``.
                    self._method_not_allowed()
                    status = 405
                    return
                self.close_connection = True
                raw_path, _query = _split_request_target(self.path)
                headers = HeaderMap(
                    {str(key): str(value) for key, value in self.headers.items()}
                )
                if browser_auth is not None:
                    headers = self._browser_headers()
                    browser_auth.boundary(headers)
                declared = self.headers.get("Content-Length")

                def read_body(_limit: int) -> bytes:
                    if declared is None:
                        return b""
                    text = declared.strip()
                    if not text.isascii() or not text.isdigit():
                        return b""  # the router refuses this before reading
                    try:
                        return self.rfile.read(int(text))
                    except TimeoutError as exc:
                        # §4.1: a timed-out read is retryable ``503 DB_BUSY``.
                        raise ApiError("DB_BUSY", "資料庫忙碌，請稍後重試") from exc

                if browser_auth is not None and raw_path in SESSION_PATHS:
                    response = browser_auth.dispatch(self.command, raw_path, headers, read_body)
                else:
                    response = write_app.dispatch(self.command, raw_path, headers, read_body=read_body)
                status = response.status
                self._send_write_response(response)
            except ApiError as exc:
                status = exc.status
                self._send_json(status, exc.body(), extra_headers={'Connection': 'close'})
            except (BrokenPipeError, ConnectionResetError):
                status = 499
            except Exception as exc:  # noqa: BLE001 - one HTTP boundary
                status = 500
                try:
                    self._send_json(500, ApiError('INTERNAL_ERROR', '伺服器內部錯誤').body(), extra_headers={'Connection': 'close'})
                except (BrokenPipeError, ConnectionResetError):
                    status = 499
                _log_internal(log_target, exc)
            finally:
                duration_ms = round((time.monotonic() - started) * 1000, 1)
                print(f'{self.command} {log_target} {status} {duration_ms}ms', file=sys.stderr, flush=True)

        def _browser_headers(self) -> HeaderMap:
            for name in ('Host', 'Origin', 'Cookie', 'Authorization', 'Content-Length', 'Content-Type', 'Sec-Fetch-Site', 'X-Ledger-CSRF'):
                if len(self.headers.get_all(name, [])) > 1:
                    raise ApiError('VALIDATION_ERROR', '不可重複驗證標頭')
            return HeaderMap(dict(self.headers.items()))

        def _send_write_response(self, response: WriteResponse) -> None:
            extras = {
                key: value
                for key, value in response.headers.items()
                if key.lower()
                not in {"content-type", "content-length", "cache-control", "x-content-type-options"}
            }
            extras["Connection"] = "close"
            self._send_bytes(
                response.status,
                response.payload,
                content_type=response.header("Content-Type")
                or "application/json; charset=utf-8",
                extra_headers=extras,
            )


        def _send_json(
            self,
            status: int,
            body: dict[str, Any],
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self._send_bytes(
                status,
                json_payload(body),
                content_type="application/json; charset=utf-8",
                extra_headers=extra_headers,
            )

        def _send_static(self, result: StaticResult) -> None:
            """Static responses carry the ``DEPLOY.md`` §1 cache policy, not no-store."""

            self._send_bytes(
                result.status,
                result.body,
                content_type=result.content_type,
                cache_control='private, no-store' if access_verifier is not None else result.cache_control,
                extra_headers=result.extra_headers or None,
            )

        def _send_bytes(
            self,
            status: int,
            payload: bytes,
            *,
            content_type: str,
            extra_headers: dict[str, str] | None = None,
            cache_control: str = "private, no-store",
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for key, value in extra_headers.items():
                    self.send_header(key, value)
            self.end_headers()
            if self.command == "HEAD":
                # RFC 9110: a HEAD response never carries a message body; the
                # Content-Length still describes the GET representation.
                return
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

    return LedgerHandler


def _log_internal(path: str, exc: BaseException) -> None:
    # Fixed, non-revealing diagnostics: route and exception type only.  The
    # exception message and traceback can contain row values (timestamp,
    # amount, note), which COMMON §3/§6 forbid in logs.
    print(
        f"ERROR {path} {type(exc).__name__}",
        file=sys.stderr,
        flush=True,
    )


def _close_database(database: Database) -> None:
    try:
        database.close()
    except Exception:  # noqa: BLE001 - shutdown must still close the socket
        pass


class LedgerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        database: Database,
        integrity_gate: IntegrityGate,
        write_database: WriteDatabase | None = None,
    ) -> None:
        self.database = database
        self.integrity = integrity_gate
        self.write_database = write_database
        super().__init__(address, handler)

    def server_close(self) -> None:
        # Order matters for the WAL.  The read-only connection is closed first:
        # while it is attached, the writer's close cannot checkpoint and delete
        # the ``-wal``/``-shm`` sidecars, and a read-only connection can never
        # remove them afterwards.  Closing the reader first lets the writer be
        # the last connection on the file, which checkpoints and unlinks both
        # -- the precondition ``open_rw``'s TARGET_SIDECAR_PRESENT check needs
        # for the next start (P2-C2b).
        #
        # With no writer (``LEDGER_WRITE_ENABLED=0``) the read-only connection
        # still creates an empty ``-wal`` plus ``-shm``, and a read-only
        # connection cannot unlink them; left behind they make the *next*
        # read-write start fail with TARGET_SIDECAR_PRESENT.  The cleanup is
        # therefore keyed on the database file, not on the writer's presence.
        target = (
            self.write_database.db_path
            if self.write_database is not None
            else self.database.db_path
        )
        try:
            _close_database(self.database)
            if self.write_database is not None:
                self.write_database.close()
        finally:
            super().server_close()
            _discard_empty_sidecars(target)


def _discard_empty_sidecars(db_path: str) -> None:
    """Remove the ``-wal``/``-shm`` a stopped sandbox leaves behind (P2-C2b).

    ``open_rw`` requires a target with no sidecars, so a stop that leaves an
    empty ``-wal`` behind makes the next start fail.  Only an **empty** WAL is
    removed: a non-empty one means the shutdown checkpoint could not run (some
    other connection is attached) and deleting it could drop committed pages,
    so those files are left for an operator to inspect.
    """

    wal = Path(f"{db_path}-wal")
    try:
        if not wal.exists() or wal.stat().st_size != 0:
            return
    except OSError:
        return
    for suffix in ("-wal", "-shm"):
        try:
            Path(f"{db_path}{suffix}").unlink(missing_ok=True)
        except OSError:
            return


def _startup_audit(connection: sqlite3.Connection) -> integrity.Report:
    """R5 §2: the audit runs once, before the socket exists."""

    return integrity.audit(connection)


def _write_clock(config: Config):
    """The write app's clock: a fixed ``Config.now`` in tests, the real one here."""

    fixed = config.now
    if isinstance(fixed, datetime):
        return lambda: fixed
    return None


def _open_write_database(config: Config) -> WriteDatabase | None:
    """Open the sandbox's one read-write connection, fail closed (§4.1/§4.3.1).

    ``open_rw`` is the only write entry point this package may use, and it is
    always called with the configured allow-list; a path outside it refuses at
    startup instead of producing a service that answers 500 per request.
    """

    if not config.writes.enabled:
        return None
    try:
        return WriteDatabase(config.db_path, config.writes)
    except core_db.WritePathNotAllowed as exc:
        raise ConfigError(
            "WRITE_PATH_NOT_ALLOWED", f"寫入連線不在 LEDGER_WRITE_ALLOW_ROOTS 之內：{exc}", exit_code=2
        ) from exc
    except core_db.ProductionPathRefused as exc:
        raise ConfigError(
            "PRODUCTION_PATH_REFUSED", f"寫入連線拒絕正式資料庫：{exc}", exit_code=2
        ) from exc
    except core_db.DatabaseOpenError as exc:
        raise ConfigError("DB_OPEN_ERROR", f"無法開啟寫入連線：{exc}", exit_code=3) from exc


def create_server(config: Config, *, access_verifier: AccessVerifier | None = None) -> LedgerHTTPServer:
    check_access_configuration(config)
    if config.access.enabled:
        try:
            if access_verifier is None:
                access_verifier = AccessVerifier(config.access)
            if not isinstance(access_verifier, AccessVerifier) or access_verifier.settings != config.access:
                raise ConfigError('ACCESS_CONFIG_INVALID', 'Access 驗證器設定不符', exit_code=2)
            # No DB connection or HTTP socket exists until trust is available.
            access_verifier.prime()
        except (ImportError, TrustUnavailable):
            raise ConfigError('ACCESS_TRUST_UNAVAILABLE', 'Access 驗證依賴或信任金鑰不可用', exit_code=2) from None
    elif access_verifier is not None:
        raise ConfigError('ACCESS_CONFIG_INVALID', '驗證器需明確啟用 Access 模式', exit_code=2)
    if config.browser.enabled and (not config.writes.enabled or not config.writes.has_credential or config.browser.credential_digest == config.writes.token_sha256):
        raise ConfigError('CONFIG_ERROR', '瀏覽器登入需獨立憑證與可寫沙盒', exit_code=2)
    browser_auth = BrowserSessions(config.browser) if config.browser.enabled else None
    # The write connection is opened first and alone: both connections are
    # created sequentially in this thread before the socket exists, so the
    # process-wide fd identity check in ``finance_core.db`` never compares two
    # overlapping opens.
    write_database = _open_write_database(config)
    try:
        try:
            database = Database(config.db_path)
        except core_db.ProductionPathRefused as exc:
            raise ConfigError("PRODUCTION_PATH_REFUSED", f"無法開啟資料庫：{exc}") from exc
        except core_db.DatabaseOpenError as exc:
            raise ConfigError("DB_OPEN_ERROR", f"無法開啟資料庫：{exc}") from exc
        try:
            database.run(check_schema_version)
            report = database.run(_startup_audit)
        except BaseException:
            _close_database(database)
            raise
        if not report.ok:
            # Only rule ids and counts leave this process (R5 §2): the message
            # never carries a row id, amount, merchant or any other stored value.
            _close_database(database)
            raise ConfigError("INTEGRITY_AUDIT_FAILED", report.failure_line(), exit_code=2)
        gate = IntegrityGate()
        # The startup report is the first cache entry, so the first request does
        # not repeat the audit; a later data_version change still triggers a
        # fresh run.
        gate.seed(report)
        static_root: StaticRoot | None = None
        if config.static_dir is not None:
            try:
                static_root = StaticRoot.open(config.static_dir)
            except StaticDirError as exc:
                _close_database(database)
                raise ConfigError("STATIC_DIR_INVALID", str(exc), exit_code=2) from exc
        write_app: LedgerWriteApp | None = None
        if write_database is not None:
            write_app = LedgerWriteApp(
                write_database.run, config.writes, now=_write_clock(config),
                session_authenticate=browser_auth.authenticate if browser_auth else None,
                access_authenticate=(lambda headers: access_verifier.authenticate(headers, unsafe=True)) if access_verifier else None,
            )
        handler = make_handler(config, static_root, write_app, browser_auth, access_verifier)
        try:
            server = LedgerHTTPServer(
                ("127.0.0.1", config.port),
                handler,
                database,
                gate,
                write_database=write_database,
            )
            if browser_auth is not None:
                browser_auth.port = server.server_address[1]
            return server
        except BaseException:
            _close_database(database)
            raise
    except BaseException:
        if write_database is not None:
            write_database.close()
        raise


def _raise_keyboard_interrupt(_signum: int, _frame: Any) -> None:
    """Turn a stop signal into the normal shutdown path (§4.1 store hygiene)."""

    raise KeyboardInterrupt


def _install_stop_handler() -> None:
    """SIGTERM/SIGINT must reach ``serve``'s ``finally``, not kill the process.

    ``systemd stop`` sends SIGTERM.  Without a handler the interpreter dies
    immediately, ``server_close()`` never runs, and the read-write connection
    is never closed -- SQLite then leaves ``-wal``/``-shm`` next to the
    database, which ``open_rw``'s ``TARGET_SIDECAR_PRESENT`` check refuses on
    the next start.  Converting the signal into ``KeyboardInterrupt`` keeps
    both connections closing in order, which checkpoints the WAL away.
    """

    if threading.current_thread() is not threading.main_thread():
        return
    for name in ("SIGTERM", "SIGINT"):
        number = getattr(signal, name, None)
        if number is not None:
            signal.signal(number, _raise_keyboard_interrupt)


def serve(config: Config) -> int:
    _install_stop_handler()
    server = create_server(config)
    host, port = server.server_address[:2]
    mode = "read-write" if config.writes.enabled else "read-only"
    print(f"ledger-api listening on http://{host}:{port} ({mode})", flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    del argv
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"ledger-api: {exc}", file=sys.stderr)
        return exc.exit_code
    try:
        return serve(config)
    except ConfigError as exc:
        print(f"ledger-api: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"ledger-api: 無法啟動伺服器：{exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
