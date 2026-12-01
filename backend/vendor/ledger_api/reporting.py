"""Account, catalogue-adjacent and overview calculations.

Nothing here writes: every helper receives the request's read-only connection
through :class:`~ledger_api.service.LedgerService`.
"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, TYPE_CHECKING

from .errors import ApiError, validation_error
from .meta import ACCOUNT_GROUP_ORDER, AccountInfo
from .money import divide_minor, exact_minor, format_decimal, format_minor, format_real
from .params import QueryParams, ensure_range
from .serialize import latest_snapshot, money, money_minor, serialize_transaction
from .timeutil import (
    DateFormatError,
    day_end_iso,
    days_in_month,
    instant_key,
    month_end,
    month_start,
    normalize_date,
    normalize_datetime,
    shift_month,
    week_start,
)

if TYPE_CHECKING:  # pragma: no cover
    from .service import LedgerService

EXPENSE_TYPES = ("expense", "loan_interest_payment")
NON_INVESTMENT_GROUPS = ("cash", "bank", "credit_card", "stored_value", "liability", "receivable", "other")
# R4 §2 P1-7: a rollover chain may consult at most this many prior months, so a
# category that has rolled over for years cannot make one request walk an
# unbounded history.
ROLLOVER_LOOKBACK_MONTHS = 24


# ---------------------------------------------------------------------------
# shared account helpers
# ---------------------------------------------------------------------------
def latest_snapshots(connection: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    rows = connection.execute(
        "SELECT s.* FROM balance_snapshots s"
        " JOIN (SELECT account_key, MAX(snapshot_date) AS max_date"
        "       FROM balance_snapshots GROUP BY account_key) m"
        " ON m.account_key = s.account_key AND m.max_date = s.snapshot_date"
        " ORDER BY s.account_key"
    )
    return {str(row["account_key"]): row for row in rows}


def snapshot_currency_matches(account: AccountInfo, snapshot: sqlite3.Row) -> bool:
    """True when a snapshot is denominated in the account's own currency.

    FRONTEND-CONTRACT §0 F-8: Money values in different currencies are never
    added, converted or re-labelled.  A snapshot in another currency is
    therefore not an account value at all, and every caller must fail closed
    (exclude it from totals) instead of reading its number with the account's
    currency or exponent.
    """

    return str(snapshot["currency"] or "") == str(account.currency)


def snapshot_minor(service: "LedgerService", account: AccountInfo, snapshot: sqlite3.Row | None) -> int | None:
    if snapshot is None:
        return None
    # R3 (review t_890fb15b): a currency-mismatched snapshot has no account
    # value.  Returning None keeps the snapshot out of ``available_cash``,
    # card/liability totals, credit-card utilization, linked goals and the
    # investment list; the snapshot itself is still serialised elsewhere with
    # its own currency, so nothing is lost or mislabelled.
    if not snapshot_currency_matches(account, snapshot):
        return None
    exponent = service.meta.exponent(account.currency)
    # Same exact fallback as transactions, but a snapshot is a REAL face value
    # summed in Python (never a stored minor integer or SQL SUM), so a huge
    # schema-legal value must stay representable instead of being clipped to
    # the SQLite int64 range (review t_c69a35ec P1-5).
    return exact_minor(None, snapshot["balance"], exponent, int64=False)


def computed_balance_minor(service: "LedgerService", account: AccountInfo) -> int | None:
    if not account.opening_date:
        return None
    start = f"{str(account.opening_date)[:10]}T00:00:00+08:00"
    row = service.conn.execute(
        "SELECT COALESCE(SUM(ledger_minor(signed_amount_minor, signed_amount, currency)), 0) AS total"
        " FROM transactions WHERE account_key = ? AND currency = ?"
        " AND ledger_instant(timestamp) >= ? AND ledger_instant(timestamp) <= ?",
        (account.key, account.currency, instant_key(start), service.now_instant),
    ).fetchone()
    return int(account.opening_balance_minor or 0) + int(row["total"] or 0)


def month_flow(service: "LedgerService", account: AccountInfo, start: date, end: date) -> tuple[int, int]:
    row = service.conn.execute(
        "SELECT"
        " COALESCE(SUM(CASE WHEN ledger_minor(signed_amount_minor, signed_amount, currency) > 0"
        " THEN ledger_minor(signed_amount_minor, signed_amount, currency) ELSE 0 END), 0) AS inflow,"
        " COALESCE(SUM(CASE WHEN ledger_minor(signed_amount_minor, signed_amount, currency) < 0"
        " THEN -ledger_minor(signed_amount_minor, signed_amount, currency) ELSE 0 END), 0) AS outflow"
        " FROM transactions WHERE account_key = ? AND currency = ? AND date BETWEEN ? AND ?",
        (account.key, account.currency, start.isoformat(), end.isoformat()),
    ).fetchone()
    return int(row["inflow"] or 0), int(row["outflow"] or 0)


def _clamped_date(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, days_in_month(year, month)))


def _recent_statement_date(today: date, statement_day: int) -> date:
    candidate = _clamped_date(today.year, today.month, statement_day)
    if candidate > today:
        year, month = shift_month(today.year, today.month, -1)
        candidate = _clamped_date(year, month, statement_day)
    return candidate


def credit_card_info(service: "LedgerService", account: AccountInfo, computed: int | None, snapshot: sqlite3.Row | None) -> dict[str, Any] | None:
    if account.group != "credit_card":
        return None
    limit_minor = account.credit_limit_minor
    credit_limit = money_minor(limit_minor, account.currency, service.meta) if limit_minor is not None else None
    balance_minor = computed
    if balance_minor is None:
        balance_minor = snapshot_minor(service, account, snapshot)
    utilization = None
    if limit_minor and limit_minor > 0 and balance_minor is not None:
        utilization = round(-balance_minor / limit_minor, 6)

    current_statement = None
    if account.statement_day:
        today = service.now.date()
        period_end = _recent_statement_date(today, int(account.statement_day))
        prev_year, prev_month = shift_month(period_end.year, period_end.month, -1)
        previous_statement = _clamped_date(prev_year, prev_month, int(account.statement_day))
        period_start = previous_statement + timedelta(days=1)
        # F-8: a Money value is a single currency.  The statement and its
        # payments are scoped to the card's own currency; foreign-currency
        # lines are neither converted nor silently added.
        #
        # The statement is "what has happened by the request clock": on the
        # statement day itself, a later transaction carries the same date and
        # would otherwise be billed before it occurs.  ``ledger_instant``
        # compares exact instants (microsecond, any accepted offset shape), so
        # this cap never depends on string order or a lossy float.
        row = service.conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN ledger_minor(signed_amount_minor, signed_amount, currency) < 0"
            " THEN -ledger_minor(signed_amount_minor, signed_amount, currency) ELSE 0 END), 0)"
            " AS amount FROM transactions WHERE account_key = ? AND currency = ?"
            " AND date BETWEEN ? AND ? AND ledger_instant(timestamp) <= ?",
            (
                account.key,
                account.currency,
                period_start.isoformat(),
                period_end.isoformat(),
                service.now_instant,
            ),
        ).fetchone()
        amount_minor = int(row["amount"] or 0)
        due_date = None
        days_until_due = None
        paid_minor = 0
        if account.due_day:
            due_date = _clamped_date(period_end.year, period_end.month, int(account.due_day))
            if due_date <= period_end:
                year, month = shift_month(period_end.year, period_end.month, 1)
                due_date = _clamped_date(year, month, int(account.due_day))
            days_until_due = (due_date - today).days
            # A payment only counts once it has happened: the query clock caps
            # the date (a future-dated row) and the exact instant (a later time
            # today), even when the due date is still in the future.
            paid_row = service.conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN ledger_minor(signed_amount_minor, signed_amount, currency) > 0"
                " THEN ledger_minor(signed_amount_minor, signed_amount, currency) ELSE 0 END), 0)"
                " AS paid FROM transactions WHERE account_key = ? AND currency = ?"
                " AND transaction_type = 'credit_card_payment'"
                " AND date > ? AND date <= ? AND date <= ? AND ledger_instant(timestamp) <= ?",
                (
                    account.key,
                    account.currency,
                    period_end.isoformat(),
                    due_date.isoformat(),
                    service.now.date().isoformat(),
                    service.now_instant,
                ),
            ).fetchone()
            paid_minor = int(paid_row["paid"] or 0)
        current_statement = {
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "amount": money_minor(amount_minor, account.currency, service.meta),
            "due_date": due_date.isoformat() if due_date else None,
            "days_until_due": days_until_due,
            "paid": money_minor(paid_minor, account.currency, service.meta),
            "is_paid_off": paid_minor >= amount_minor,
        }
    return {
        "statement_day": account.statement_day,
        "due_day": account.due_day,
        "credit_limit": credit_limit,
        "current_statement": current_statement,
        "utilization": utilization,
    }


def account_summary(
    service: "LedgerService",
    account: AccountInfo,
    snapshots: dict[str, sqlite3.Row],
    *,
    month_start_date: date,
    month_end_date: date,
) -> dict[str, Any]:
    snapshot = snapshots.get(account.key)
    computed = computed_balance_minor(service, account)
    inflow_minor, outflow_minor = month_flow(service, account, month_start_date, month_end_date)

    last = service.conn.execute(
        "SELECT as_of, diff_minor, currency FROM reconciliations"
        " WHERE account_key = ?"
        " ORDER BY ledger_instant(as_of) DESC, created_at DESC, reconciliation_id DESC LIMIT 1",
        (account.key,),
    ).fetchone()
    last_at = None
    last_diff = None
    due = False
    last_day = None
    if last is not None:
        try:
            # R4a P1-2: the stored text is not the instant.  Take the Taipei
            # date from the normalised instant so ``2026-11-04T23:00Z`` (which
            # is 2026-11-05 07:00 in Taipei) counts as today, not yesterday.
            last_at = normalize_datetime(last["as_of"])
            last_day = date.fromisoformat(last_at[:10])
        except (DateFormatError, ValueError):
            last = None
    if last is not None and last_day is not None:
        due = (service.now.date() - last_day).days > account.reconcile_reminder_days
        currency = str(last["currency"] or account.currency)
        last_diff = money_minor(int(last["diff_minor"] or 0), currency, service.meta)

    return {
        "account_key": account.key,
        "name": account.name,
        "group": account.group,
        "currency": account.currency,
        "icon": account.icon,
        "is_archived": account.is_archived,
        "sort_order": account.sort_order,
        "balance": {
            "computed": money_minor(computed, account.currency, service.meta) if computed is not None else None,
            "opening_set": bool(account.opening_date),
            "latest_snapshot": latest_snapshot(service.meta, snapshot),
        },
        "month_flow": {
            "inflow": money_minor(inflow_minor, account.currency, service.meta),
            "outflow": money_minor(outflow_minor, account.currency, service.meta),
        },
        "reconcile": {
            "last_at": last_at,
            "last_diff": last_diff,
            "due": due,
            "reminder_days": account.reconcile_reminder_days,
        },
        "credit_card": credit_card_info(service, account, computed, snapshot),
    }


def _value_minor(service: "LedgerService", account: AccountInfo, snapshots: dict[str, sqlite3.Row]) -> int | None:
    computed = computed_balance_minor(service, account)
    if computed is not None:
        return computed
    return snapshot_minor(service, account, snapshots.get(account.key))


def _money_map(values: dict[str, int], service: "LedgerService") -> dict[str, str]:
    return {
        currency: format_minor(amount, service.meta.exponent(currency))
        for currency, amount in sorted(values.items())
    }


def totals_and_investments(
    service: "LedgerService", snapshots: dict[str, sqlite3.Row]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    active = [account for account in service.meta.accounts.values() if account.is_active]
    available: dict[str, int] = {}
    card_due: dict[str, int] = {}
    liabilities: dict[str, int] = {}
    seen_available: set[str] = set()
    seen_card: set[str] = set()
    seen_liabilities: set[str] = set()

    for account in active:
        if account.group == "investment":
            continue
        value = _value_minor(service, account, snapshots)
        if value is None:
            continue
        if account.group in ("cash", "bank", "stored_value"):
            available[account.currency] = available.get(account.currency, 0) + value
            seen_available.add(account.currency)
        elif account.group == "credit_card":
            card_due[account.currency] = card_due.get(account.currency, 0) - value
            seen_card.add(account.currency)
        elif account.group == "liability":
            liabilities[account.currency] = liabilities.get(account.currency, 0) - value
            seen_liabilities.add(account.currency)

    for currency in seen_available:
        available.setdefault(currency, 0)
    for currency in seen_card:
        card_due.setdefault(currency, 0)
    for currency in seen_liabilities:
        liabilities.setdefault(currency, 0)

    investments = []
    today = service.now.date()
    for account in active:
        if account.bucket != "investment":
            continue
        snapshot = snapshots.get(account.key)
        if snapshot is None or not snapshot_currency_matches(account, snapshot):
            # R3: a snapshot in another currency is not a market value for this
            # account (F-8).  It is not converted nor re-labelled; the account
            # stays out of the per-currency investment totals and its own
            # latest_snapshot is still readable via /accounts/:key.
            continue
        as_of = latest_snapshot(service.meta, snapshot)
        if as_of is None:
            # A non-finite snapshot has no Money form: it is not a market
            # value, so the account is omitted instead of crashing /overview
            # or showing a fabricated 0 (review t_c69a35ec P1-5).
            continue
        try:
            snapshot_day = date.fromisoformat(str(snapshot["snapshot_date"])[:10])
            stale = (today - snapshot_day).days > 7
        except ValueError:
            stale = True
        investments.append(
            {
                "account_key": account.key,
                "name": account.name,
                "market_value": as_of["amount"],
                "as_of": as_of["as_of"],
                "is_stale": stale,
                "link": "/portfolio",
            }
        )

    totals = {
        "available_cash": _money_map(available, service),
        "credit_card_due": _money_map(card_due, service),
        "liabilities": _money_map(liabilities, service),
    }
    return totals, investments


def accounts_response(service: "LedgerService", params: QueryParams) -> dict[str, Any]:
    include_archived = _parse_bool(params.scalar("include_archived"), "include_archived", default=False)
    snapshots = latest_snapshots(service.conn)
    start = month_start(service.now.year, service.now.month)
    end = month_end(service.now.year, service.now.month)
    totals, investments = totals_and_investments(service, snapshots)

    groups = []
    for group in ACCOUNT_GROUP_ORDER:
        if group == "investment":
            continue
        members = [
            account
            for account in sorted(
                service.meta.accounts.values(), key=lambda item: (item.sort_order, item.name, item.key)
            )
            if account.is_active and account.group == group
        ]
        if not members:
            continue
        groups.append(
            {
                "group": group,
                "accounts": [
                    account_summary(
                        service, account, snapshots, month_start_date=start, month_end_date=end
                    )
                    for account in members
                ],
            }
        )

    archived = []
    if include_archived:
        archived = [
            account_summary(service, account, snapshots, month_start_date=start, month_end_date=end)
            for account in sorted(
                service.meta.accounts.values(), key=lambda item: (item.sort_order, item.name, item.key)
            )
            if not account.is_active
        ]

    return {
        "totals": totals,
        "groups": groups,
        "investments": investments,
        "archived": archived,
    }


def _parse_bool(raw: str | None, field: str, *, default: bool) -> bool:
    if raw is None or raw.strip() == "":
        return default
    value = raw.strip().casefold()
    if value in ("true", "1"):
        return True
    if value in ("false", "0"):
        return False
    raise validation_error({field: ["必須是 true 或 false"]})


# ---------------------------------------------------------------------------
# category slices
# ---------------------------------------------------------------------------
def category_slices(
    service: "LedgerService",
    rows: list[sqlite3.Row],
    *,
    exponent: int,
    total_minor: int | None = None,
) -> list[dict[str, Any]]:
    mains: dict[str, dict[str, Any]] = {}
    children: dict[str, dict[str, dict[str, Any]]] = {}
    # R4 §2 P1-6: rows attached to the main category itself (no subcategory)
    # must not vanish from the drill-down.  They are collected per main and
    # emitted as the contract's synthetic ``<main>.__none__`` slice, so the
    # children amounts and counts always add up to the main slice.
    direct: dict[str, dict[str, int]] = {}
    for row in rows:
        key = row["category_key"]
        if not key or key not in service.meta.categories:
            continue
        info = service.meta.categories[str(key)]
        main_key = service.meta.main_key(str(key))
        if main_key is None or main_key not in service.meta.categories:
            continue
        amount = int(row["amount"] or 0)
        count = int(row["row_count"] or 0)
        main = mains.setdefault(main_key, {"amount": 0, "count": 0})
        main["amount"] += amount
        main["count"] += count
        if info.parent_key and info.parent_key == main_key:
            child = children.setdefault(main_key, {}).setdefault(
                str(key), {"amount": 0, "count": 0}
            )
            child["amount"] += amount
            child["count"] += count
        elif str(key) == main_key:
            bucket = direct.setdefault(main_key, {"amount": 0, "count": 0})
            bucket["amount"] += amount
            bucket["count"] += count

    if total_minor is None:
        total_minor = sum(item["amount"] for item in mains.values())
    slices = []
    for main_key, values in mains.items():
        info = service.meta.categories[main_key]
        slice_item: dict[str, Any] = {
            "category_key": main_key,
            "name": info.name,
            "icon": info.icon,
            "amount": format_minor(values["amount"], exponent),
            "ratio": round(values["amount"] / total_minor, 6) if total_minor else 0.0,
            "count": values["count"],
        }
        main_children = dict(children.get(main_key, {}))
        if main_key in direct:
            # Presentation-only bucket: never written to ``categories``.
            main_children[f"{main_key}.__none__"] = dict(direct[main_key])
        child_items = []
        for child_key, child in sorted(
            main_children.items(), key=lambda item: (-item[1]["amount"], item[0])
        ):
            if child_key.endswith(".__none__") and child_key not in service.meta.categories:
                child_info_name = "（未細分）"
                child_icon = None
            else:
                child_info = service.meta.categories[child_key]
                child_info_name = child_info.name
                child_icon = child_info.icon
            child_items.append(
                {
                    "category_key": child_key,
                    "name": child_info_name,
                    "icon": child_icon,
                    "amount": format_minor(child["amount"], exponent),
                    "ratio": round(child["amount"] / total_minor, 6) if total_minor else 0.0,
                    "count": child["count"],
                }
            )
        slice_item["children"] = child_items
        slices.append(slice_item)
    slices.sort(key=lambda item: (-Decimal(item["amount"]), item["category_key"]))
    return slices


def _expense_category_rows(service: "LedgerService", start: date, end: date, *, account_key: str | None = None, currency: str = "TWD") -> list[sqlite3.Row]:
    args: list[Any] = [start.isoformat(), end.isoformat(), currency]
    condition = ""
    if account_key is not None:
        condition = " AND t.account_key = ?"
        args.append(account_key)
    return list(
        service.conn.execute(
            "SELECT t.category_key AS category_key,"
            " SUM(ledger_minor(t.amount_minor, t.amount, t.currency)) AS amount, COUNT(*) AS row_count"
            " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
            " WHERE t.date BETWEEN ? AND ? AND t.currency = ?"
            " AND t.transaction_type IN ('expense','loan_interest_payment')"
            " AND a.bucket <> 'investment'" + condition +
            " GROUP BY t.category_key",
            tuple(args),
        )
    )


# ---------------------------------------------------------------------------
# overview
# ---------------------------------------------------------------------------
def _kpi_range(service: "LedgerService", start: date, end: date) -> dict[str, tuple[int, int]]:
    rows = service.conn.execute(
        "SELECT t.currency AS currency,"
        " COALESCE(SUM(CASE WHEN t.transaction_type = 'income'"
        " THEN ledger_minor(t.amount_minor, t.amount, t.currency) ELSE 0 END), 0) AS income,"
        " COALESCE(SUM(CASE WHEN t.transaction_type IN ('expense','loan_interest_payment')"
        " THEN ledger_minor(t.amount_minor, t.amount, t.currency) ELSE 0 END), 0) AS expense"
        " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
        " WHERE t.date BETWEEN ? AND ? AND a.bucket <> 'investment'"
        " GROUP BY t.currency ORDER BY t.currency",
        (start.isoformat(), end.isoformat()),
    )
    return {
        str(row["currency"]): (int(row["income"] or 0), int(row["expense"] or 0))
        for row in rows
    }


def _expense_range(service: "LedgerService", start: date, end: date, *, currency: str = "TWD") -> int:
    row = service.conn.execute(
        "SELECT COALESCE(SUM(ledger_minor(t.amount_minor, t.amount, t.currency)), 0) AS total"
        " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
        " WHERE t.date BETWEEN ? AND ? AND t.currency = ?"
        " AND t.transaction_type IN ('expense','loan_interest_payment')"
        " AND a.bucket <> 'investment'",
        (start.isoformat(), end.isoformat(), currency),
    ).fetchone()
    return int(row["total"] or 0)


def _delta(service: "LedgerService", current_minor: int, previous_minor: int, currency: str = "TWD") -> dict[str, Any]:
    change = current_minor - previous_minor
    ratio = None
    if previous_minor != 0:
        ratio = round(float(Decimal(change) / Decimal(previous_minor)), 6)
    exponent = service.meta.exponent(currency)
    return {
        "previous": format_minor(previous_minor, exponent),
        "change": format_minor(change, exponent),
        "change_ratio": ratio,
    }


def _budget_line(service: "LedgerService", *, currency: str, category_key: str | None, name: str, limit_minor: int, used_minor: int, rollover: bool, elapsed_days: int, total_days: int, projected: str) -> dict[str, Any]:
    remaining = limit_minor - used_minor
    if limit_minor:
        ratio = used_minor / limit_minor
        status = "ok" if ratio < 0.8 else ("warning" if ratio < 1 else "over")
    else:
        # A zero limit cannot produce a ratio.  Spending against it is over
        # budget by definition; no spending is the only "ok" case.  Reporting
        # ratio 0.0 with status "ok" for a used amount (the pre-1C behaviour)
        # would hide the overrun.
        ratio = 1.0 if used_minor else 0.0
        status = "over" if used_minor else "ok"
    exponent = service.meta.exponent(currency)
    return {
        "category_key": category_key,
        "name": name,
        "limit": format_minor(limit_minor, exponent),
        "used": format_minor(used_minor, exponent),
        "remaining": format_minor(remaining, exponent),
        "ratio": round(ratio, 6),
        "status": status,
        "projected": projected,
        "rollover": rollover,
    }


def _budget_used_minor(
    service: "LedgerService", year: int, month: int, category_key: str | None
) -> int:
    """TECH-SPEC §6.2 ``used`` for one budget line.

    - ``projects.count_in_monthly_budget = 0`` transactions never count.
    - The numerator stops at the query clock / today: a transaction later today
      is not "used" yet and a month that has not started has no used amount.
    - The account-bucket and currency scope is the same as the KPI expense.
    """

    start = month_start(year, month)
    end = month_end(year, month)
    actual_end = min(end, service.now.date())
    if actual_end < start:
        return 0
    args: list[Any] = [start.isoformat(), actual_end.isoformat(), service.now_instant]
    condition = ""
    if category_key is not None:
        keys = service.meta.descendants(category_key)
        condition = " AND t.category_key IN (" + ",".join("?" for _ in keys) + ")"
        args.extend(keys)
    row = service.conn.execute(
        "SELECT COALESCE(SUM(ledger_minor(t.amount_minor, t.amount, t.currency)), 0) AS total"
        " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
        " LEFT JOIN projects p ON p.project_id = t.project_id"
        " WHERE t.date BETWEEN ? AND ? AND t.currency = 'TWD'"
        " AND t.transaction_type IN ('expense','loan_interest_payment')"
        " AND a.bucket <> 'investment'"
        " AND COALESCE(p.count_in_monthly_budget, 1) <> 0"
        " AND ledger_instant(t.timestamp) <= ?" + condition,
        tuple(args),
    ).fetchone()
    return int(row["total"] or 0)


def _budget_summary(service: "LedgerService", year: int, month: int) -> dict[str, Any] | None:
    month_text = f"{year:04d}-{month:02d}"
    # Every budget row is loaded once; ``row_for`` then picks the newest
    # ``effective_from <=`` month per category, which is also what the rollover
    # chain needs for the months it looks back at.
    by_key: dict[str | None, list[sqlite3.Row]] = {}
    for row in service.conn.execute(
        "SELECT * FROM budgets WHERE currency = 'TWD'"
        " ORDER BY effective_from DESC, created_at DESC"
    ):
        by_key.setdefault(row["category_key"], []).append(row)

    def row_for(category_key: str | None, at_year: int, at_month: int) -> sqlite3.Row | None:
        month_key = f"{at_year:04d}-{at_month:02d}"
        for row in by_key.get(category_key, ()):
            if str(row["effective_from"]) <= month_key:
                return row
        return None

    keys = [key for key in by_key if row_for(key, year, month) is not None]
    if not keys:
        return None

    used_cache: dict[tuple[int, int, str | None], int] = {}
    limit_cache: dict[tuple[int, int, str | None], int | None] = {}

    def used_at(at_year: int, at_month: int, category_key: str | None) -> int:
        cache_key = (at_year, at_month, category_key)
        if cache_key not in used_cache:
            used_cache[cache_key] = _budget_used_minor(service, at_year, at_month, category_key)
        return used_cache[cache_key]

    def limit_at(
        at_year: int, at_month: int, category_key: str | None, depth: int = 0
    ) -> int | None:
        """Budget limit for one month, applying §6.2 rollover.

        ``rollover=1`` adds the previous month's positive remaining amount.
        The chain is bounded to ``ROLLOVER_LOOKBACK_MONTHS`` prior months so a
        long-lived category cannot make one request walk an unbounded history.
        """

        cache_key = (at_year, at_month, category_key)
        if cache_key in limit_cache:
            return limit_cache[cache_key]
        row = row_for(category_key, at_year, at_month)
        if row is None:
            limit_cache[cache_key] = None
            return None
        limit = int(row["amount_minor"] or 0)
        if bool(row["rollover"]) and depth < ROLLOVER_LOOKBACK_MONTHS:
            prev_year, prev_month = shift_month(at_year, at_month, -1)
            previous_limit = limit_at(prev_year, prev_month, category_key, depth + 1)
            if previous_limit is not None:
                limit += max(0, previous_limit - used_at(prev_year, prev_month, category_key))
        limit_cache[cache_key] = limit
        return limit

    start = month_start(year, month)
    end = month_end(year, month)
    today = service.now.date()
    total_days = end.day
    if end < today:
        elapsed = total_days
    elif start > today:
        elapsed = 0
    else:
        elapsed = today.day

    lines = []
    total_line = None
    for category_key in sorted(keys, key=lambda item: (item is None, item or "")):
        limit_minor = limit_at(year, month, category_key)
        assert limit_minor is not None
        used_minor = used_at(year, month, category_key)
        # §6.2 月底預估 = used ÷ elapsed × total, as one Decimal division so the
        # fraction of a minor unit is not floored away before formatting.
        projected = (
            divide_minor(used_minor * total_days, elapsed, service.meta.exponent("TWD"))
            if elapsed > 0
            else format_minor(used_minor, service.meta.exponent("TWD"))
        )
        if category_key is None:
            name = "月總預算"
        else:
            info = service.meta.categories.get(str(category_key))
            name = info.name if info else str(category_key)
        line = _budget_line(
            service,
            currency="TWD",
            category_key=str(category_key) if category_key is not None else None,
            name=name,
            limit_minor=limit_minor,
            used_minor=used_minor,
            rollover=bool(row_for(category_key, year, month)["rollover"]),  # type: ignore[index]
            elapsed_days=elapsed,
            total_days=total_days,
            projected=projected,
        )
        if category_key is None:
            total_line = line
        else:
            lines.append(line)

    return {
        "month": month_text,
        "currency": "TWD",
        "total": total_line,
        "total_is_sum_of_categories": total_line is None,
        "lines": lines,
    }


def _series_points(service: "LedgerService", year: int, month: int) -> list[dict[str, Any]]:
    start = month_start(year, month)
    end = month_end(year, month)
    exponent = service.meta.exponent("TWD")
    rows = service.conn.execute(
        "SELECT t.date AS date, t.currency AS currency,"
        " COALESCE(SUM(CASE WHEN t.transaction_type = 'income'"
        " THEN ledger_minor(t.amount_minor, t.amount, t.currency) ELSE 0 END), 0) AS income,"
        " COALESCE(SUM(CASE WHEN t.transaction_type IN ('expense','loan_interest_payment')"
        " THEN ledger_minor(t.amount_minor, t.amount, t.currency) ELSE 0 END), 0) AS expense"
        " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
        " WHERE t.date BETWEEN ? AND ? AND a.bucket <> 'investment' AND t.currency = 'TWD'"
        " GROUP BY t.date, t.currency",
        (start.isoformat(), end.isoformat()),
    )
    by_day = {str(row["date"]): (int(row["income"] or 0), int(row["expense"] or 0)) for row in rows}
    points = []
    cumulative = 0
    for day in range(1, days_in_month(year, month) + 1):
        iso = date(year, month, day).isoformat()
        income, expense = by_day.get(iso, (0, 0))
        cumulative += expense
        points.append(
            {
                "date": iso,
                "income": format_minor(income, exponent),
                "expense": format_minor(expense, exponent),
                "cumulative_expense": format_minor(cumulative, exponent),
            }
        )
    return points


def effective_project_status(stored: str, start: date, end: date, today: date) -> str:
    """TECH-SPEC §6.3: ``planned`` → ``active`` → ``closed`` is computed on read.

    ``archived`` is a user decision, never derived: a project the user archived
    stays archived whatever its dates say.
    """

    status = str(stored)
    if status == "archived":
        return "archived"
    if status == "planned" and today >= start:
        status = "active"
    if status == "active" and today > end:
        status = "closed"
    return status


def _project_payload(service: "LedgerService", row: sqlite3.Row, *, today: date) -> dict[str, Any]:
    project_id = str(row["project_id"])
    start = date.fromisoformat(str(row["start_date"])[:10])
    end = date.fromisoformat(str(row["end_date"])[:10])
    status = effective_project_status(str(row["status"]), start, end, today)

    budget_rows = list(
        service.conn.execute(
            "SELECT currency, category_key, amount_minor FROM project_budgets WHERE project_id = ?",
            (project_id,),
        )
    )
    by_currency: dict[str, dict[str, Any]] = {}
    for budget in budget_rows:
        currency = str(budget["currency"])
        entry = by_currency.setdefault(currency, {"total": 0, "has_total": False, "by_category": []})
        if budget["category_key"] is None:
            entry["total"] = int(budget["amount_minor"] or 0)
            entry["has_total"] = True
        else:
            entry["by_category"].append(
                {"category_key": str(budget["category_key"]), "amount": format_minor(int(budget["amount_minor"] or 0), service.meta.exponent(currency))}
            )

    # §6.3 已花 = Σ 支出 where project_id.  The transaction's own date is *not*
    # part of the definition: an expense assigned to the project before its
    # start (or after its end) is still that project's spend, and the database
    # imposes no such restriction.  The project dates keep driving the status,
    # ``days_total`` and ``days_left`` below (review ``t_e99b40fb`` P1-2).
    spent_rows = service.conn.execute(
        "SELECT currency, COALESCE(SUM(ledger_minor(amount_minor, amount, currency)), 0) AS total"
        " FROM transactions"
        " WHERE project_id = ? AND transaction_type IN ('expense','loan_interest_payment')"
        " GROUP BY currency",
        (project_id,),
    )
    spent = {
        str(item["currency"]): int(item["total"] or 0) for item in spent_rows
    }
    currencies = sorted(set(by_currency) | set(spent))
    budgets_payload = []
    spent_payload = {}
    remaining_payload = {}
    total_by_currency: dict[str, int] = {}
    for currency in currencies:
        entry = by_currency.get(currency)
        total_minor = int(entry["total"]) if entry and entry["has_total"] else 0
        total_by_currency[currency] = total_minor
        budgets_payload.append(
            {
                "currency": currency,
                "total": format_minor(total_minor, service.meta.exponent(currency)) if entry and entry["has_total"] else None,
                "by_category": entry["by_category"] if entry else [],
            }
        )
        spent_payload[currency] = format_minor(spent.get(currency, 0), service.meta.exponent(currency))
        remaining_payload[currency] = format_minor(
            total_minor - spent.get(currency, 0), service.meta.exponent(currency)
        )

    days_total = (end - start).days + 1
    if today < start:
        days_left = days_total
    elif today > end:
        days_left = 0
    else:
        days_left = (end - today).days + 1
    per_day = None
    if status != "closed" and days_left > 0:
        per_day = {
            currency: divide_minor(
                total_by_currency.get(currency, 0) - spent.get(currency, 0),
                days_left,
                service.meta.exponent(currency),
            )
            for currency in currencies
        }

    return {
        "project_id": project_id,
        "name": str(row["name"]),
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "status": status,
        "count_in_monthly_budget": bool(row["count_in_monthly_budget"]),
        "budgets": budgets_payload,
        "spent": spent_payload,
        "remaining": remaining_payload,
        "per_day_available": per_day,
        "days_total": days_total,
        "days_left": days_left,
        "note": row["note"],
    }


def _project_rows(
    service: "LedgerService", statuses: tuple[str, ...] | None = ("planned", "active")
) -> list[dict[str, Any]]:
    """Projects with their read-time ``effective_status``.

    ``statuses=None`` keeps every project (for ``/projects``); the overview
    keeps its planned+active slice.
    """

    today = service.now.date()
    result = []
    for row in service.conn.execute("SELECT * FROM projects ORDER BY start_date, project_id"):
        payload = _project_payload(service, row, today=today)
        if statuses is not None and payload["status"] not in statuses:
            continue
        result.append(payload)
    return result


def _shift_date_months(value: date, delta: int) -> date:
    year, month = shift_month(value.year, value.month, delta)
    return date(year, month, min(value.day, days_in_month(year, month)))


def account_balance_at(service: "LedgerService", account: AccountInfo, when: date) -> int | None:
    """§6.1 ``balance(account, t)`` at the end of ``when`` (Asia/Taipei)."""

    if not account.opening_date:
        return None
    start = f"{str(account.opening_date)[:10]}T00:00:00+08:00"
    row = service.conn.execute(
        "SELECT COALESCE(SUM(ledger_minor(signed_amount_minor, signed_amount, currency)), 0) AS total"
        " FROM transactions WHERE account_key = ? AND currency = ?"
        " AND ledger_instant(timestamp) >= ? AND ledger_instant(timestamp) <= ?",
        (account.key, account.currency, instant_key(start), instant_key(day_end_iso(when))),
    ).fetchone()
    return int(account.opening_balance_minor or 0) + int(row["total"] or 0)


def _monthly_gain_minor(
    service: "LedgerService",
    row: sqlite3.Row,
    *,
    account: AccountInfo | None,
    current_minor: int,
    today: date,
) -> Decimal:
    """Average monthly increase over the last three months (§6.4 預計達成日)."""

    reference = _shift_date_months(today, -3)
    if account is not None:
        earlier = account_balance_at(service, account, reference)
        if earlier is None:
            return Decimal(0)
        return Decimal(current_minor - earlier) / Decimal(3)
    total = service.conn.execute(
        "SELECT COALESCE(SUM(amount_minor), 0) FROM savings_goal_entries"
        " WHERE goal_id = ? AND entry_date > ? AND entry_date <= ?",
        (str(row["goal_id"]), reference.isoformat(), today.isoformat()),
    ).fetchone()[0]
    return Decimal(int(total or 0)) / Decimal(3)


def _goal_payload(service: "LedgerService", row: sqlite3.Row, *, snapshots: dict[str, sqlite3.Row], today: date) -> dict[str, Any]:
    goal_id = str(row["goal_id"])
    currency = str(row["currency"])
    exponent = service.meta.exponent(currency)
    target_minor = int(row["target_minor"] or 0)
    account: AccountInfo | None = None
    if row["progress_mode"] == "linked_account" and row["linked_account_key"]:
        account = service.meta.accounts.get(str(row["linked_account_key"]))
        current_minor = 0
        # F-8 (review t_c69a35ec P1-1): the goal's currency is the unit of
        # ``target``/``current``.  Reading an account of another currency
        # with the goal's exponent re-labels the number (JPY 1000 minor -> TWD
        # 10) and converting is forbidden, so the value fails closed.
        # ``current`` stays a string in the goal's own currency; 0 means
        # "no account-currency value available", not an observed balance.
        if account is not None and account.currency == currency:
            computed = computed_balance_minor(service, account)
            current_minor = computed if computed is not None else (snapshot_minor(service, account, snapshots.get(account.key)) or 0)
    else:
        current_minor = int(row["start_minor"] or 0) + int(
            service.conn.execute(
                "SELECT COALESCE(SUM(amount_minor), 0) FROM savings_goal_entries WHERE goal_id = ?",
                (goal_id,),
            ).fetchone()[0]
            or 0
        )
    progress = round(min(1.0, current_minor / target_minor), 6) if target_minor > 0 else 0.0
    deadline = None
    deadline_date = None
    monthly_required = None
    if row["deadline"]:
        deadline_date = date.fromisoformat(str(row["deadline"])[:10])
        deadline = deadline_date.isoformat()
        days_left = max(0, (deadline_date - today).days)
        months = max(1, math.ceil(days_left / 30.4375))
        required = max(0, target_minor - current_minor)
        monthly_required = (
            divide_minor(required, months, exponent)
            if months
            else format_minor(required, exponent)
        )

    projected = None
    if target_minor > 0:
        if current_minor >= target_minor:
            projected = today.isoformat()
        else:
            gain = _monthly_gain_minor(
                service, row, account=account, current_minor=current_minor, today=today
            )
            if gain > 0:
                months_needed = int(math.ceil(Decimal(target_minor - current_minor) / gain))
                projected = _shift_date_months(today, max(1, months_needed)).isoformat()

    is_behind = bool(
        deadline_date is not None
        and current_minor < target_minor
        and (projected is None or date.fromisoformat(projected) > deadline_date)
    )
    return {
        "goal_id": goal_id,
        "name": str(row["name"]),
        "currency": currency,
        "target": format_minor(target_minor, exponent),
        "current": format_minor(current_minor, exponent),
        "progress": progress,
        "start_date": str(row["start_date"])[:10],
        "deadline": deadline,
        "progress_mode": str(row["progress_mode"]),
        "linked_account_key": row["linked_account_key"],
        "monthly_required": monthly_required,
        "projected_date": projected,
        "is_behind": is_behind,
        "status": str(row["status"]),
        "note": row["note"],
    }


def _goal_rows(service: "LedgerService", statuses: tuple[str, ...] | None = ("active",)) -> list[dict[str, Any]]:
    snapshots = latest_snapshots(service.conn)
    today = service.now.date()
    result = []
    for row in service.conn.execute(
        "SELECT * FROM savings_goals"
        " ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'achieved' THEN 1 ELSE 2 END,"
        " start_date, goal_id"
    ):
        if statuses is not None and str(row["status"]) not in statuses:
            continue
        result.append(_goal_payload(service, row, snapshots=snapshots, today=today))
    return result


def _goals(service: "LedgerService") -> list[dict[str, Any]]:
    """The overview's goal list: active goals only (§2.7)."""

    return _goal_rows(service, ("active",))


