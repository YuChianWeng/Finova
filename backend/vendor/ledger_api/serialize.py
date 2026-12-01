"""Row -> FRONTEND-CONTRACT JSON serialisers."""

from __future__ import annotations

import sqlite3
from typing import Any

from .meta import Metadata
from .money import exact_minor, format_amount, format_minor, format_real
from .timeutil import DateFormatError, combine_snapshot, normalize_date, normalize_datetime

TRANSFER_TYPES = ("transfer", "credit_card_payment")
NULL_CATEGORY_TYPES = ("transfer", "credit_card_payment", "adjustment")


class MappingRow:
    """A tiny ``sqlite3.Row`` look-alike for JSON rows (trash)."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def keys(self) -> list[str]:
        return list(self._data.keys())

    def __getitem__(self, key: str) -> Any:
        return self._data.get(key)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)



def money(amount: str, currency: str) -> dict[str, str]:
    return {"amount": amount, "currency": currency}


def money_minor(minor: int | None, currency: str, meta: Metadata) -> dict[str, str]:
    return money(format_minor(minor, meta.exponent(currency)), currency)


def money_real(value: float | int | str | None, currency: str, meta: Metadata) -> dict[str, str] | None:
    rendered = format_real(value, meta.exponent(currency))
    if rendered is None:
        return None
    return money(rendered, currency)


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text != "" else None


def _magnitude(value: Any) -> Any:
    """Absolute value of a stored amount, keeping a decimal ``str`` intact.

    A live row hands this serialiser a REAL (``float``); ``transactions_trash``
    stores the same columns as the writer's canonical decimal ``str``
    (``finance_core.write._record``).  ``format_amount``/``exact_minor`` accept
    that string through ``Decimal(str(value))``, but the display fallback here
    only has to drop the sign -- calling ``abs()`` on the string raised
    ``TypeError`` and made ``GET /api/ledger/trash`` a 500 for every non-empty
    trash.
    """

    if isinstance(value, str):
        text = value.strip()
        return text[1:] if text.startswith("-") else text
    return abs(value)


def category_ref(meta: Metadata, key: str | None) -> dict[str, Any] | None:
    if not key:
        return None
    info = meta.categories.get(key)
    if info is None:
        return None
    return {"category_key": info.key, "name": info.name, "icon": info.icon}


def serialize_category(meta: Metadata, key: str | None, tx_type: str) -> dict[str, Any] | None:
    if not key or tx_type in NULL_CATEGORY_TYPES:
        return None
    info = meta.categories.get(key)
    if info is None:
        return None
    if info.parent_key and info.parent_key in meta.categories:
        main = category_ref(meta, info.parent_key)
        sub = category_ref(meta, info.key)
    else:
        main = category_ref(meta, info.key)
        sub = None
    if main is None:
        return None
    return {"main": main, "sub": sub}


def _safe_datetime(value: Any, fallback: str | None = None) -> str:
    return normalize_datetime(value, fallback=fallback)


def serialize_transaction(
    row: Any,
    meta: Metadata,
    *,
    tags: list[dict[str, str]] | None = None,
    counterpart: sqlite3.Row | None = None,
    fee: sqlite3.Row | None = None,
    balance_after: dict[str, str] | None = None,
) -> dict[str, Any]:
    keys = row.keys()
    tx_type = str(row["transaction_type"])
    currency = str(row["currency"])
    exponent = meta.exponent(currency)

    amount_minor = row["amount_minor"] if "amount_minor" in keys else None
    raw_amount = row["amount"] if "amount" in keys else None
    # R4 §2 P1-4: one exact fallback for the display value.  A NULL minor is
    # derived from the stored REAL with the row's own exponent; when that is
    # not an exact minor amount the exact stored decimal is shown.
    amount_value = format_amount(
        abs(int(amount_minor)) if amount_minor is not None else None,
        _magnitude(raw_amount) if raw_amount is not None else None,
        exponent,
    )

    signed = row["signed_amount_minor"] if "signed_amount_minor" in keys else None
    raw_signed = row["signed_amount"] if "signed_amount" in keys else None
    signed_value = exact_minor(signed, raw_signed, exponent)
    if signed_value is not None:
        direction = "out" if signed_value < 0 else "in"
    else:
        direction = "out" if format_amount(signed, raw_signed, exponent).startswith("-") else "in"

    account_key = str(row["account_key"])
    account_info = meta.accounts.get(account_key)
    account = {
        "account_key": account_key,
        "name": account_info.name if account_info else account_key,
        "group": account_info.group if account_info else "other",
    }

    occurred_at = _safe_datetime(row["timestamp"])
    try:
        date_value = normalize_date(row["date"], fallback=occurred_at[:10])
    except DateFormatError:
        date_value = occurred_at[:10]

    transfer = None
    group_id = row["transfer_group_id"] if "transfer_group_id" in keys else None
    if tx_type in TRANSFER_TYPES and group_id and counterpart is not None:
        counterpart_currency = str(counterpart["currency"])
        counterpart_info = meta.accounts.get(str(counterpart["account_key"]))
        counterpart_amount = counterpart["amount_minor"]
        amount_string = format_amount(
            abs(int(counterpart_amount)) if counterpart_amount is not None else None,
            abs(counterpart["amount"]) if counterpart["amount"] is not None else None,
            meta.exponent(counterpart_currency),
        )
        leg = row["transfer_leg"] if "transfer_leg" in keys else None
        transfer = {
            "group_id": str(group_id),
            "leg": str(leg or direction),
            "counterpart": {
                "transaction_id": int(counterpart["id"]),
                "account_key": str(counterpart["account_key"]),
                "account_name": counterpart_info.name if counterpart_info else str(counterpart["account_key"]),
                "amount": money(amount_string, counterpart_currency),
            },
            "fee": money(
                format_amount(
                    fee["amount_minor"] if fee["amount_minor"] is not None else None,
                    fee["amount"] if fee["amount"] is not None else None,
                    meta.exponent(str(fee["currency"])),
                ),
                str(fee["currency"]),
            )
            if fee is not None
            else None,
        }

    version = row["version"] if "version" in keys and row["version"] is not None else 1

    return {
        "id": int(row["id"]),
        "version": int(version),
        "type": tx_type,
        "direction": direction,
        "amount": money(amount_value, currency),
        "occurred_at": occurred_at,
        "date": date_value,
        "account": account,
        "category": serialize_category(meta, row["category_key"], tx_type),
        "merchant": _optional_text(row["merchant"]),
        "note": _optional_text(row["note"]),
        "tags": tags or [],
        "project": (
            {"project_id": str(row["project_id"]), "name": str(row["project_name"])}
            if "project_id" in keys
            and row["project_id"]
            and "project_name" in keys
            and row["project_name"] is not None
            else None
        ),
        "source": _source(row["source"]),
        "transfer": transfer,
        "recurring_rule_id": (
            str(row["recurring_rule_id"])
            if "recurring_rule_id" in keys and row["recurring_rule_id"] is not None
            else None
        ),
        "balance_after": balance_after,
        "created_at": _safe_datetime(row["created_at"], fallback=occurred_at),
        "updated_at": _safe_datetime(row["updated_at"], fallback=occurred_at),
    }


def _source(raw: Any) -> str:
    from .meta import source_enum

    return source_enum(raw)


def latest_snapshot(meta: Metadata, row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    currency = str(row["currency"])
    try:
        as_of = combine_snapshot(row["snapshot_date"], row["snapshot_time"])
    except DateFormatError:
        as_of = normalize_datetime(str(row["snapshot_date"]))
    amount = money_real(row["balance"], currency, meta)
    if amount is None:
        # A non-finite REAL has no Money form; the snapshot is unusable rather
        # than a fabricated 0 (review t_c69a35ec P1-5).
        return None
    return {"amount": amount, "as_of": as_of}


def tag_list(rows: list[sqlite3.Row]) -> list[dict[str, str]]:
    return [{"tag_id": str(row["tag_id"]), "name": str(row["name"])} for row in rows]
