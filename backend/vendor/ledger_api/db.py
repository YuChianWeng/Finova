"""The single SQLite entry point for the API.

Every connection is opened through :func:`finance_core.db.open_readonly`, which
uses a ``mode=ro`` URI and ``PRAGMA query_only=ON``.  The package deliberately
has no second SQLite entry point of its own.

``finance_core.db``'s identity check inspects the process-wide ``/proc/self/fd``
table between ``connect()`` and its first statement.  Overlapping opens in one
process can therefore see another connection's descriptors (or a reused fd
number) and raise a false ``PRODUCTION_PATH_REFUSED``/``DB_OPEN_ERROR``.  The
API opens exactly one read-only connection for its lifetime, in a dedicated
worker thread (:class:`Database`); all request handlers run on that connection
and that thread.  No second connection is created while serving, so the
process-global guard cannot race with itself, and responses stay deterministic.
A local single-user ledger does not need parallel SQLite readers.

:func:`connect` remains for short-lived callers/tests; it serialises the whole
connection lifetime with a process-wide lock for the same reason.
"""

from __future__ import annotations

import queue
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Callable, Iterator, TypeVar

from finance_core import db as core_db

from .errors import ApiError
from .money import DEFAULT_EXPONENTS, exact_minor
from .timeutil import instant_key

T = TypeVar("T")

# The guard below is process-global; hold this for the whole connection
# lifetime, not only for the ``open_readonly`` call.
_CONNECTION_LOCK = threading.RLock()


def register_functions(
    connection: sqlite3.Connection, exponents: dict[str, int] | None = None
) -> None:
    """Install the read-only SQL helpers every API connection needs.

    ``ledger_instant(text)`` returns a fixed-width UTC microsecond key or NULL
    for an uninterpretable timestamp.  It lets statement/balance SQL compare
    instants exactly (fractional seconds, offset shapes) instead of comparing
    stored text, without a float or Julian-day conversion.

    ``ledger_minor(minor, real, currency)`` is the SQL face of
    :func:`ledger_api.money.exact_minor`: the single exact Decimal fallback for
    a NULL ``*_minor``.  It returns NULL when the REAL cannot be represented as
    an integer number of minor units, so ``SUM``/comparisons exclude that row
    instead of adding a rounded value (review t_c69a35ec P1-4).  ``exponents``
    is the caller's currency table so SQL and Python never disagree; it is
    re-registered by :class:`ledger_api.service.LedgerService` once metadata is
    loaded.
    """

    resolved = dict(DEFAULT_EXPONENTS)
    if exponents:
        resolved.update({str(code): int(value) for code, value in exponents.items()})

    def ledger_minor(minor: object, real: object, currency: object) -> int | None:
        code = str(currency or "")
        exponent = resolved.get(code, resolved.get(code.upper(), 2))
        return exact_minor(minor if minor is None else int(minor), real, exponent)  # type: ignore[arg-type]

    connection.create_function("ledger_instant", 1, instant_key, deterministic=True)
    connection.create_function("ledger_minor", 3, ledger_minor, deterministic=True)


@contextmanager
def connect(db_path: str) -> Iterator[sqlite3.Connection]:
    with _CONNECTION_LOCK:
        try:
            connection = core_db.open_readonly(db_path)
        except core_db.ProductionPathRefused as exc:
            raise ApiError(
                "FORBIDDEN",
                "資料庫路徑受保護，API 無法開啟",
                details={"database": [str(exc)]},
            ) from exc
        except core_db.DatabaseOpenError as exc:
            raise ApiError("DB_BUSY", "資料庫目前無法開啟", details={"database": [str(exc)]}) from exc
        connection.row_factory = sqlite3.Row
        register_functions(connection)
        try:
            yield connection
        finally:
            connection.close()


class Database:
    """One long-lived read-only connection, owned by one worker thread.

    ``run(callback)`` executes *callback* on the owning thread and returns its
    result (or re-raises its exception in the caller).  The connection is never
    touched from an HTTP thread, so ``sqlite3``'s same-thread check is honoured
    without a second connection.
    """

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._queue: queue.Queue[tuple[Callable[[sqlite3.Connection], Any], dict[str, Any]] | None] = queue.Queue()
        self._ready = threading.Event()
        self._start_error: BaseException | None = None
        self._thread = threading.Thread(target=self._serve, name="ledger-db", daemon=True)
        self._thread.start()
        self._ready.wait()
        if self._start_error is not None:
            error = self._start_error
            self._thread.join(timeout=5)
            raise error

    def _serve(self) -> None:
        try:
            connection = core_db.open_readonly(self.db_path)
            connection.row_factory = sqlite3.Row
            register_functions(connection)
        except BaseException as exc:  # reported to the constructor
            self._start_error = exc
            self._ready.set()
            return
        self._ready.set()
        while True:
            task = self._queue.get()
            if task is None:
                connection.close()
                return
            callback, box = task
            try:
                box["result"] = callback(connection)
            except BaseException as exc:  # re-raised in the HTTP thread
                box["error"] = exc
            finally:
                box["done"].set()

    def run(self, callback: Callable[[sqlite3.Connection], T]) -> T:
        if not self._thread.is_alive():
            raise ApiError("DB_BUSY", "資料庫連線已關閉")
        box: dict[str, Any] = {"done": threading.Event()}
        self._queue.put((callback, box))
        done: threading.Event = box["done"]
        if not done.wait(timeout=120):
            raise ApiError("DB_BUSY", "資料庫查詢逾時")
        if "error" in box:
            raise box["error"]
        return box["result"]

    def close(self) -> None:
        if self._thread.is_alive():
            self._queue.put(None)
            self._thread.join(timeout=10)


def currency_exponents(connection: sqlite3.Connection) -> dict[str, int]:
    values = dict(DEFAULT_EXPONENTS)
    for row in connection.execute("SELECT code, minor_exponent FROM currencies"):
        values[str(row["code"])] = int(row["minor_exponent"])
    return values


def rows(connection: sqlite3.Connection, sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
    return list(connection.execute(sql, tuple(params)))


def one(connection: sqlite3.Connection, sql: str, params: tuple | list = ()) -> sqlite3.Row | None:
    return connection.execute(sql, tuple(params)).fetchone()