def _alerts(service: "LedgerService", budget: dict[str, Any] | None, snapshots: dict[str, sqlite3.Row]) -> list[dict[str, Any]]:
    alerts: list[dict[str, Any]] = []
    today = service.now.date()
    for account in service.meta.accounts.values():
        if not account.is_active or account.group == "investment":
            continue
        last = service.conn.execute(
            "SELECT as_of FROM reconciliations WHERE account_key = ?"
            " ORDER BY ledger_instant(as_of) DESC, created_at DESC, reconciliation_id DESC LIMIT 1",
            (account.key,),
        ).fetchone()
        if last is None:
            continue
        try:
            # Same exact instant rule as ``account_summary``: the reminder is
            # measured on the Asia/Taipei date of the instant, not on the
            # first ten characters of a mixed-offset string.
            days = (today - date.fromisoformat(normalize_datetime(last["as_of"])[:10])).days
        except (DateFormatError, ValueError):
            continue
        if days > account.reconcile_reminder_days:
            alerts.append(
                {
                    "type": "reconcile_due",
                    "account_key": account.key,
                    "account_name": account.name,
                    "days": days,
                }
            )

    start = (today - timedelta(days=29)).isoformat()
    row = service.conn.execute(
        "SELECT COUNT(*) AS c FROM transactions WHERE date BETWEEN ? AND ?"
        " AND (category_key IS NULL OR category_key = 'other')",
        (start, today.isoformat()),
    ).fetchone()
    count = int(row["c"] or 0)
    if count > 0:
        alerts.append({"type": "uncategorized", "count": count})

    for item in service.conn.execute(
        "SELECT ro.rule_id, ro.due_date, rr.name, rr.template_json"
        " FROM recurring_occurrences ro JOIN recurring_rules rr ON rr.rule_id = ro.rule_id"
        " WHERE ro.status = 'pending' AND ro.due_date <= ? ORDER BY ro.due_date, ro.rule_id",
        ((today + timedelta(days=1)).isoformat(),),
    ):
        try:
            template = json.loads(item["template_json"])
        except (TypeError, json.JSONDecodeError):
            template = {}
        amount = "0"
        currency = "TWD"
        if isinstance(template, dict):
            amount = str(template.get("amount", "0"))
            currency = str(template.get("currency", "TWD"))
        alerts.append(
            {
                "type": "recurring_due",
                "rule_id": str(item["rule_id"]),
                "name": str(item["name"]),
                "due_date": str(item["due_date"])[:10],
                "amount": money(amount, currency),
            }
        )

    if budget is not None:
        for line in budget["lines"]:
            if line["status"] in ("warning", "over"):
                alerts.append(
                    {
                        "type": "budget_warning" if line["status"] == "warning" else "budget_over",
                        "category_key": line["category_key"],
                        "name": line["name"],
                        "ratio": line["ratio"],
                    }
                )

    for account in service.meta.accounts.values():
        if not account.is_active or account.group != "credit_card":
            continue
        computed = computed_balance_minor(service, account)
        snapshot = snapshots.get(account.key)
        info = credit_card_info(service, account, computed, snapshot)
        statement = info["current_statement"] if info else None
        if not statement or not statement["due_date"]:
            continue
        days = statement["days_until_due"]
        if days is not None and 0 <= days <= 3 and not statement["is_paid_off"]:
            alerts.append(
                {
                    "type": "card_due",
                    "account_key": account.key,
                    "name": account.name,
                    "due_date": statement["due_date"],
                    "amount": statement["amount"],
                }
            )

    missing = sum(
        1
        for account in service.meta.accounts.values()
        if account.is_active and not account.opening_date
    )
    if missing > 0:
        alerts.append({"type": "opening_missing", "count": missing})
    return alerts


