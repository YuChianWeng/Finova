"""Read-only metadata (currencies, accounts, categories, tags) and mappings."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from .money import DEFAULT_EXPONENTS
from .timeutil import now_taipei

ACCOUNT_GROUP_ORDER = (
    "cash",
    "bank",
    "credit_card",
    "stored_value",
    "investment",
    "liability",
    "receivable",
    "other",
)

GROUP_LABELS = {
    "cash": "現金",
    "bank": "銀行",
    "credit_card": "信用卡",
    "stored_value": "儲值卡",
    "investment": "投資",
    "liability": "負債",
    "receivable": "應收",
    "other": "其他",
}

_TYPE_TO_GROUP = {
    "credit_card": "credit_card",
    "investment": "investment",
    "receivable": "receivable",
    "payable": "liability",
    "cash": "cash",
    "debt": "liability",
    "other": "other",
}

SOURCE_MAP = {
    "web": "web",
    "app": "web",
    "iphone_shortcut": "iphone_shortcut",
    "iphone-shortcuts": "iphone_shortcut",
    "iphone_shortcuts": "iphone_shortcut",
    "shortcut": "iphone_shortcut",
    "ios_shortcut": "iphone_shortcut",
    "chat_bot": "chat_bot",
    "chatbot": "chat_bot",
    "chat": "chat_bot",
    "telegram": "chat_bot",
    "telegram-hermes": "chat_bot",
    "telegram_image": "chat_bot",
    "telegram-screenshot": "chat_bot",
    "telegram natural language": "chat_bot",
    "telegram_nl": "chat_bot",
    "moze_import": "moze_import",
    "moze-import": "moze_import",
    "moze": "moze_import",
    "auto": "auto",
    "cron": "auto",
    "scheduled": "auto",
    "tplus2-settlement": "auto",
    "tplus2_settlement": "auto",
}


def source_enum(raw: str | None) -> str:
    if not raw:
        return "other"
    return SOURCE_MAP.get(str(raw).strip().casefold(), "other")


def account_group(row: sqlite3.Row | dict) -> str:
    value = row["account_group"] if "account_group" in row.keys() else None
    if value in ACCOUNT_GROUP_ORDER:
        return str(value)
    account_type = row["account_type"] if "account_type" in row.keys() else "other"
    return _TYPE_TO_GROUP.get(str(account_type), "other")


@dataclass(frozen=True)
class AccountInfo:
    key: str
    name: str
    currency: str
    account_type: str
    group: str
    bucket: str
    is_active: bool
    is_debt: bool
    sort_order: int
    icon: str | None
    statement_day: int | None
    due_day: int | None
    credit_limit_minor: int | None
    reconcile_reminder_days: int
    opening_balance_minor: int | None
    opening_date: str | None
    aliases: tuple[str, ...]

    @property
    def is_archived(self) -> bool:
        return not self.is_active

    @property
    def is_liability(self) -> bool:
        return self.group in ("credit_card", "liability") or self.is_debt


@dataclass(frozen=True)
class CategoryInfo:
    key: str
    name: str
    parent_key: str | None
    kind: str
    icon: str | None
    is_hidden: bool
    sort_order: int

    @property
    def is_main(self) -> bool:
        return self.parent_key is None


@dataclass(frozen=True)
class TagInfo:
    tag_id: str
    name: str
    sort_order: int


@dataclass(frozen=True)
class Metadata:
    currencies: tuple[sqlite3.Row, ...]
    exponents: dict[str, int]
    accounts: dict[str, AccountInfo]
    categories: dict[str, CategoryInfo]
    tags: dict[str, TagInfo]
    now: datetime

    def main_key(self, category_key: str | None) -> str | None:
        if not category_key:
            return None
        seen: set[str] = set()
        current = category_key
        while current in self.categories and current not in seen:
            seen.add(current)
            parent = self.categories[current].parent_key
            if parent is None:
                return current
            current = parent
        return category_key

    def descendants(self, category_key: str) -> list[str]:
        result = [category_key]
        for key, info in self.categories.items():
            if info.parent_key == category_key:
                result.extend(self.descendants(key))
        return result

    def main_categories(self) -> list[CategoryInfo]:
        return sorted(
            (info for info in self.categories.values() if info.is_main),
            key=lambda info: (info.sort_order, info.name, info.key),
        )

    def children(self, category_key: str) -> list[CategoryInfo]:
        return sorted(
            (
                info
                for info in self.categories.values()
                if info.parent_key == category_key
            ),
            key=lambda info: (info.sort_order, info.name, info.key),
        )

    def exponent(self, currency: str) -> int:
        return self.exponents.get(currency, DEFAULT_EXPONENTS.get(currency, 2))


def load_metadata(connection: sqlite3.Connection, *, now: datetime | None = None) -> Metadata:
    exponents = dict(DEFAULT_EXPONENTS)
    currencies = list(connection.execute(
        "SELECT code, display_name, symbol, minor_exponent FROM currencies ORDER BY code"
    ))
    for row in currencies:
        exponents[str(row["code"])] = int(row["minor_exponent"])

    alias_rows: dict[str, list[str]] = {}
    for row in connection.execute("SELECT alias, account_key FROM account_aliases ORDER BY alias"):
        alias_rows.setdefault(str(row["account_key"]), []).append(str(row["alias"]))

    accounts: dict[str, AccountInfo] = {}
    for row in connection.execute("SELECT * FROM accounts ORDER BY sort_order, display_name, account_key"):
        key = str(row["account_key"])
        accounts[key] = AccountInfo(
            key=key,
            name=str(row["display_name"]),
            currency=str(row["currency"]),
            account_type=str(row["account_type"]),
            group=account_group(row),
            bucket=str(row["bucket"]),
            is_active=bool(row["is_active"]),
            is_debt=bool(row["is_debt"]),
            sort_order=int(row["sort_order"] or 0),
            icon=row["icon"],
            statement_day=row["statement_day"],
            due_day=row["due_day"],
            credit_limit_minor=row["credit_limit_minor"],
            reconcile_reminder_days=int(row["reconcile_reminder_days"] or 30),
            opening_balance_minor=row["opening_balance_minor"],
            opening_date=row["opening_date"],
            aliases=tuple(alias_rows.get(key, ())),
        )

    categories: dict[str, CategoryInfo] = {}
    for row in connection.execute("SELECT * FROM categories ORDER BY sort_order, display_name, category_key"):
        key = str(row["category_key"])
        categories[key] = CategoryInfo(
            key=key,
            name=str(row["display_name"]),
            parent_key=row["parent_category"],
            kind=str(row["kind"] or "expense"),
            icon=row["icon"],
            is_hidden=bool(row["is_hidden"]),
            sort_order=int(row["sort_order"] or 0),
        )

    tags: dict[str, TagInfo] = {}
    for row in connection.execute("SELECT tag_id, name, sort_order FROM tags ORDER BY sort_order, name"):
        tags[str(row["tag_id"])] = TagInfo(
            tag_id=str(row["tag_id"]), name=str(row["name"]), sort_order=int(row["sort_order"] or 0)
        )

    return Metadata(
        currencies=tuple(currencies),
        exponents=exponents,
        accounts=accounts,
        categories=categories,
        tags=tags,
        now=now or now_taipei(),
    )


def normalise_sort_order(values: Iterable[AccountInfo]) -> list[AccountInfo]:
    return sorted(values, key=lambda account: (account.sort_order, account.name, account.key))
