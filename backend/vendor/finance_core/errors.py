"""Write-path error codes for the core layer.

The codes deliberately reuse the frozen ``FRONTEND-CONTRACT`` vocabulary that
already exists in :data:`ledger_api.errors.HTTP_STATUS`, so the transport layer
does not have to translate names.  Two entries are *not* API codes:

``INVARIANT_VIOLATION``
    The candidate row -- or the database it would join -- falls outside I1-I6
    (appendix C §8.3).  Per §11.2 this never reaches the client as its own
    code: the HTTP layer answers ``400 VALIDATION_ERROR`` with
    ``details.rule`` and writes ``INTEGRITY_VIOLATION`` to the server log.
    :data:`API_CODES` is the one mapping that makes that translation explicit,
    so the core-only code cannot leak into an envelope by accident.
``DB_BUSY``
    ``busy_timeout`` expired while acquiring the write lock (contract §11.1:
    P2 must use ``DB_BUSY``/503 rather than the retired
    ``WRITE_SERVICE_UNAVAILABLE``).

:class:`WriteError` carries only the code, a message and optional
``details`` (``{field: [message, ...]}``, the same shape
:class:`ledger_api.errors.ApiError` takes) plus ``current`` -- the latest row
for the two optimistic-lock refusals (``VERSION_CONFLICT`` /
``RESTORE_CONFLICT``, ``FRONTEND-CONTRACT`` §1.1).  It builds no envelope:
appendix C §11.3 requires the single ``_send_json`` implementation to stay the
only place that serialises one.
"""

from __future__ import annotations

from typing import Mapping

VALIDATION_ERROR = "VALIDATION_ERROR"
UNKNOWN_ACCOUNT = "UNKNOWN_ACCOUNT"
UNKNOWN_CATEGORY = "UNKNOWN_CATEGORY"
UNKNOWN_PROJECT = "UNKNOWN_PROJECT"
CATEGORY_KIND_MISMATCH = "CATEGORY_KIND_MISMATCH"
AMOUNT_PRECISION = "AMOUNT_PRECISION"
AMOUNT_NOT_POSITIVE = "AMOUNT_NOT_POSITIVE"
TRANSFER_SAME_ACCOUNT = "TRANSFER_SAME_ACCOUNT"
CARD_PAYMENT_TARGET_NOT_CARD = "CARD_PAYMENT_TARGET_NOT_CARD"
ACCOUNT_INACTIVE = "ACCOUNT_INACTIVE"
IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
VERSION_CONFLICT = "VERSION_CONFLICT"
RESTORE_CONFLICT = "RESTORE_CONFLICT"
NOT_FOUND = "NOT_FOUND"
INVARIANT_VIOLATION = "INVARIANT_VIOLATION"
DB_BUSY = "DB_BUSY"

#: The server-log code for :data:`INVARIANT_VIOLATION` (appendix C §11.2).
INTEGRITY_LOG_CODE = "INTEGRITY_VIOLATION"

#: Core-only code -> the contract code the API must answer with.  Every other
#: code is already a contract code, so it maps to itself.
API_CODES: dict[str, str] = {
    INVARIANT_VIOLATION: VALIDATION_ERROR,
}


def api_code(code: str) -> str:
    """The contract code a client may see for a core *code*."""

    return API_CODES.get(code, code)


class WriteError(Exception):
    """A refused write: stable ``code`` plus optional field-level details.

    ``current`` mirrors ``FRONTEND-CONTRACT`` §1.1: it is only set by the
    optimistic-lock paths, where the client has to see the *latest* row (never
    the values it asked for) so it can reload.  ``details`` stays the flat
    ``{field: [message, ...]}`` shape.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: Mapping[str, list[str]] | None = None,
        current: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details) if details is not None else None
        self.current = dict(current) if current is not None else None

    @property
    def api_code(self) -> str:
        """The code the HTTP layer must put in the envelope."""

        return api_code(self.code)

    def __str__(self) -> str:  # pragma: no cover - diagnostics only
        return f"{self.code}: {self.message}"