def overview(service: "LedgerService", params: QueryParams) -> dict[str, Any]:
    month_text = params.month("month", default=f"{service.now.year:04d}-{service.now.month:02d}")
    assert month_text is not None
    year, month = int(month_text[:4]), int(month_text[5:7])
    start = month_start(year, month)
    end = month_end(year, month)
    today = service.now.date()
    period_end = min(today, end)

    current = _kpi_range(service, start, period_end)
    income: dict[str, str] = {}
    expense: dict[str, str] = {}
    net: dict[str, str] = {}
    for currency, (income_minor, expense_minor) in current.items():
        exponent = service.meta.exponent(currency)
        income[currency] = format_minor(income_minor, exponent)
        expense[currency] = format_minor(expense_minor, exponent)
        net[currency] = format_minor(income_minor - expense_minor, exponent)

    days_elapsed = (period_end - start).days + 1
    prev_year, prev_month = shift_month(year, month, -1)
    prev_start = month_start(prev_year, prev_month)
    prev_end = min(month_end(prev_year, prev_month), prev_start + timedelta(days=days_elapsed - 1))
    previous = _kpi_range(service, prev_start, prev_end)
    prev_income, prev_expense = previous.get("TWD", (0, 0))
    curr_income, curr_expense = current.get("TWD", (0, 0))
    savings_rate = None
    if curr_income:
        savings_rate = round(float(Decimal(curr_income - curr_expense) / Decimal(curr_income)), 6)

    kpi = {
        "income": income,
        "expense": expense,
        "net": net,
        "savings_rate": savings_rate,
        "compare": {
            "income": _delta(service, curr_income, prev_income),
            "expense": _delta(service, curr_expense, prev_expense),
            "net": _delta(service, curr_income - curr_expense, prev_income - prev_expense),
        },
    }

    today_expense = _expense_range(service, today, today)
    average_start = today - timedelta(days=29)
    average_total = _expense_range(service, average_start, today)
    daily_average = Decimal(average_total) / Decimal(30)
    twd_exponent = service.meta.exponent("TWD")
    vs_daily = (Decimal(today_expense) - daily_average).scaleb(-twd_exponent)

    this_week_start = week_start(today)
    this_week_expense = _expense_range(service, this_week_start, today)
    previous_weeks: list[int] = []
    for index in range(1, 5):
        week_end = this_week_start - timedelta(days=7 * (index - 1) + 1)
        week_begin = week_end - timedelta(days=6)
        previous_weeks.append(_expense_range(service, week_begin, week_end))
    weekly_average = Decimal(sum(previous_weeks)) / Decimal(4) if previous_weeks else Decimal(0)
    vs_weekly = (Decimal(this_week_expense) - weekly_average).scaleb(-twd_exponent)

    budget = _budget_summary(service, year, month)
    snapshots = latest_snapshots(service.conn)
    totals, investments = totals_and_investments(service, snapshots)

    recent_rows = list(
        service.conn.execute(
            "SELECT t.*, a.display_name AS account_name, a.account_group AS account_group,"
            " c.display_name AS category_name, c.parent_category AS category_parent, c.icon AS category_icon,"
            " p.name AS project_name"
            " FROM transactions t LEFT JOIN accounts a ON a.account_key = t.account_key"
            " LEFT JOIN categories c ON c.category_key = t.category_key"
            " LEFT JOIN projects p ON p.project_id = t.project_id"
            " ORDER BY t.timestamp DESC, t.id DESC LIMIT 10"
        )
    )
    tags_by_transaction, counterpart_by_transaction, fee_by_id = service._page_extras(recent_rows)
    recent = [
        serialize_transaction(
            row,
            service.meta,
            tags=tags_by_transaction.get(int(row["id"]), []),
            counterpart=counterpart_by_transaction.get(int(row["id"])),
            fee=fee_by_id.get(int(row["fee_of_transaction_id"]) if row["fee_of_transaction_id"] else -1),
        )
        for row in recent_rows
    ]

    return {
        "month": month_text,
        "kpi": kpi,
        "today": {
            "expense": format_minor(today_expense, twd_exponent),
            "vs_daily_average": format_decimal(vs_daily, twd_exponent),
        },
        "this_week": {
            "expense": format_minor(this_week_expense, twd_exponent),
            "vs_weekly_average": format_decimal(vs_weekly, twd_exponent),
        },
        "budget": budget,
        "series": _series_points(service, year, month),
        "categories": category_slices(
            service,
            _expense_category_rows(service, start, period_end),
            exponent=twd_exponent,
        ),
        "projects": _project_rows(service),
        "goals": _goals(service),
        "accounts": {"totals": totals, "investments": investments},
        "recent": recent,
        "alerts": _alerts(service, budget, snapshots),
        "generated_at": normalize_datetime(service.now.isoformat()),
    }


