"""Budget, project, savings-goal, reconciliation and recurring read endpoints.

FRONTEND-CONTRACT §2.5/§2.6 define the shapes; TECH-SPEC §6.2/§6.3/§6.4 and
§10 define the calculations.  Everything is read-only: the v2 tables exist but
currently hold no rows, so each endpoint must still answer with the contract's
"empty but legal" value (an empty array, a ``null`` total, a summary with no
lines) instead of an error or an invented ``null``.
"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, TYPE_CHECKING

from .errors import ApiError
from .money import divide_minor, format_minor
from .params import QueryParams
from .reporting import (
    _budget_summary,
    _goal_payload,
    _project_payload,
    account_balance_at,
    category_slices,
    computed_balance_minor,
    latest_snapshots,
    snapshot_minor,
)
from .serialize import money, money_minor, serialize_transaction
from .timeutil import DateFormatError, days_in_month, month_end, month_start, normalize_datetime, shift_month

if TYPE_CHECKING:  # pragma: no cover
    from .service import LedgerService

PROJECT_STATUSES = ("planned", "active", "closed", "archived")
GOAL_STATUSES = ("active", "achieved", "archived")
EXPENSE_TYPES = ("expense", "loan_interest_payment")


# ---------------------------------------------------------------------------
# budgets
# ---------------------------------------------------------------------------
def budgets_response(service: "LedgerService", params: QueryParams) -> dict[str, Any]:
    """GET /api/ledger/budgets — always a BudgetSummary, never ``null``.

    ``BudgetSummary.total`` is ``null`` when no month total is configured and
    ``lines`` is ``[]`` when nothing is configured at all; that is the
    contract's empty shape (FRONTEND-CONTRACT §2.5), not an error.
    """

    month_text = params.month("month", required=True)
    assert month_text is not None
    year, month = int(month_text[:4]), int(month_text[5:7])
    summary = _budget_summary(service, year, month)
    if summary is not None:
        return summary
    return {
        "month": month_text,
        "currency": "TWD",
        "total": None,
        "total_is_sum_of_categories": True,
        "lines": [],
    }


# ---------------------------------------------------------------------------
# projects
# ---------------------------------------------------------------------------
def projects_response(service: "LedgerService", params: QueryParams) -> dict[str, Any]:
    status = params.enum("status", PROJECT_STATUSES, None)
    statuses = (status,) if status is not None else None
    return {"rows": _project_rows_for(service, statuses)}


def _project_rows_for(
    service: "LedgerService", statuses: tuple[str, ...] | None
) -> list[dict[str, Any]]:
    from .reporting import _project_rows

    return _project_rows(service, statuses)


def _project_or_404(service: "LedgerService", project_id: str) -> sqlite3.Row:
    row = service.conn.execute(
        "SELECT * FROM projects WHERE project_id = ?", (project_id,)
    ).fetchone()
    if row is None:
        raise ApiError("NOT_FOUND", "找不到這個專案")
    return row


def project_detail(service: "LedgerService", project_id: str) -> dict[str, Any]:
    row = _project_or_404(service, project_id)
    today = service.now.date()
    payload = _project_payload(service, row, today=today)

    # §6.3 已花 is ``Σ 支出 where project_id``: the daily series, the category
    # breakdown and the closed summary all use that same family of rows, so an
    # expense assigned to the project outside its start/end dates is shown on
    # its own transaction date instead of disappearing (review t_e99b40fb P1-2).
    series_rows = service.conn.execute(
        "SELECT date, currency, COALESCE(SUM(ledger_minor(amount_minor, amount, currency)), 0) AS total"
        " FROM transactions WHERE project_id = ? AND transaction_type IN ('expense','loan_interest_payment')"
        " GROUP BY date, currency ORDER BY date, currency",
        (payload["project_id"],),
    )
    by_day: dict[str, dict[str, int]] = {}
    for item in series_rows:
        by_day.setdefault(str(item["date"]), {})[str(item["currency"])] = int(item["total"] or 0)
    series = [
        {
            "date": day,
            "amount": {
                currency: format_minor(amount, service.meta.exponent(currency))
                for currency, amount in sorted(currencies.items())
            },
        }
        for day, currencies in sorted(by_day.items())
    ]

    main_currency = _main_currency(service, payload["spent"])
    categories: list[dict[str, Any]] = []
    if main_currency is not None:
        exponent = service.meta.exponent(main_currency)
        categories = category_slices(
            service,
            list(
                service.conn.execute(
                    "SELECT category_key, SUM(ledger_minor(amount_minor, amount, currency)) AS amount,"
                    " COUNT(*) AS row_count"
                    " FROM transactions WHERE project_id = ? AND currency = ?"
                    " AND transaction_type IN ('expense','loan_interest_payment')"
                    " GROUP BY category_key",
                    (payload["project_id"], main_currency),
                )
            ),
            exponent=exponent,
        )

    summary = None
    if payload["status"] == "closed":
        summary = {
            "total": payload["spent"],
            "daily_average": {
                currency: _divide_minor(
                    int(Decimal(amount).scaleb(service.meta.exponent(currency))),
                    payload["days_total"],
                    service.meta.exponent(currency),
                )
                for currency, amount in payload["spent"].items()
            },
            "largest": _largest_expense(service, payload["project_id"], main_currency),
        }

    return {
        **payload,
        "series": series,
        "categories": categories,
        "summary": summary,
    }


def _main_currency(service: "LedgerService", spent: dict[str, str]) -> str | None:
    """The currency the project spent the most in (face value, never summed)."""

    best: tuple[Decimal, str] | None = None
    for currency, amount in spent.items():
        value = abs(Decimal(amount))
        if best is None or value > best[0]:
            best = (value, currency)
    return None if best is None else best[1]


def _divide_minor(minor: int, divisor: int, exponent: int) -> str:
    """Divide a minor amount and quantise once (``divide_minor`` with a guard)."""

    if divisor <= 0:
        return format_minor(0, exponent)
    return divide_minor(minor, divisor, exponent)


def _largest_expense(
    service: "LedgerService",
    project_id: str,
    currency: str | None,
) -> dict[str, Any] | None:
    condition = " AND t.currency = ?" if currency else ""
    args: list[Any] = [project_id]
    if currency:
        args.append(currency)
    row = service.conn.execute(
        "SELECT t.*, a.display_name AS account_name, a.account_group AS account_group,"
        " c.display_name AS category_name, c.parent_category AS category_parent,"
        " c.icon AS category_icon, p.name AS project_name"
        " FROM transactions t LEFT JOIN accounts a ON a.account_key = t.account_key"
        " LEFT JOIN categories c ON c.category_key = t.category_key"
        " LEFT JOIN projects p ON p.project_id = t.project_id"
        " WHERE t.project_id = ? AND t.transaction_type IN ('expense','loan_interest_payment')"
        + condition +
        " ORDER BY ledger_minor(t.amount_minor, t.amount, t.currency) DESC, t.id DESC LIMIT 1",
        tuple(args),
    ).fetchone()
    if row is None:
        return None
    tags_by_transaction, counterpart_by_transaction, fee_by_id = service._page_extras([row])
    return serialize_transaction(
        row,
        service.meta,
        tags=tags_by_transaction.get(int(row["id"]), []),
        counterpart=counterpart_by_transaction.get(int(row["id"])),
        fee=fee_by_id.get(
            int(row["fee_of_transaction_id"]) if row["fee_of_transaction_id"] else -1
        ),
    )


# ---------------------------------------------------------------------------
# savings goals
# ---------------------------------------------------------------------------
def goals_response(service: "LedgerService", params: QueryParams) -> dict[str, Any]:
    status = params.enum("status", GOAL_STATUSES, None)
    statuses = (status,) if status is not None else None
    return {"rows": _goal_rows_for(service, statuses)}


def _goal_rows_for(
    service: "LedgerService", statuses: tuple[str, ...] | None
) -> list[dict[str, Any]]:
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


def _goal_or_404(service: "LedgerService", goal_id: str) -> sqlite3.Row:
    row = service.conn.execute(
        "SELECT * FROM savings_goals WHERE goal_id = ?", (goal_id,)
    ).fetchone()
    if row is None:
        raise ApiError("NOT_FOUND", "找不到這個目標")
    return row


def goal_detail(service: "LedgerService", goal_id: str) -> dict[str, Any]:
    row = _goal_or_404(service, goal_id)
    snapshots = latest_snapshots(service.conn)
    today = service.now.date()
    payload = _goal_payload(service, row, snapshots=snapshots, today=today)
    currency = str(row["currency"])
    exponent = service.meta.exponent(currency)
    start = date.fromisoformat(payload["start_date"])
    deadline = date.fromisoformat(payload["deadline"]) if payload["deadline"] else None
    end = min(today, deadline) if deadline else today
    if end < start:
        end = start

    entries = [
        {
            "entry_id": str(item["entry_id"]),
            "date": str(item["entry_date"])[:10],
            "amount": format_minor(int(item["amount_minor"] or 0), exponent),
            "note": item["note"],
        }
        for item in service.conn.execute(
            "SELECT * FROM savings_goal_entries WHERE goal_id = ?"
            " ORDER BY entry_date, entry_id",
            (goal_id,),
        )
    ]

    cumulative_entries: list[tuple[str, int]] = [
        (item["date"], int(Decimal(item["amount"]).scaleb(exponent))) for item in entries
    ]
    series = []
    cursor = month_start(start.year, start.month)
    target_minor = int(Decimal(payload["target"]).scaleb(exponent))
    start_minor = int(row["start_minor"] or 0)
    while cursor <= end:
        point_date = max(cursor, start)
        month_last = min(month_end(cursor.year, cursor.month), end)
        if payload["progress_mode"] == "linked_account" and row["linked_account_key"]:
            account = service.meta.accounts.get(str(row["linked_account_key"]))
            balance = (
                account_balance_at(service, account, month_last)
                if account is not None and account.currency == currency
                else None
            )
            if balance is None and account is not None and account.currency == currency:
                computed = computed_balance_minor(service, account)
                balance = (
                    computed
                    if computed is not None
                    else snapshot_minor(service, account, snapshots.get(account.key))
                )
            cumulative = int(balance or 0)
        else:
            cumulative = start_minor + sum(
                amount for day, amount in cumulative_entries if day <= month_last.isoformat()
            )
        target_line = None
        if deadline is not None:
            total_days = (deadline - start).days
            if total_days <= 0:
                target_line = format_minor(target_minor, exponent)
            else:
                elapsed = max(0, min(total_days, (month_last - start).days))
                target_line = divide_minor(target_minor * elapsed, total_days, exponent)
        series.append(
            {
                "date": point_date.isoformat(),
                "cumulative": format_minor(cumulative, exponent),
                "target_line": target_line,
            }
        )
        year, month = shift_month(cursor.year, cursor.month, 1)
        cursor = month_start(year, month)

    return {**payload, "series": series, "entries": entries}


# ---------------------------------------------------------------------------
# reconciliations
# ---------------------------------------------------------------------------
def reconciliations_response(service: "LedgerService", params: QueryParams) -> dict[str, Any]:
    account_key = params.scalar("account")
    account_key = (
        account_key.strip() if account_key is not None and account_key.strip() != "" else None
    )
    if account_key is not None and account_key not in service.meta.accounts:
        # Same rule as the /transactions filter: an unknown account is a bad
        # request parameter, not a missing resource.
        raise ApiError(
            "UNKNOWN_ACCOUNT",
            "帳戶不存在",
            details={"account": [f"未知的帳戶：{account_key}"]},
        )

    sql = (
        "SELECT * FROM reconciliations"
        + (" WHERE account_key = ?" if account_key else "")
        + " ORDER BY ledger_instant(as_of) DESC, created_at DESC, reconciliation_id DESC"
    )
    args: tuple[Any, ...] = (account_key,) if account_key else ()
    rows = []
    for row in service.conn.execute(sql, args):
        try:
            as_of = normalize_datetime(row["as_of"])
            created_at = normalize_datetime(row["created_at"])
        except DateFormatError:
            # A reconciliation whose instant cannot be read is not reportable
            # as an ISODateTime; it is omitted rather than shown with a
            # fabricated timestamp (same rule as /accounts/:key/balance-series).
            continue
        currency = str(row["currency"] or "")
        exponent = service.meta.exponent(currency)
        rows.append(
            {
                "reconciliation_id": str(row["reconciliation_id"]),
                "account_key": str(row["account_key"]),
                "as_of": as_of,
                "actual": money_minor(int(row["actual_minor"] or 0), currency, service.meta),
                "computed": money_minor(int(row["computed_minor"] or 0), currency, service.meta),
                "diff": money_minor(int(row["diff_minor"] or 0), currency, service.meta),
                "resolution": str(row["resolution"]),
                "adjustment_transaction_id": (
                    int(row["adjustment_transaction_id"])
                    if row["adjustment_transaction_id"] is not None
                    else None
                ),
                "note": row["note"],
                "created_at": created_at,
            }
        )
    return {"rows": rows}


# ---------------------------------------------------------------------------
# recurring
# ---------------------------------------------------------------------------
MAX_NEXT_DUE_STEPS = 1000


def _template_object(raw: Any) -> dict[str, Any] | None:
    """The rule's transaction template without the request-only keys (§2.6)."""

    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    template = {
        key: value for key, value in parsed.items() if key not in ("idempotency_key", "occurred_at")
    }
    if not template.get("amount") or not template.get("currency"):
        return None
    return template


