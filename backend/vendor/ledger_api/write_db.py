"""P2-C2b: the single read-write connection behind the sandbox write router.

The read station keeps its one long-lived ``open_readonly`` connection
(:class:`ledger_api.db.Database`); a sandbox with ``LEDGER_WRITE_ENABLED=1``
adds exactly one read-write connection, and it is opened through
``finance_core.db.open_rw(path, allow_roots=...)`` -- never a raw
``connect()`` on the ``sqlite3`` module and never with ``PRAGMA query_only=ON``.

Why a thread and not a lock around the HTTP handler: ``sqlite3`` connections
are bound to the thread that created them, and ``finance_core.db``'s
post-connect identity check inspects the process-wide ``/proc/self/fd`` table.
Opening the write connection in the main thread and using it from arbitrary
HTTP threads would trip ``check_same_thread``; opening one per request would
race the identity check against itself.  One connection owned by one worker
thread serialises every write the way the appendices require (a single
``BEGIN IMMEDIATE`` at a time) and keeps the fd check deterministic: both
connections are opened sequentially, before the socket exists.

The allow-list is not decorative: ``open_rw`` refuses a target outside
``LEDGER_WRITE_ALLOW_ROOTS`` (§4.3.1), and the startup guard in
:mod:`ledger_api.config` refuses to build :class:`WriteSettings` with an empty
list while writes are enabled, so a misconfigured sandbox cannot start.
"""

from __future__ import annotations

import queue
import sqlite3
import threading
from typing import Any, Callable, TypeVar

from finance_core import db as core_db

from .errors import ApiError
from .write_router import WriteSettings

T = TypeVar("T")

#: A write request may legitimately wait behind one other writer and an
#: integrity audit; 120 s is the same ceiling the read connection uses.
RUN_TIMEOUT_SECONDS = 120


class WriteDatabase:
    """One long-lived read-write connection, owned by one worker thread."""

    def __init__(self, db_path: str, settings: WriteSettings) -> None:
        if not settings.enabled:
            raise ValueError("WriteDatabase requires LEDGER_WRITE_ENABLED=1")
        if not settings.allow_roots:
            raise ValueError("WriteDatabase requires a non-empty allow_roots")
        self.db_path = db_path
        self.allow_roots = tuple(settings.allow_roots)
        self._queue: queue.Queue[
            tuple[Callable[[sqlite3.Connection], Any], dict[str, Any]] | None
        ] = queue.Queue()
        self._ready = threading.Event()
        self._start_error: BaseException | None = None
        self._thread = threading.Thread(target=self._serve, name="ledger-write-db", daemon=True)
        self._thread.start()
        self._ready.wait()
        if self._start_error is not None:
            error = self._start_error
            self._thread.join(timeout=5)
            raise error

    def _serve(self) -> None:
        try:
            connection = core_db.open_rw(self.db_path, allow_roots=self.allow_roots)
            connection.row_factory = sqlite3.Row
        except BaseException as exc:  # reported to the constructor
            self._start_error = exc
            self._ready.set()
            return
        self._ready.set()
        while True:
            task = self._queue.get()
            if task is None:
                # Checkpoint while this thread still owns the only writer: it
                # moves every committed page into the database file and
                # truncates the WAL to zero, which is what lets shutdown remove
                # the sidecars safely (open_rw refuses a leftover -wal on the
                # next start).  A busy checkpoint leaves a non-empty WAL and
                # shutdown keeps the files rather than risk losing data.
                try:
                    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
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
        if not done.wait(timeout=RUN_TIMEOUT_SECONDS):
            raise ApiError("DB_BUSY", "資料庫查詢逾時")
        if "error" in box:
            raise box["error"]
        return box["result"]

    def close(self) -> None:
        if self._thread.is_alive():
            self._queue.put(None)
            self._thread.join(timeout=10)
