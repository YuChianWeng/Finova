"""Opaque keyset-pagination cursors.

The payload is a small base64url JSON object.  It carries the sort key of the
last row plus a fingerprint of the filters, so a cursor cannot silently be
reused with a different query (which would skip or repeat rows).

Two key shapes exist behind the same cursor version:

``date``
    ``[timestamp_text, id]`` - unchanged.
``amount``
    ``[amount_face_text, id]`` where ``amount_face_text`` is the exact decimal
    face value the row displays (``Decimal(minor).scaleb(-exponent)`` rendered
    as a plain string).  The pre-repair shape ``[amount_minor, id]`` sorted and
    compared raw minor units, which is wrong across exponents, so those
    cursors are rejected explicitly instead of being reinterpreted.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from typing import Any

from .errors import validation_error

CURSOR_VERSION = 1

# Plain non-negative decimal, e.g. ``0``, ``2``, ``0.000001``.  Bounded so a
# crafted cursor cannot force an unbounded Decimal allocation.
AMOUNT_KEY_RE = re.compile(r"^\d{1,40}(?:\.\d{1,40})?$")

LEGACY_AMOUNT_KEY_MESSAGE = (
    "金額排序的 cursor 已改為精確十進位面額，舊版 cursor 已失效，請從第一頁重新查詢"
)


class CursorError(ValueError):
    pass


def filter_fingerprint(filters: dict[str, Any]) -> str:
    canonical = json.dumps(filters, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def encode_cursor(*, sort: str, order: str, key: list[Any], fingerprint: str) -> str:
    payload = {
        "v": CURSOR_VERSION,
        "sort": sort,
        "order": order,
        "key": key,
        "f": fingerprint,
    }
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(text: str) -> dict[str, Any]:
    try:
        padded = text + "=" * (-len(text) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CursorError("cursor 格式不正確") from exc
    if not isinstance(payload, dict):
        raise CursorError("cursor 格式不正確")
    if payload.get("v") != CURSOR_VERSION:
        raise CursorError("cursor 版本不支援")
    sort = payload.get("sort")
    if sort not in ("date", "amount") or payload.get("order") not in ("asc", "desc"):
        raise CursorError("cursor 排序資訊不正確")
    key = payload.get("key")
    if not isinstance(key, list) or len(key) != 2 or not isinstance(key[1], int):
        raise CursorError("cursor 鍵值不正確")
    if not isinstance(key[0], str):
        if sort == "amount":
            # Pre-repair amount cursors stored the raw minor integer here.
            raise CursorError(LEGACY_AMOUNT_KEY_MESSAGE)
        raise CursorError("cursor 鍵值不正確")
    if sort == "amount" and not AMOUNT_KEY_RE.match(key[0]):
        raise CursorError("cursor 鍵值不正確")
    if not isinstance(payload.get("f"), str):
        raise CursorError("cursor 缺少篩選指紋")
    return payload


def parse_cursor(text: str | None) -> dict[str, Any] | None:
    if text is None or text.strip() == "":
        return None
    try:
        return decode_cursor(text.strip())
    except CursorError as exc:
        raise validation_error({"cursor": [str(exc)]}) from exc