def _clamped_month_day(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, days_in_month(year, month)))


def _next_due(rule: sqlite3.Row, today: date) -> date | None:
    """The next scheduled date on/after ``today``, or ``None`` when finished.

    ``by_weekday`` uses ISO numbering (1 = Monday … 7 = Sunday) and
    ``by_monthday = 31`` means the month's last day, exactly as the DDL and
    FRONTEND-CONTRACT §2.6 define them.
    """

    start = date.fromisoformat(str(rule["start_date"])[:10])
    end_raw = rule["end_date"]
    end = date.fromisoformat(str(end_raw)[:10]) if end_raw else None
    if end is not None and end < today:
        return None
    interval = max(1, int(rule["interval"] or 1))
    freq = str(rule["freq"])

    candidate: date | None = None
    if freq == "daily":
        if today <= start:
            candidate = start
        else:
            steps = math.ceil((today - start).days / interval)
            candidate = start + timedelta(days=steps * interval)
    elif freq == "weekly":
        weekday = int(rule["by_weekday"] or start.isoweekday())
        anchor = start - timedelta(days=start.weekday())
        for step in range(MAX_NEXT_DUE_STEPS):
            week = anchor + timedelta(weeks=step * interval)
            day = week + timedelta(days=weekday - 1)
            if day >= max(today, start):
                candidate = day
                break
    elif freq == "monthly":
        monthday = int(rule["by_monthday"] or start.day)
        year, month = start.year, start.month
        for step in range(MAX_NEXT_DUE_STEPS):
            day = _clamped_month_day(year, month, monthday)
            if day >= max(today, start):
                candidate = day
                break
            year, month = shift_month(year, month, interval)
    elif freq == "yearly":
        for step in range(MAX_NEXT_DUE_STEPS):
            year = start.year + step * interval
            day = _clamped_month_day(year, start.month, start.day)
            if day >= max(today, start):
                candidate = day
                break

    if candidate is None:
        return None
    if end is not None and candidate > end:
        return None
    return candidate


