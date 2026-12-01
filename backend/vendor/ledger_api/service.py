"""Read-only query service: every endpoint's data assembly lives here.

The service is instantiated once per request with a read-only connection and a
metadata snapshot.  SQL is always parameterised and only reads.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from .cursor import encode_cursor, filter_fingerprint, parse_cursor
from .db import connect, register_functions
from .errors import ApiError, validation_error
from .meta import (
    ACCOUNT_GROUP_ORDER,
    AccountInfo,
    Metadata,
    load_metadata,
    source_enum,
)
from .money import (
    amount_face_value,
    exact_minor,
    exponent_for,
    format_amount,
    format_decimal,
    format_face_value,
    format_minor,
    format_real,
    parse_positive_decimal,
    to_minor_exact,
)
from .params import QueryParams, ensure_range, require_enum_values
from .serialize import (
    MappingRow,
    latest_snapshot,
    money,
    money_minor,
    serialize_transaction,
    tag_list,
)
from .timeutil import (
    DateFormatError,
    TAIPEI,
    date_start_iso,
    days_in_month,
    instant_key,
    month_end,
    month_start,
    normalize_date,
    normalize_datetime,
    now_taipei,
    shift_month,
    week_start,
)

TRANSACTION_TYPES = (
    "expense",
    "income",
    "transfer",
    "credit_card_payment",
    "adjustment",
    "investment_settlement",
    "loan_interest_payment",
    "loan_principal_repayment",
)
SOURCE_ENUMS = ("web", "iphone_shortcut", "chat_bot", "moze_import", "auto", "other")
SORT_FIELDS = ("date", "amount")
ORDERS = ("asc", "desc")
GRANULARITIES = ("day", "week", "month")
PAGE_LIMIT_DEFAULT = 50
PAGE_LIMIT_MAX = 200

#: A history ``before``/``after`` object is ``Partial<Transaction>``: only these
#: keys may appear, and each present value must keep the full type of
#: ``Transaction`` (FRONTEND-CONTRACT §2.2).  Unknown keys are dropped.
HISTORY_FIELDS = frozenset(
    {
        "id",
        "version",
        "type",
        "direction",
        "amount",
        "occurred_at",
        "date",
        "account",
        "category",
        "merchant",
        "note",
        "tags",
        "project",
        "source",
        "transfer",
        "recurring_rule_id",
        "balance_after",
        "created_at",
        "updated_at",
    }
)
#: ``amount`` is the one field the contract always shows as Money; a stored
#: bare decimal is rebuilt with the historic (or current) currency.
HISTORY_ALIASES = {
    "timestamp": "occurred_at",
    "account_key": "account",
    "category_key": "category",
    "project_id": "project",
}
MONEY_TEXT_RE = re.compile(r"^-?(?:0|[1-9]\d*)(?:\.\d+)?$")
DATE_TEXT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _history_amount_text(value: Any, *, allow_negative: bool) -> str | None:
    """Plain decimal text for a stored JSON amount, or ``None``.

    No float arithmetic is performed: JSON numbers are read through their
    shortest round-tripping decimal form, strings through ``Decimal``.
    """

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        decimal = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            return None
        decimal = Decimal(str(value))
    elif isinstance(value, str):
        candidate = value.strip()
        if not candidate:
            return None
        try:
            decimal = Decimal(candidate)
        except InvalidOperation:
            return None
    else:
        return None
    if not decimal.is_finite():
        return None
    if not allow_negative and decimal < 0:
        return None
    text = format(decimal, "f")
    if not MONEY_TEXT_RE.match(text):
        return None
    if not allow_negative and text.startswith("-"):
        return None
    return text


def _history_money(
    value: Any,
    fallback_currency: str,
    *,
    allow_bare: bool,
    allow_negative: bool,
    outer_currency: str | None = None,
) -> dict[str, str] | None:
    """Contract ``Money`` for a history value, or ``None``.

    ``allow_bare`` accepts a stored decimal that has no currency of its own;
    the fallback is the snapshot's ``currency`` or, when absent, the
    transaction's current currency.  Other Money fields must already be an
    object so a bare number is never silently re-typed.

    ``outer_currency`` is the currency the enclosing snapshot claims.  When
    both sides name a currency and they disagree, the amount cannot be
    reconstructed reliably (R5 §3 #5), so it is omitted instead of guessing.
    """

    money_currency: str | None = None
    if isinstance(value, dict):
        if set(value) - {"amount", "currency"}:
            return None
        raw_currency = value.get("currency")
        if isinstance(raw_currency, str) and raw_currency.strip():
            money_currency = raw_currency.strip()
        raw_amount = value.get("amount")
    elif allow_bare:
        raw_amount = value
    else:
        return None
    if (
        outer_currency is not None
        and money_currency is not None
        and outer_currency != money_currency
    ):
        return None
    currency = money_currency or outer_currency or fallback_currency
    amount = _history_amount_text(raw_amount, allow_negative=allow_negative)
    if amount is None:
        return None
    return {"amount": amount, "currency": currency}


def _history_datetime(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return normalize_datetime(value)
    except (DateFormatError, ValueError):
        return None


def _history_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not DATE_TEXT_RE.match(text):
        return None
    try:
        date.fromisoformat(text)
    except ValueError:
        return None
    return text


def _category_ref_value(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or set(value) != {"category_key", "name", "icon"}:
        return None
    key = value.get("category_key")
    name = value.get("name")
    icon = value.get("icon")
    if not isinstance(key, str) or not key or not isinstance(name, str):
        return None
    if icon is not None and not isinstance(icon, str):
        return None
    return {"category_key": key, "name": name, "icon": icon}


def _category_ref_from_meta(info: Any) -> dict[str, Any]:
    return {"category_key": info.key, "name": info.name, "icon": info.icon}


def _history_category(meta: Metadata, value: Any) -> dict[str, Any] | None:
    """Contract ``{main, sub}`` for a stored category value."""

    key: str | None = None
    if isinstance(value, str):
        key = value
    elif isinstance(value, dict):
        if "main" in value or "sub" in value:
            if set(value) != {"main", "sub"}:
                return None
            main = _category_ref_value(value.get("main"))
            if main is None:
                return None
            sub_raw = value.get("sub")
            if sub_raw is None:
                return {"main": main, "sub": None}
            sub = _category_ref_value(sub_raw)
            if sub is None:
                return None
            return {"main": main, "sub": sub}
        raw_key = value.get("category_key")
        if isinstance(raw_key, str):
            key = raw_key
    if not key:
        return None
    info = meta.categories.get(key)
    if info is None:
        return None
    main_key = meta.main_key(key)
    if main_key is None or main_key not in meta.categories:
        return None
    if info.parent_key and info.parent_key == main_key:
        return {
            "main": _category_ref_from_meta(meta.categories[main_key]),
            "sub": _category_ref_from_meta(info),
        }
    return {"main": _category_ref_from_meta(info), "sub": None}


def _history_account(meta: Metadata, value: Any) -> dict[str, Any] | None:
    if isinstance(value, str):
        info = meta.accounts.get(value)
        if info is None:
            return None
        return {"account_key": value, "name": info.name, "group": info.group}
    if not isinstance(value, dict) or set(value) != {"account_key", "name", "group"}:
        return None
    key = value.get("account_key")
    name = value.get("name")
    group = value.get("group")
    if not isinstance(key, str) or not key or not isinstance(name, str):
        return None
    if group not in ACCOUNT_GROUP_ORDER:
        return None
    return {"account_key": key, "name": name, "group": group}


def _history_tags(value: Any) -> list[dict[str, str]] | None:
    if not isinstance(value, list):
        return None
    result: list[dict[str, str]] = []
    for entry in value:
        if not isinstance(entry, dict) or set(entry) != {"tag_id", "name"}:
            return None
        tag_id = entry.get("tag_id")
        name = entry.get("name")
        if not isinstance(tag_id, str) or not isinstance(name, str):
            return None
        result.append({"tag_id": tag_id, "name": name})
    return result


def _history_transfer(value: Any, fallback_currency: str) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    if set(value) != {"group_id", "leg", "counterpart", "fee"}:
        return None
    group_id = value.get("group_id")
    leg = value.get("leg")
    if not isinstance(group_id, str) or not group_id or leg not in ("out", "in"):
        return None
    counterpart = value.get("counterpart")
    if not isinstance(counterpart, dict) or set(counterpart) != {
        "transaction_id",
        "account_key",
        "account_name",
        "amount",
    }:
        return None
    transaction_id = counterpart.get("transaction_id")
    account_key = counterpart.get("account_key")
    account_name = counterpart.get("account_name")
    if isinstance(transaction_id, bool) or not isinstance(transaction_id, int):
        return None
    if not isinstance(account_key, str) or not isinstance(account_name, str):
        return None
    amount = _history_money(
        counterpart.get("amount"), fallback_currency, allow_bare=False, allow_negative=False
    )
    if amount is None:
        return None
    fee = None
    if value.get("fee") is not None:
        fee = _history_money(
            value.get("fee"), fallback_currency, allow_bare=False, allow_negative=True
        )
        if fee is None:
            return None
    return {
        "group_id": group_id,
        "leg": leg,
        "counterpart": {
            "transaction_id": transaction_id,
            "account_key": account_key,
            "account_name": account_name,
            "amount": amount,
        },
        "fee": fee,
    }
CURRENCY_RE = re.compile(r"^[A-Za-z0-9]{2,12}$")

# SQLite binds integers as signed 64-bit values.  ``min`` / ``max`` are user
# input, so an out-of-range Decimal must be a 400 at this boundary instead of
# an OverflowError inside the query.
SQLITE_INT_MIN = -(2**63)
SQLITE_INT_MAX = 2**63 - 1


def _sqlite_minor(value: Decimal, exponent: int, *, lower: bool, field: str) -> int:
    minor = to_minor_exact(value, exponent, lower=lower)
    if not SQLITE_INT_MIN <= minor <= SQLITE_INT_MAX:
        raise validation_error({field: ["金額超出可查詢範圍"]})
    return minor

EXPENSE_TYPES = ("expense", "loan_interest_payment")

TRANSACTION_SELECT = """
SELECT t.*,
       a.display_name AS account_name,
       a.account_group AS account_group,
       c.display_name AS category_name,
       c.parent_category AS category_parent,
       c.icon AS category_icon,
       p.name AS project_name
FROM transactions t
LEFT JOIN accounts a ON a.account_key = t.account_key
LEFT JOIN categories c ON c.category_key = t.category_key
LEFT JOIN projects p ON p.project_id = t.project_id
"""


@dataclass
class TransactionQuery:
    where_sql: str
    where_params: list[Any]
    filter_where_sql: str
    filter_params: list[Any]
    sort: str
    order: str
    limit: int
    cursor: dict[str, Any] | None
    fingerprint: str
    selected_accounts: list[str]


class LedgerService:
    def __init__(self, connection: sqlite3.Connection, *, now: datetime | None = None) -> None:
        self.conn = connection
        self.meta: Metadata = load_metadata(connection, now=now)
        # R4 §2 P1-4: SQL and Python must resolve a NULL ``*_minor`` with the
        # same currency exponents.  ``currencies`` is authoritative, so the
        # connection's ``ledger_minor`` helper is bound to the loaded table
        # instead of the built-in defaults.
        register_functions(connection, self.meta.exponents)
        self.now = self.meta.now
        # One canonical text clock per request: SQL comparisons against stored
        # timestamps must use exactly the same instant as every other field.
        self.now_text = normalize_datetime(self.now.isoformat())
        # The same instant as a fixed-width UTC microsecond key, so statement
        # and balance SQL never compares timestamps as raw text (fractional
        # seconds and mixed offsets would otherwise mis-order).
        self.now_instant = instant_key(self.now_text)
        assert self.now_instant is not None

    # ------------------------------------------------------------------
    # transactions
    # ------------------------------------------------------------------
    def _validate_accounts(self, keys: list[str]) -> None:
        missing = [key for key in keys if key not in self.meta.accounts]
        if missing:
            raise ApiError(
                "UNKNOWN_ACCOUNT",
                "帳戶不存在",
                details={"accounts": [f"未知的帳戶：{key}" for key in missing]},
            )

    def _validate_categories(self, keys: list[str]) -> None:
        missing = [key for key in keys if key not in self.meta.categories]
        if missing:
            raise ApiError(
                "UNKNOWN_CATEGORY",
                "分類不存在",
                details={"categories": [f"未知的分類：{key}" for key in missing]},
            )

    def _validate_projects(self, keys: list[str]) -> None:
        if not keys:
            return
        placeholders = ",".join("?" for _ in keys)
        existing = {
            str(row[0])
            for row in self.conn.execute(
                f"SELECT project_id FROM projects WHERE project_id IN ({placeholders})", tuple(keys)
            )
        }
        missing = [key for key in keys if key not in existing]
        if missing:
            raise ApiError(
                "UNKNOWN_PROJECT",
                "專案不存在",
                details={"projects": [f"未知的專案：{key}" for key in missing]},
            )

    def _validate_tags(self, keys: list[str]) -> None:
        if not keys:
            return
        placeholders = ",".join("?" for _ in keys)
        existing = {
            str(row[0])
            for row in self.conn.execute(
                f"SELECT tag_id FROM tags WHERE tag_id IN ({placeholders})", tuple(keys)
            )
        }
        missing = [key for key in keys if key not in existing]
        if missing:
            raise validation_error({"tags": [f"未知的標籤：{key}" for key in missing]})

    def _amount_clause(
        self, minimum: Decimal | None, maximum: Decimal | None, currency: str | None
    ) -> tuple[str, list[Any]]:
        if minimum is None and maximum is None:
            return "", []
        codes = (
            [currency]
            if currency
            else [str(row[0]) for row in self.conn.execute("SELECT DISTINCT currency FROM transactions")]
        )
        clauses: list[str] = []
        args: list[Any] = []
        for code in codes:
            exponent = self.meta.exponent(code)
            parts = ["t.currency = ?"]
            values: list[Any] = [code]
            if minimum is not None:
                parts.append("ledger_minor(t.amount_minor, t.amount, t.currency) >= ?")
                values.append(_sqlite_minor(minimum, exponent, lower=True, field="min"))
            if maximum is not None:
                parts.append("ledger_minor(t.amount_minor, t.amount, t.currency) <= ?")
                values.append(_sqlite_minor(maximum, exponent, lower=False, field="max"))
            clauses.append("(" + " AND ".join(parts) + ")")
            args.extend(values)
        if not clauses:
            return "0", []
        return "(" + " OR ".join(clauses) + ")", args

    def _source_clause(self, requested: list[str]) -> tuple[str, list[Any]]:
        if not requested:
            return "", []
        distinct_raw = [
            str(row[0]) for row in self.conn.execute("SELECT DISTINCT source FROM transactions")
        ]
        raw_values = [raw for raw in distinct_raw if source_enum(raw) in requested]
        if not raw_values:
            return "0", []
        placeholders = ",".join("?" for _ in raw_values)
        return f"t.source IN ({placeholders})", raw_values

    def _build_transaction_query(self, params: QueryParams) -> TransactionQuery:
        from_date = params.date("from")
        to_date = params.date("to")
        ensure_range(from_date, to_date)

        accounts = params.csv("accounts")
        self._validate_accounts(accounts)
        categories = params.csv("categories")
        self._validate_categories(categories)
        types = require_enum_values("types", params.csv("types"), TRANSACTION_TYPES)
        projects = params.csv("projects")
        self._validate_projects(projects)
        tags = params.csv("tags")
        self._validate_tags(tags)
        sources = require_enum_values("sources", params.csv("sources"), SOURCE_ENUMS)

        currency_raw = params.scalar("currency")
        currency = None
        if currency_raw is not None and currency_raw.strip() != "":
            value = currency_raw.strip()
            if not CURRENCY_RE.match(value):
                raise validation_error({"currency": ["幣別代碼格式不正確"]})
            currency = value.upper()

        query_text = params.scalar("q")
        if query_text is not None and len(query_text) > 200:
            raise validation_error({"q": ["搜尋字串不可超過 200 字"]})

        minimum = maximum = None
        raw_min = params.scalar("min")
        raw_max = params.scalar("max")
        try:
            if raw_min is not None and raw_min.strip() != "":
                minimum = parse_positive_decimal(raw_min, "min")
            if raw_max is not None and raw_max.strip() != "":
                maximum = parse_positive_decimal(raw_max, "max")
        except ValueError as exc:
            field = "min" if "min" in str(exc).split()[0] else "max"
            raise validation_error({field: [str(exc)]}) from exc
        if minimum is not None and maximum is not None and minimum > maximum:
            raise validation_error({"max": ["max 不可小於 min"]})

        sort = params.enum("sort", SORT_FIELDS, "date") or "date"
        order = params.enum("order", ORDERS, "desc") or "desc"
        limit = params.integer("limit", default=PAGE_LIMIT_DEFAULT, minimum=1, maximum=PAGE_LIMIT_MAX)
        assert limit is not None

        fingerprint = filter_fingerprint(
            {
                "from": from_date,
                "to": to_date,
                "accounts": sorted(accounts),
                "categories": sorted(categories),
                "types": sorted(types),
                "projects": sorted(projects),
                "tags": sorted(tags),
                "min": str(minimum) if minimum is not None else None,
                "max": str(maximum) if maximum is not None else None,
                "sources": sorted(sources),
                "currency": currency,
                "q": query_text,
                "sort": sort,
                "order": order,
            }
        )

        cursor_payload = parse_cursor(params.scalar("cursor"))
        if cursor_payload is not None:
            if cursor_payload["sort"] != sort or cursor_payload["order"] != order:
                raise validation_error({"cursor": ["cursor 與目前排序不一致"]})
            if cursor_payload["f"] != fingerprint:
                raise validation_error({"cursor": ["cursor 與目前的篩選條件不符"]})

        where: list[str] = []
        args: list[Any] = []
        if from_date:
            where.append("t.date >= ?")
            args.append(from_date)
        if to_date:
            where.append("t.date <= ?")
            args.append(to_date)
        if accounts:
            where.append(f"t.account_key IN ({','.join('?' for _ in accounts)})")
            args.extend(accounts)
        if categories:
            expanded: list[str] = []
            seen: set[str] = set()
            for key in categories:
                for item in self.meta.descendants(key):
                    if item not in seen:
                        seen.add(item)
                        expanded.append(item)
            where.append(f"t.category_key IN ({','.join('?' for _ in expanded)})")
            args.extend(expanded)
        if types:
            where.append(f"t.transaction_type IN ({','.join('?' for _ in types)})")
            args.extend(types)
        if projects:
            where.append(f"t.project_id IN ({','.join('?' for _ in projects)})")
            args.extend(projects)
        if tags:
            where.append(
                "t.id IN (SELECT transaction_id FROM transaction_tags"
                f" WHERE tag_id IN ({','.join('?' for _ in tags)}))"
            )
            args.extend(tags)
        if currency:
            where.append("t.currency = ?")
            args.append(currency)
        if query_text:
            needle = query_text.strip()
            where.append(
                "(instr(lower(COALESCE(t.merchant, '')), lower(?)) > 0"
                " OR instr(lower(COALESCE(t.note, '')), lower(?)) > 0)"
            )
            args.extend([needle, needle])
        amount_sql, amount_args = self._amount_clause(minimum, maximum, currency)
        if amount_sql:
            where.append(amount_sql)
            args.extend(amount_args)
        source_sql, source_args = self._source_clause(sources)
        if source_sql:
            where.append(source_sql)
            args.extend(source_args)

        filter_where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        filter_params = list(args)

        if cursor_payload is not None:
            key = cursor_payload["key"]
            if sort == "date":
                timestamp = key[0]
                if not isinstance(timestamp, str):
                    raise validation_error({"cursor": ["cursor 鍵值不正確"]})
                operator = "<" if order == "desc" else ">"
                where.append(
                    f"(t.timestamp {operator} ? OR (t.timestamp = ? AND t.id {operator} ?))"
                )
                args.extend([timestamp, timestamp, int(key[1])])
            # ``amount`` cursors are applied against the exact decimal key in
            # :meth:`_amount_order_rows`: SQL has no exact decimal comparison
            # for per-currency exponents, and raw minor integers would order
            # rows with different exponents incorrectly.

        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        return TransactionQuery(
            where_sql=where_sql,
            where_params=args,
            filter_where_sql=filter_where_sql,
            filter_params=filter_params,
            sort=sort,
            order=order,
            limit=limit,
            cursor=cursor_payload,
            fingerprint=fingerprint,
            selected_accounts=accounts,
        )

    def _date_order_clause(self, query: TransactionQuery) -> str:
        assert query.sort == "date"
        return f"ORDER BY t.timestamp {query.order.upper()}, t.id {query.order.upper()}"

    def _amount_order_rows(
        self, query: TransactionQuery, *, limit: int | None
    ) -> tuple[list[sqlite3.Row], bool]:
        """Order ``sort=amount`` rows by exact decimal face value, then ``id``.

        The filter runs in SQL; ordering and the cursor comparison run on
        exact :class:`Decimal` values built from ``amount_minor`` and the
        row's own currency exponent.  Nothing is converted or summed across
        currencies, no float is involved and int64 values cannot overflow.
        Both ASC and DESC use the same ``(face value, id)`` key, so the cursor
        boundary and the sort agree.
        """

        scan_sql = (
            "SELECT t.id AS id, t.amount_minor AS amount_minor, t.amount AS amount,"
            " t.currency AS currency FROM transactions t " + query.where_sql
        )
        keyed: list[tuple[Decimal, int]] = [
            (
                amount_face_value(
                    row["amount_minor"],
                    row["amount"],
                    self.meta.exponent(str(row["currency"])),
                ),
                int(row["id"]),
            )
            for row in self.conn.execute(scan_sql, tuple(query.where_params))
        ]
        reverse = query.order == "desc"
        keyed.sort(reverse=reverse)
        if query.cursor is not None:
            bound = (Decimal(str(query.cursor["key"][0])), int(query.cursor["key"][1]))
            if reverse:
                keyed = [item for item in keyed if item < bound]
            else:
                keyed = [item for item in keyed if item > bound]
        has_more = limit is not None and len(keyed) > limit
        if limit is not None:
            keyed = keyed[:limit]
        return self._rows_in_order([transaction_id for _value, transaction_id in keyed]), has_more

    def _rows_in_order(self, ids: list[int]) -> list[sqlite3.Row]:
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        found = {
            int(row["id"]): row
            for row in self.conn.execute(
                TRANSACTION_SELECT + f" WHERE t.id IN ({placeholders})", tuple(ids)
            )
        }
        return [found[transaction_id] for transaction_id in ids]

    def _page_extras(
        self, page: list[sqlite3.Row]
    ) -> tuple[
        dict[int, list[dict[str, str]]],
        dict[int, sqlite3.Row],
        dict[int, sqlite3.Row],
    ]:
        if not page:
            return {}, {}, {}
        ids = [int(row["id"]) for row in page]
        id_placeholders = ",".join("?" for _ in ids)

        tags_by_transaction: dict[int, list[dict[str, str]]] = {}
        tag_rows = list(
            self.conn.execute(
                "SELECT tt.transaction_id, tg.tag_id, tg.name, tg.sort_order"
                " FROM transaction_tags tt JOIN tags tg ON tg.tag_id = tt.tag_id"
                f" WHERE tt.transaction_id IN ({id_placeholders})"
                " ORDER BY tg.sort_order, tg.name",
                tuple(ids),
            )
        )
        for row in tag_rows:
            tags_by_transaction.setdefault(int(row["transaction_id"]), []).append(
                {"tag_id": str(row["tag_id"]), "name": str(row["name"])}
            )

        group_ids = sorted(
            {str(row["transfer_group_id"]) for row in page if row["transfer_group_id"]}
        )
        counterpart_by_transaction: dict[int, sqlite3.Row] = {}
        if group_ids:
            group_placeholders = ",".join("?" for _ in group_ids)
            group_rows = list(
                self.conn.execute(
                    TRANSACTION_SELECT.replace("FROM transactions t", "FROM transactions t")
                    + f" WHERE t.transfer_group_id IN ({group_placeholders})"
                    " ORDER BY t.id",
                    tuple(group_ids),
                )
            )
            by_group: dict[str, list[sqlite3.Row]] = {}
            for row in group_rows:
                by_group.setdefault(str(row["transfer_group_id"]), []).append(row)
            for row in page:
                group_id = row["transfer_group_id"]
                if not group_id:
                    continue
                candidates = [
                    candidate for candidate in by_group.get(str(group_id), []) if candidate["id"] != row["id"]
                ]
                if candidates:
                    counterpart_by_transaction[int(row["id"])] = candidates[0]

        fee_ids = sorted(
            {
                int(row["fee_of_transaction_id"])
                for row in page
                if "fee_of_transaction_id" in row.keys() and row["fee_of_transaction_id"]
            }
        )
        fee_by_id: dict[int, sqlite3.Row] = {}
        if fee_ids:
            fee_placeholders = ",".join("?" for _ in fee_ids)
            for row in self.conn.execute(
                f"SELECT * FROM transactions WHERE id IN ({fee_placeholders})", tuple(fee_ids)
            ):
                fee_by_id[int(row["id"])] = row
        return tags_by_transaction, counterpart_by_transaction, fee_by_id

    def _balance_after_map(self, selected_accounts: list[str]) -> dict[int, int]:
        if len(selected_accounts) != 1:
            return {}
        account = self.meta.accounts.get(selected_accounts[0])
        if account is None or not account.opening_date:
            return {}
        start = date_start_iso(self._opening_date(account))
        rows = self.conn.execute(
            "SELECT id, signed_amount_minor, signed_amount FROM transactions"
            " WHERE account_key = ? AND currency = ? AND ledger_instant(timestamp) >= ?"
            " ORDER BY ledger_instant(timestamp), id",
            (account.key, account.currency, instant_key(start)),
        )
        running = int(account.opening_balance_minor or 0)
        result: dict[int, int] = {}
        for row in rows:
            # R4 §2 P1-4: the same exact fallback as every other read path.
            # A row that cannot be represented exactly is left out of the
            # running balance and gets no balance_after, rather than adding a
            # rounded (or zero) amount.
            value = exact_minor(
                row["signed_amount_minor"],
                row["signed_amount"],
                self.meta.exponent(account.currency),
            )
            if value is None:
                continue
            running += value
            result[int(row["id"])] = running
        return result

    @staticmethod
    def _opening_date(account: AccountInfo) -> date:
        assert account.opening_date
        try:
            return date.fromisoformat(str(account.opening_date)[:10])
        except ValueError as exc:
            raise ApiError("INTERNAL_ERROR", "帳戶期初日期格式不正確") from exc

    def transactions(self, params: QueryParams) -> dict[str, Any]:
        query = self._build_transaction_query(params)

        summary_sql = (
            "SELECT t.currency AS currency, COUNT(*) AS row_count,"
            " COALESCE(SUM(CASE WHEN COALESCE(a.bucket, '') <> 'investment'"
            " AND t.transaction_type = 'income'"
            " THEN ledger_minor(t.amount_minor, t.amount, t.currency) ELSE 0 END), 0) AS income,"
            " COALESCE(SUM(CASE WHEN COALESCE(a.bucket, '') <> 'investment'"
            " AND t.transaction_type IN ('expense','loan_interest_payment')"
            " THEN ledger_minor(t.amount_minor, t.amount, t.currency) ELSE 0 END), 0) AS expense"
            " FROM transactions t LEFT JOIN accounts a ON a.account_key = t.account_key "
            + query.filter_where_sql
            + " GROUP BY t.currency ORDER BY t.currency"
        )
        summary_rows = list(self.conn.execute(summary_sql, tuple(query.filter_params)))
        summary: dict[str, Any] = {"count": 0, "income": {}, "expense": {}, "net": {}}
        summary["count"] = sum(int(row["row_count"]) for row in summary_rows)
        for row in summary_rows:
            currency = str(row["currency"])
            income_minor = int(row["income"] or 0)
            expense_minor = int(row["expense"] or 0)
            if income_minor == 0 and expense_minor == 0:
                continue
            summary["income"][currency] = format_minor(income_minor, self.meta.exponent(currency))
            summary["expense"][currency] = format_minor(expense_minor, self.meta.exponent(currency))
            summary["net"][currency] = format_minor(
                income_minor - expense_minor, self.meta.exponent(currency)
            )

        if query.sort == "amount":
            page, has_more = self._amount_order_rows(query, limit=query.limit)
        else:
            sql = (
                TRANSACTION_SELECT
                + " "
                + query.where_sql
                + " "
                + self._date_order_clause(query)
                + " LIMIT ?"
            )
            rows = list(self.conn.execute(sql, tuple(query.where_params) + (query.limit + 1,)))
            has_more = len(rows) > query.limit
            page = rows[: query.limit]

        tags_by_transaction, counterpart_by_transaction, fee_by_id = self._page_extras(page)
        balance_map = self._balance_after_map(query.selected_accounts)
        selected_currency = (
            self.meta.accounts[query.selected_accounts[0]].currency
            if len(query.selected_accounts) == 1
            else None
        )

        serialized: list[dict[str, Any]] = []
        for row in page:
            transaction_id = int(row["id"])
            balance_after = None
            if selected_currency and row["currency"] == selected_currency and transaction_id in balance_map:
                balance_after = money_minor(
                    balance_map[transaction_id], str(row["currency"]), self.meta
                )
            serialized.append(
                serialize_transaction(
                    row,
                    self.meta,
                    tags=tags_by_transaction.get(transaction_id, []),
                    counterpart=counterpart_by_transaction.get(transaction_id),
                    fee=fee_by_id.get(
                        int(row["fee_of_transaction_id"]) if row["fee_of_transaction_id"] else -1
                    ),
                    balance_after=balance_after,
                )
            )

        next_cursor = None
        if has_more and page:
            last = page[-1]
            if query.sort == "date":
                key = [str(last["timestamp"]), int(last["id"])]
            else:
                key = [
                    format_face_value(
                        amount_face_value(
                            last["amount_minor"],
                            last["amount"],
                            self.meta.exponent(str(last["currency"])),
                        )
                    ),
                    int(last["id"]),
                ]
            next_cursor = encode_cursor(
                sort=query.sort,
                order=query.order,
                key=key,
                fingerprint=query.fingerprint,
            )
        return {"rows": serialized, "summary": summary, "next_cursor": next_cursor}

    def transaction_detail(self, transaction_id: int) -> dict[str, Any]:
        row = self.conn.execute(
            TRANSACTION_SELECT + " WHERE t.id = ?", (transaction_id,)
        ).fetchone()
        if row is None:
            raise ApiError("NOT_FOUND", "找不到這筆交易")
        tags_by_transaction, counterpart_by_transaction, fee_by_id = self._page_extras([row])
        history_rows = list(
            self.conn.execute(
                "SELECT action, actor, created_at, changed_fields, before_json, after_json"
                " FROM transaction_history WHERE transaction_id = ? ORDER BY id",
                (transaction_id,),
            )
        )
        history = []
        for item in history_rows:
            action = str(item["action"])
            if action not in ("create", "update", "delete", "restore", "migrate"):
                action = "delete" if action == "purge" else "update"
            try:
                changed_raw = json.loads(item["changed_fields"]) if item["changed_fields"] else []
            except (TypeError, json.JSONDecodeError):
                changed_raw = []
            changed_fields = [str(value) for value in changed_raw] if isinstance(changed_raw, list) else []
            before = self._history_snapshot(item["before_json"], row)
            after = self._history_snapshot(item["after_json"], row)
            try:
                at = normalize_datetime(item["created_at"])
            except DateFormatError:
                at = normalize_datetime(row["timestamp"])
            history.append(
                {
                    "action": action,
                    "actor": self._actor_label(item["actor"]),
                    "at": at,
                    "changed_fields": changed_fields,
                    "before": before,
                    "after": after,
                }
            )
        detail = serialize_transaction(
            row,
            self.meta,
            tags=tags_by_transaction.get(transaction_id, []),
            counterpart=counterpart_by_transaction.get(transaction_id),
            fee=fee_by_id.get(
                int(row["fee_of_transaction_id"]) if row["fee_of_transaction_id"] else -1
            ),
        )
        detail["history"] = history
        return detail

    @staticmethod
    def _safe_json_object(raw: Any) -> dict[str, Any] | None:
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def _history_snapshot(self, raw: Any, row: sqlite3.Row) -> dict[str, Any] | None:
        """Type a stored history snapshot as ``Partial<Transaction>``.

        R4 §2 P1-8: a ``before``/``after`` object may contain any subset of the
        ``Transaction`` fields, but every present field keeps its contract
        type.  ``amount`` is rebuilt as ``Money`` from the historic currency
        (the snapshot's own ``currency`` or, when it has none, the
        transaction's current currency).  A value that cannot be reconstructed
        reliably is omitted instead of being guessed; keys outside
        ``Partial<Transaction>`` are dropped.
        """

        snapshot = self._safe_json_object(raw)
        if snapshot is None:
            return None
        row_currency = str(row["currency"])
        explicit_currency = snapshot.get("currency")
        snapshot_currency = (
            explicit_currency.strip()
            if isinstance(explicit_currency, str) and explicit_currency.strip()
            else None
        )
        currency = snapshot_currency or row_currency
        result: dict[str, Any] = {}

        for field in HISTORY_ALIASES:
            alias_target = HISTORY_ALIASES[field]
            if alias_target not in snapshot and field in snapshot:
                snapshot = {**snapshot, alias_target: snapshot[field]}

        for field, value in snapshot.items():
            if field not in HISTORY_FIELDS:
                continue
            if field in ("id", "version"):
                if isinstance(value, int) and not isinstance(value, bool):
                    result[field] = value
            elif field == "type":
                if isinstance(value, str) and value in TRANSACTION_TYPES:
                    result[field] = value
            elif field == "direction":
                if value in ("in", "out"):
                    result[field] = value
            elif field == "amount":
                money_value = _history_money(
                    value,
                    currency,
                    allow_bare=True,
                    allow_negative=False,
                    outer_currency=snapshot_currency,
                )
                if money_value is not None:
                    result[field] = money_value
            elif field in ("occurred_at", "created_at", "updated_at"):
                converted = _history_datetime(value)
                if converted is not None:
                    result[field] = converted
            elif field == "date":
                converted = _history_date(value)
                if converted is not None:
                    result[field] = converted
            elif field == "account":
                converted = _history_account(self.meta, value)
                if converted is not None:
                    result[field] = converted
            elif field == "category":
                converted = _history_category(self.meta, value)
                if converted is not None:
                    result[field] = converted
            elif field in ("merchant", "note", "recurring_rule_id"):
                if value is None or isinstance(value, str):
                    result[field] = value
            elif field == "tags":
                converted = _history_tags(value)
                if converted is not None:
                    result[field] = converted
            elif field == "project":
                converted = self._history_project(value)
                if converted is not None:
                    result[field] = converted
            elif field == "source":
                if isinstance(value, str) and value.strip():
                    result[field] = source_enum(value)
            elif field == "transfer":
                if value is None:
                    result[field] = None
                else:
                    converted = _history_transfer(value, currency)
                    if converted is not None:
                        result[field] = converted
            elif field == "balance_after":
                if value is None:
                    result[field] = None
                else:
                    converted = _history_money(
                        value, currency, allow_bare=False, allow_negative=True
                    )
                    if converted is not None:
                        result[field] = converted
        return result

    def _history_project(self, value: Any) -> dict[str, str] | None:
        project_id: str | None = None
        if isinstance(value, str):
            project_id = value
        elif isinstance(value, dict):
            if set(value) != {"project_id", "name"}:
                return None
            raw_id = value.get("project_id")
            raw_name = value.get("name")
            if isinstance(raw_id, str) and raw_id and isinstance(raw_name, str):
                return {"project_id": raw_id, "name": raw_name}
            return None
        if not project_id:
            return None
        found = self.conn.execute(
            "SELECT name FROM projects WHERE project_id = ?", (project_id,)
        ).fetchone()
        if found is None:
            return None
        return {"project_id": project_id, "name": str(found["name"])}

    @staticmethod
    def _actor_label(raw: Any) -> str:
        text = "" if raw is None else str(raw)
        lowered = text.casefold()
        if lowered.startswith("web:"):
            return "網頁"
        if "iphone" in lowered or "shortcut" in lowered:
            return "捷徑"
        if "telegram" in lowered or "hermes" in lowered or "chat" in lowered:
            return "聊天機器人"
        if lowered in ("system", "auto", "cron", "scheduler"):
            return "系統"
        return text

    def export_rows(self, params: QueryParams) -> list[sqlite3.Row]:
        query = self._build_transaction_query(params)
        if query.sort == "amount":
            rows, _ = self._amount_order_rows(query, limit=None)
            return rows
        sql = (
            TRANSACTION_SELECT
            + " "
            + query.where_sql
            + " "
            + self._date_order_clause(query)
        )
        return list(self.conn.execute(sql, tuple(query.where_params)))

    # ------------------------------------------------------------------
    # catalog
    # ------------------------------------------------------------------
    def catalog(self) -> dict[str, Any]:
        currencies = [
            {
                "code": str(row["code"]),
                "name": str(row["display_name"]),
                "symbol": "" if row["symbol"] is None else str(row["symbol"]),
                "decimals": int(row["minor_exponent"]),
            }
            for row in self.meta.currencies
        ]

        accounts = [
            {
                "account_key": account.key,
                "name": account.name,
                "group": account.group,
                "currency": account.currency,
                "icon": account.icon,
                "aliases": list(account.aliases),
                "is_archived": account.is_archived,
                "can_record": account.is_active and account.group != "investment",
            }
            for account in sorted(
                self.meta.accounts.values(), key=lambda item: (item.sort_order, item.name, item.key)
            )
        ]

        categories = []
        for info in self.meta.main_categories():
            children = []
            for child in self.meta.children(info.key):
                children.append(
                    {
                        "category_key": child.key,
                        "name": child.name,
                        "kind": child.kind,
                        "icon": child.icon,
                        "is_hidden": child.is_hidden,
                        "sort_order": child.sort_order,
                        "parent_key": info.key,
                    }
                )
            categories.append(
                {
                    "category_key": info.key,
                    "name": info.name,
                    "kind": info.kind,
                    "icon": info.icon,
                    "is_hidden": info.is_hidden,
                    "sort_order": info.sort_order,
                    "children": children,
                }
            )

        tags = [
            {"tag_id": tag.tag_id, "name": tag.name}
            for tag in sorted(self.meta.tags.values(), key=lambda item: (item.sort_order, item.name))
        ]

        start = (self.now.date() - timedelta(days=89)).isoformat()
        end = self.now.date().isoformat()
        expense_categories = self._frequent_categories("expense", start, end)
        income_categories = self._frequent_categories("income", start, end)
        frequent_accounts = [
            str(row[0])
            for row in self.conn.execute(
                "SELECT account_key, COUNT(*) AS c FROM transactions"
                " WHERE date BETWEEN ? AND ? GROUP BY account_key"
                " ORDER BY c DESC, account_key ASC LIMIT 8",
                (start, end),
            )
        ]

        projects = [
            {
                "project_id": str(row["project_id"]),
                "name": str(row["name"]),
                "start_date": normalize_date(row["start_date"]),
                "end_date": normalize_date(row["end_date"]),
            }
            for row in self.conn.execute(
                "SELECT project_id, name, start_date, end_date FROM projects"
                " WHERE status IN ('planned','active') ORDER BY start_date, project_id"
            )
        ]

        return {
            "currencies": currencies,
            "accounts": accounts,
            "categories": categories,
            "tags": tags,
            "frequent": {
                "expense_categories": expense_categories,
                "income_categories": income_categories,
                "accounts": frequent_accounts,
            },
            "projects_active": projects,
        }

    def _frequent_categories(self, tx_type: str, start: str, end: str) -> list[str]:
        counts: dict[str, int] = {}
        for row in self.conn.execute(
            "SELECT category_key, COUNT(*) AS c FROM transactions"
            " WHERE date BETWEEN ? AND ? AND transaction_type = ? AND category_key IS NOT NULL"
            " GROUP BY category_key",
            (start, end, tx_type),
        ):
            main = self.meta.main_key(str(row["category_key"]))
            if main:
                counts[main] = counts.get(main, 0) + int(row["c"])
        ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return [key for key, _ in ordered[:8]]

    # ------------------------------------------------------------------
    # merchants
    # ------------------------------------------------------------------
    def merchants(self, params: QueryParams) -> dict[str, Any]:
        query_text = (params.scalar("q") or "").strip()
        if len(query_text) > 200:
            raise validation_error({"q": ["搜尋字串不可超過 200 字"]})
        limit = params.integer("limit", default=10, minimum=1, maximum=200)
        assert limit is not None
        rows = list(
            self.conn.execute(
                "SELECT trim(t.merchant) AS merchant, COUNT(*) AS use_count,"
                " (SELECT t2.category_key FROM transactions t2"
                "   WHERE trim(t2.merchant) = trim(t.merchant) AND t2.merchant IS NOT NULL"
                "   ORDER BY t2.timestamp DESC, t2.id DESC LIMIT 1) AS last_category_key,"
                " (SELECT t2.account_key FROM transactions t2"
                "   WHERE trim(t2.merchant) = trim(t.merchant) AND t2.merchant IS NOT NULL"
                "   ORDER BY t2.timestamp DESC, t2.id DESC LIMIT 1) AS last_account_key"
                " FROM transactions t"
                " WHERE t.merchant IS NOT NULL AND trim(t.merchant) <> ''"
                " AND (? = '' OR instr(lower(trim(t.merchant)), lower(?)) > 0)"
                " GROUP BY trim(t.merchant)"
                " ORDER BY use_count DESC, merchant ASC LIMIT ?",
                (query_text, query_text, limit),
            )
        )
        return {
            "rows": [
                {
                    "merchant": str(row["merchant"]),
                    "use_count": int(row["use_count"]),
                    "last_category_key": row["last_category_key"],
                    "last_account_key": row["last_account_key"],
                }
                for row in rows
            ]
        }

    # ------------------------------------------------------------------
    # trash
    # ------------------------------------------------------------------
    def trash(self) -> dict[str, Any]:
        transactions = []
        for row in self.conn.execute(
            "SELECT id, row_json, deleted_at, purge_after FROM transactions_trash"
            " ORDER BY deleted_at DESC, id DESC"
        ):
            try:
                data = json.loads(row["row_json"])
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            data = dict(data)
            data["id"] = int(data.get("id") or row["id"])
            account_key = data.get("account_key")
            account = self.meta.accounts.get(str(account_key)) if account_key else None
            if account:
                data["account_name"] = account.name
                data["account_group"] = account.group
            project_id = data.get("project_id")
            if project_id:
                project = self.conn.execute(
                    "SELECT name FROM projects WHERE project_id = ?", (project_id,)
                ).fetchone()
                data["project_name"] = project["name"] if project else None
            try:
                serialized = serialize_transaction(MappingRow(data), self.meta)
            except DateFormatError:
                continue
            serialized["deleted_at"] = normalize_datetime(row["deleted_at"])
            serialized["purge_after"] = normalize_datetime(row["purge_after"])
            transactions.append(serialized)
        return {"transactions": transactions, "accounts": []}
