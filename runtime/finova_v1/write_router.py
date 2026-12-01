"""Only D auth wire primitives; no v2 router is shipped here."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterator, Mapping
from .errors import json_payload

CACHE_CONTROL = "private, no-store"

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