def recurring_response(service: "LedgerService") -> dict[str, Any]:
    """GET /api/ledger/recurring — rules plus the next 7 days and overdue items.

    A rule whose ``template_json`` is not a JSON object with an amount and a
    currency cannot be rendered as a ``CreateTransactionRequest`` and has no
    occurrence amount, so it is omitted instead of being shown with invented
    values.  Every rule the write side creates is valid.
    """

    today = service.now.date()
    rules = []
    usable: dict[str, dict[str, Any]] = {}
    for row in service.conn.execute(
        "SELECT * FROM recurring_rules ORDER BY name, rule_id"
    ):
        template = _template_object(row["template_json"])
        if template is None:
            continue
        rule_id = str(row["rule_id"])
        usable[rule_id] = template
        next_due = _next_due(row, today)
        rules.append(
            {
                "rule_id": rule_id,
                "name": str(row["name"]),
                "template": template,
                "freq": str(row["freq"]),
                "interval": int(row["interval"] or 1),
                "by_weekday": int(row["by_weekday"]) if row["by_weekday"] is not None else None,
                "by_monthday": int(row["by_monthday"]) if row["by_monthday"] is not None else None,
                "time_local": str(row["time_local"]),
                "start_date": str(row["start_date"])[:10],
                "end_date": str(row["end_date"])[:10] if row["end_date"] else None,
                "mode": str(row["mode"]),
                "is_active": bool(row["is_active"]),
                "next_due": next_due.isoformat() if next_due else None,
            }
        )

    horizon = (today + timedelta(days=7)).isoformat()
    upcoming = []
    for row in service.conn.execute(
        "SELECT ro.rule_id, ro.due_date, ro.status, ro.transaction_id, rr.name"
        " FROM recurring_occurrences ro JOIN recurring_rules rr ON rr.rule_id = ro.rule_id"
        " WHERE ro.status = 'pending' AND ro.due_date <= ?"
        " ORDER BY ro.due_date, ro.rule_id",
        (horizon,),
    ):
        rule_id = str(row["rule_id"])
        template = usable.get(rule_id)
        if template is None:
            continue
        upcoming.append(
            {
                "rule_id": rule_id,
                "rule_name": str(row["name"]),
                "due_date": str(row["due_date"])[:10],
                "amount": money(
                    str(template["amount"]), str(template["currency"])
                ),
                "status": str(row["status"]),
                "transaction_id": (
                    int(row["transaction_id"]) if row["transaction_id"] is not None else None
                ),
            }
        )
    return {"rules": rules, "upcoming": upcoming}