# ---------------------------------------------------------------------------
# account detail / balance series / delete preview / opening
# ---------------------------------------------------------------------------
def _account_or_404(service: "LedgerService", key: str) -> AccountInfo:
    account = service.meta.accounts.get(key)
    if account is None:
        raise ApiError("NOT_FOUND", "找不到這個帳戶")
    return account


def account_detail(service: "LedgerService", key: str, params: QueryParams) -> dict[str, Any]:
    account = _account_or_404(service, key)
    today = service.now.date()
    default_from = month_start(today.year, today.month).isoformat()
    default_to = today.isoformat()
    from_text = params.date("from", default=default_from)
    to_text = params.date("to", default=default_to)
    assert from_text and to_text
    ensure_range(from_text, to_text)
    start = date.fromisoformat(from_text)
    end = date.fromisoformat(to_text)

    snapshots = latest_snapshots(service.conn)
    summary = account_summary(
        service,
        account,
        snapshots,
        month_start_date=month_start(today.year, today.month),
        month_end_date=month_end(today.year, today.month),
    )
    rows = list(
        service.conn.execute(
            "SELECT category_key, SUM(ledger_minor(amount_minor, amount, currency)) AS amount,"
            " COUNT(*) AS row_count"
            " FROM transactions WHERE account_key = ? AND currency = ? AND date BETWEEN ? AND ?"
            " AND transaction_type IN ('expense','loan_interest_payment')"
            " GROUP BY category_key",
            (account.key, account.currency, start.isoformat(), end.isoformat()),
        )
    )
    top_categories = category_slices(
        service, rows, exponent=service.meta.exponent(account.currency)
    )

    flow = service.conn.execute(
        "SELECT"
        " COALESCE(SUM(CASE WHEN ledger_minor(signed_amount_minor, signed_amount, currency) > 0"
        " THEN ledger_minor(signed_amount_minor, signed_amount, currency) ELSE 0 END), 0) AS inflow,"
        " COALESCE(SUM(CASE WHEN ledger_minor(signed_amount_minor, signed_amount, currency) < 0"
        " THEN -ledger_minor(signed_amount_minor, signed_amount, currency) ELSE 0 END), 0) AS outflow"
        " FROM transactions WHERE account_key = ? AND currency = ? AND date BETWEEN ? AND ?",
        (account.key, account.currency, start.isoformat(), end.isoformat()),
    ).fetchone()
    summary["top_categories"] = top_categories
    summary["period"] = {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "inflow": money_minor(int(flow["inflow"] or 0), account.currency, service.meta),
        "outflow": money_minor(int(flow["outflow"] or 0), account.currency, service.meta),
    }
    return summary


