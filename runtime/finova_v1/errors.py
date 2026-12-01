"""API error types and the FRONTEND-CONTRACT error envelope."""

from __future__ import annotations

import json
from typing import Any, Mapping

HTTP_STATUS: dict[str, int] = {
    "VALIDATION_ERROR": 400,
    "UNKNOWN_ACCOUNT": 400,
    "UNKNOWN_CATEGORY": 400,
    "UNKNOWN_PROJECT": 400,
    "CATEGORY_KIND_MISMATCH": 400,
    "AMOUNT_PRECISION": 400,
    "AMOUNT_NOT_POSITIVE": 400,
    "TRANSFER_SAME_ACCOUNT": 400,
    "CARD_PAYMENT_TARGET_NOT_CARD": 400,
    "ACCOUNT_INACTIVE": 400,
    "ACCOUNT_IN_USE": 400,
    "MERGE_INCOMPATIBLE": 409,
    "MERGE_CREATES_SELF_TRANSFER": 409,
    "CONFIRM_NAME_MISMATCH": 409,
    "IDEMPOTENCY_CONFLICT": 409,
    "VERSION_CONFLICT": 409,
    "RESTORE_CONFLICT": 409,
    "NOT_FOUND": 404,
    "AUTH_EXPIRED": 401,
    "FORBIDDEN": 403,
    "DB_BUSY": 503,
    "WRITE_SERVICE_UNAVAILABLE": 503,
    # Transport-level codes are not part of the contract's typed error list;
    # they only describe protocol problems a read-only client cannot trigger.
    "METHOD_NOT_ALLOWED": 405,
    "INTERNAL_ERROR": 500,
}


class ApiError(Exception):
    """An error that can be rendered as the contract's failure envelope."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        details: Mapping[str, list[str]] | None = None,
        current: Any | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = HTTP_STATUS.get(code, 400) if status is None else status
        self.details = dict(details) if details is not None else None
        self.current = current

    def body(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            error["details"] = self.details
        if self.current is not None:
            error["current"] = self.current
        return {"version": 1, "error": error}


#: The single ``NOT_FOUND`` message for an API path that does not exist.  The
#: router, the ``/finance/api`` guard and the SPA fallback all use it, so the
#: response body (and therefore its sha256) cannot drift between layers.
ROUTER_NOT_FOUND_MESSAGE = "找不到這個端點"


def router_not_found() -> ApiError:
    """The shared "no such API endpoint" error."""

    return ApiError("NOT_FOUND", ROUTER_NOT_FOUND_MESSAGE)


def json_payload(body: Mapping[str, Any]) -> bytes:
    """Serialise an envelope exactly the way every HTTP path does."""

    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def validation_error(details: Mapping[str, list[str]], message: str = "請求參數有誤") -> ApiError:
    return ApiError("VALIDATION_ERROR", message, details=details)
