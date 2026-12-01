"""Query-string parsing and validation with field-scoped error details."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence
from urllib.parse import parse_qs

from .errors import ApiError, validation_error
from .timeutil import DateFormatError, parse_iso_date, parse_iso_month


@dataclass(frozen=True)
class QueryParams:
    values: Mapping[str, tuple[str, ...]]

    @classmethod
    def parse(cls, query: str, allowed: Iterable[str]) -> "QueryParams":
        allowed_set = set(allowed)
        try:
            parsed = parse_qs(
                query,
                keep_blank_values=True,
                strict_parsing=False,
                encoding="utf-8",
                errors="strict",
            )
        except UnicodeDecodeError:
            # Percent escapes are bytes; the API's encoding policy is strict
            # UTF-8.  Do not echo the undecodable bytes back.
            raise ApiError(
                "VALIDATION_ERROR", "查詢字串必須是合法的 UTF-8 編碼"
            ) from None
        unknown = sorted(set(parsed) - allowed_set)
        if unknown:
            raise validation_error(
                {name: ["未知的參數"] for name in unknown},
                message="請求包含未知的參數",
            )
        return cls({name: tuple(values) for name, values in parsed.items()})

    def _raw(self, name: str) -> tuple[str, ...]:
        return self.values.get(name, ())

    def scalar(self, name: str, default: str | None = None) -> str | None:
        values = self._raw(name)
        if not values:
            return default
        distinct = {value for value in values}
        if len(distinct) > 1:
            raise validation_error({name: ["只能指定一次"]})
        return values[0]

    def csv(self, name: str) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for raw in self._raw(name):
            for part in raw.split(","):
                value = part.strip()
                if value and value not in seen:
                    seen.add(value)
                    result.append(value)
        return result

    def integer(
        self,
        name: str,
        *,
        default: int | None = None,
        minimum: int | None = None,
        maximum: int | None = None,
    ) -> int | None:
        raw = self.scalar(name)
        if raw is None or raw.strip() == "":
            return default
        try:
            value = int(raw)
        except ValueError as exc:
            raise validation_error({name: ["必須是整數"]}) from exc
        if minimum is not None and value < minimum:
            raise validation_error({name: [f"必須大於或等於 {minimum}"]})
        if maximum is not None and value > maximum:
            raise validation_error({name: [f"必須小於或等於 {maximum}"]})
        return value

    def enum(self, name: str, allowed: Sequence[str], default: str | None = None) -> str | None:
        raw = self.scalar(name)
        if raw is None or raw.strip() == "":
            return default
        value = raw.strip()
        if value not in allowed:
            raise validation_error({name: [f"必須是 {'、'.join(allowed)} 之一"]})
        return value

    def required(self, name: str) -> str:
        raw = self.scalar(name)
        if raw is None or raw.strip() == "":
            raise validation_error({name: ["此欄位為必填"]})
        return raw.strip()

    def date(self, name: str, *, required: bool = False, default: str | None = None) -> str | None:
        raw = self.required(name) if required else self.scalar(name)
        if raw is None or raw.strip() == "":
            return default
        try:
            return parse_iso_date(raw.strip(), field=name).isoformat()
        except DateFormatError as exc:
            raise validation_error({name: [str(exc)]}) from exc

    def month(self, name: str, *, required: bool = False, default: str | None = None) -> str | None:
        raw = self.required(name) if required else self.scalar(name)
        if raw is None or raw.strip() == "":
            return default
        try:
            year, month = parse_iso_month(raw.strip(), field=name)
        except DateFormatError as exc:
            raise validation_error({name: [str(exc)]}) from exc
        return f"{year:04d}-{month:02d}"


def ensure_range(from_date: str | None, to_date: str | None) -> None:
    if from_date and to_date and from_date > to_date:
        raise validation_error({"to": ["to 不可早於 from"]})


def require_enum_values(name: str, values: list[str], allowed: Sequence[str]) -> list[str]:
    bad = [value for value in values if value not in allowed]
    if bad:
        raise validation_error({name: [f"不支援的值：{'、'.join(bad)}"]})
    return values


def dedupe(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def validation(exception: ApiError) -> ApiError:  # small readability helper
    return exception