def _periods(start: date, end: date, granularity: str) -> list[tuple[date, date]]:
    result: list[tuple[date, date]] = []
    if granularity == "day":
        current = start
        while current <= end:
            result.append((current, current))
            current += timedelta(days=1)
    elif granularity == "week":
        current = week_start(start)
        while current <= end:
            result.append((current, min(current + timedelta(days=6), end)))
            current += timedelta(days=7)
    else:
        current = month_start(start.year, start.month)
        while current <= end:
            last = month_end(current.year, current.month)
            result.append((current, min(last, end)))
            year, month = shift_month(current.year, current.month, 1)
            current = month_start(year, month)
    return result


def balance_series(service: "LedgerService", key: str, params: QueryParams) -> dict[str, Any]:
    account = _account_or_404(service, key)
    from_text = params.date("from", required=True)
    to_text = params.date("to", required=True)
    granularity = params.enum("granularity", ("day", "week", "month"), None)
    if granularity is None:
        raise validation_error({"granularity": ["此欄位為必填"]})
    assert from_text and to_text
    ensure_range(from_text, to_text)
    start = date.fromisoformat(from_text)
    end = date.fromisoformat(to_text)

    reconciliations = []
    for row in service.conn.execute(
        "SELECT as_of, actual_minor, currency FROM reconciliations"
        " WHERE account_key = ? AND currency = ?"
        " ORDER BY ledger_instant(as_of), created_at, reconciliation_id",
        (account.key, account.currency),
    ):
        try:
            as_of = normalize_datetime(row["as_of"])
        except DateFormatError:
            continue
        # R4a P1-2: the point belongs to the Asia/Taipei date of its instant.
        # Filtering ``substr(as_of, 1, 10)`` in SQL attributed a 2026-01-01
        # 18:00Z point to Jan 1 although it is Jan 2 in Taipei (and kept rows
        # whose stored text looked in range but whose instant is not).
        if not start <= date.fromisoformat(as_of[:10]) <= end:
            continue
        reconciliations.append(
            {
                "as_of": as_of,
                # Only an account-currency point can be shown without a
                # currency label.  A reconciliation in another currency is
                # neither converted nor mislabelled; it is omitted (F-8).
                "actual": format_minor(
                    int(row["actual_minor"] or 0),
                    service.meta.exponent(account.currency),
                ),
            }
        )

    opening_at = (
        f"{str(account.opening_date)[:10]}T00:00:00+08:00" if account.opening_date else None
    )
    points: list[dict[str, Any]] = []
    if account.opening_date:
        opening_start = date_start = f"{str(account.opening_date)[:10]}T00:00:00+08:00"
        daily: dict[str, int] = {}
        for row in service.conn.execute(
            "SELECT date, COALESCE(SUM(ledger_minor(signed_amount_minor, signed_amount, currency)), 0) AS total"
            " FROM transactions WHERE account_key = ? AND currency = ?"
            " AND ledger_instant(timestamp) >= ?"
            " GROUP BY date ORDER BY date",
            (account.key, account.currency, instant_key(opening_start)),
        ):
            daily[str(row["date"])] = int(row["total"] or 0)
        running = int(account.opening_balance_minor or 0)
        consumed_until: str | None = None
        ordered_days = sorted(daily)
        index = 0
        for period_start, period_end in _periods(start, end, granularity):
            while index < len(ordered_days) and ordered_days[index] <= period_end.isoformat():
                running += daily[ordered_days[index]]
                consumed_until = ordered_days[index]
                index += 1
            points.append(
                {
                    "date": period_start.isoformat(),
                    "balance": format_minor(running, service.meta.exponent(account.currency)),
                }
            )

    return {
        "points": points,
        "reconciliations": reconciliations,
        "opening_at": opening_at,
    }


