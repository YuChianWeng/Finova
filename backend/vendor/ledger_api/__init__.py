"""HTTP API for the migrated ledger database.

The read side is intentionally small: the standard library's
``ThreadingHTTPServer`` plus a tiny hand-written router.  Every connection goes
through :func:`finance_core.db.open_readonly`, which opens SQLite with
``mode=ro`` and ``PRAGMA query_only=ON``.

The write side (P2-C2a) lives in :mod:`ledger_api.write_router` as an
in-process WSGI callable over :mod:`finance_core.write`; it is **not** mounted on
the transport by that card, so this service still answers every non-GET with
``405`` until P2-C2b wires it.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