def delete_preview(service: "LedgerService", key: str) -> dict[str, Any]:
    account = _account_or_404(service, key)
    transaction_count = int(
        service.conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE account_key = ?", (account.key,)
        ).fetchone()[0]
    )
    transfer_groups = int(
        service.conn.execute(
            "SELECT COUNT(DISTINCT transfer_group_id) FROM transactions"
            " WHERE account_key = ? AND transfer_group_id IS NOT NULL",
            (account.key,),
        ).fetchone()[0]
    )
    reconciliations = int(
        service.conn.execute(
            "SELECT COUNT(*) FROM reconciliations WHERE account_key = ?", (account.key,)
        ).fetchone()[0]
    )
    snapshots = int(
        service.conn.execute(
            "SELECT COUNT(*) FROM balance_snapshots WHERE account_key = ?", (account.key,)
        ).fetchone()[0]
    )
    goals = [
        str(row["goal_id"])
        for row in service.conn.execute(
            "SELECT goal_id FROM savings_goals WHERE linked_account_key = ? ORDER BY goal_id",
            (account.key,),
        )
    ]
    recurring: list[str] = []
    for row in service.conn.execute("SELECT rule_id, template_json FROM recurring_rules ORDER BY rule_id"):
        try:
            template = json.loads(row["template_json"])
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(template, dict):
            continue
        if account.key in {
            template.get("account_key"),
            template.get("from_account_key"),
            template.get("to_account_key"),
        }:
            recurring.append(str(row["rule_id"]))
    loans = [
        str(row["loan_key"])
        for row in service.conn.execute(
            "SELECT loan_key FROM loans WHERE linked_account_key = ? ORDER BY loan_key",
            (account.key,),
        )
    ]

    merge_targets = [
        candidate.key
        for candidate in sorted(
            service.meta.accounts.values(), key=lambda item: (item.sort_order, item.name, item.key)
        )
        if candidate.is_active
        and candidate.key != account.key
        and candidate.currency == account.currency
        and candidate.is_liability == account.is_liability
    ]

    allowed = []
    if transaction_count == 0 and reconciliations == 0 and snapshots == 0 and not (goals or recurring or loans):
        allowed.append("empty")
    if merge_targets:
        allowed.append("merge")
    if not loans:
        allowed.append("with_transactions")

    return {
        "transactions": transaction_count,
        "transfer_groups": transfer_groups,
        "reconciliations": reconciliations,
        "snapshots": snapshots,
        "used_by": {"goals": goals, "recurring": recurring, "loans": loans},
        "allowed_modes": allowed,
        "merge_targets": merge_targets,
    }


def opening_wizard(service: "LedgerService") -> dict[str, Any]:
    snapshots = latest_snapshots(service.conn)
    accounts = []
    for account in sorted(
        service.meta.accounts.values(), key=lambda item: (item.sort_order, item.name, item.key)
    ):
        if not account.is_active:
            continue
        computed = computed_balance_minor(service, account)
        opening = None
        if account.opening_date:
            opening = {
                "amount": money_minor(
                    int(account.opening_balance_minor or 0), account.currency, service.meta
                ),
                "at": f"{str(account.opening_date)[:10]}T00:00:00+08:00",
            }
        accounts.append(
            {
                "account_key": account.key,
                "name": account.name,
                "group": account.group,
                "currency": account.currency,
                "latest_snapshot": latest_snapshot(service.meta, snapshots.get(account.key)),
                "opening": opening,
                "computed_now": money_minor(computed, account.currency, service.meta) if computed is not None else None,
                "is_liability": account.is_liability,
            }
        )
    return {"accounts": accounts}
