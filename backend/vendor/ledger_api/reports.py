"""Report endpoints: daily, weekly, monthly, range and trend.

FRONTEND-CONTRACT §2.4 is authoritative for the response shapes; TECH-SPEC §6
defines the calculations.  Every helper here is read-only and receives the
request's single read-only connection through :class:`~ledger_api.service.LedgerService`.

Rules that are easy to get wrong and are therefore centralised:

* a week starts on **Monday** (TECH-SPEC §6, D-7);
* every boundary is an Asia/Taipei calendar date (the stored ``date`` column);
* income is ``type='income'`` and expense is ``type IN ('expense',
  'loan_interest_payment')``, both excluding ``accounts.bucket='investment'``;
  transfers, card payments, adjustments, investment settlements and loan
  principal never count (§6);
* each currency is reported separately and never added to another
  (FRONTEND-CONTRACT §0 F-8); the string fields inside a report are TWD only;
* ``savings_rate`` is (income - expense) / income on TWD and is ``null`` when
  TWD income is 0 (§6, FRONTEND-CONTRACT §2.4).
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, TYPE_CHECKING

from .errors import validation_error
from .money import divide_minor, format_minor
from .params import QueryParams, ensure_range
from .reporting import _budget_summary, _delta, _parse_bool, category_slices
from .serialize import serialize_transaction
from .timeutil import (
    days_in_month,
    iso_week_label,
    month_end,
    month_start,
    parse_iso_week,
    shift_month,
    week_start,
)

if TYPE_CHECKING:  # pragma: no cover
    from .service import LedgerService

EXPENSE_TYPES_SQL = "('expense','loan_interest_payment')"


def _project_expense_excluded(exclude_projects: bool, *, budget_scope: bool) -> str:
    """SQL boolean: this row is a 專案支出 that TECH-SPEC §6 removes.

    §6 defines the switch (and the monthly ``count_in_monthly_budget`` rule) on
    專案**支出**, and its income formula has no project exclusion at all.  The
    predicate is therefore guarded by the transaction type: income, transfers,
    card payments, adjustments, investment settlements and loan principal can
    never be dropped by ``exclude_projects`` or by the monthly budget scope.
    Only ``expense`` / ``loan_interest_payment`` rows with a ``project_id`` are
    candidates.

    Callers render the negation — ``AND NOT (<predicate>)`` for an expense-only
    query, or inside the expense ``CASE`` of a mixed flow query — so the same
    definition covers the KPI, the series, categories, merchants, account
    flows and the trend endpoint (LEDGER-1C review ``t_e99b40fb`` P1-1).
    """

    project_expense = (
        "t.transaction_type IN " + EXPENSE_TYPES_SQL + " AND t.project_id IS NOT NULL"
    )
    if exclude_projects:
        return "(" + project_expense + ")"
    if budget_scope:
        return (
            "(" + project_expense + " AND COALESCE((SELECT bp.count_in_monthly_budget"
            " FROM projects bp WHERE bp.project_id = t.project_id), 1) = 0)"
        )
    return "0"


def _expense_condition(exclude_projects: bool, *, budget_scope: bool) -> str:
    """`` AND NOT (<project expense excluded>)`` for an expense-only query.

    One spelling of the rule for the KPI, categories, merchants, the fixed
    split, the daily average and the trend points (LEDGER-1C review
    ``t_e99b40fb`` P1-1).
    """

    return " AND NOT (" + _project_expense_excluded(
        exclude_projects, budget_scope=budget_scope
    ) + ")"


#: A report series longer than this would be a single response with hundreds of
#: thousands of points; the contract has no pagination for reports, so the
#: request is rejected instead of silently truncated.
MAX_REPORT_DAYS = 3660  # ~10 years


# ---------------------------------------------------------------------------
# shared period helpers
# ---------------------------------------------------------------------------
def _elapsed_days(start: date, end: date, today: date) -> int:
    """Days of the period that have happened by the request clock (0..length)."""

    if today < start:
        return 0
    return (min(today, end) - start).days + 1


def _compare_window(start: date, end: date, today: date) -> tuple[date, date]:
    """The previous period for §6 「比上期同期」.

    ``N`` is the number of days this period has already run; the previous
    period contributes its first ``N`` days, or its whole length when it is
    shorter than ``N`` (§6).  A period that has not started yet is compared
    with the complete previous period, because there is no partial window yet.
    """

    length = (end - start).days + 1
    previous_end = start - timedelta(days=1)
    previous_start = previous_end - timedelta(days=length - 1)
    elapsed = _elapsed_days(start, end, today)
    if elapsed <= 0:
        return previous_start, previous_end
    clipped = min(elapsed, length)
    return previous_start, min(previous_end, previous_start + timedelta(days=clipped - 1))


def _periods(start: date, end: date, granularity: str) -> list[tuple[date, date, date]]:
    """Contiguous ``(label, data_start, data_end)`` buckets covering [start, end].

    ``day`` is one bucket per day; ``week`` snaps to ISO weeks (Monday) so a
    first partial week is still a real week; ``month`` snaps to calendar
    months.  ``label`` is the first day that actually has data, which keeps
    ``date`` inside the requested range without inventing a period boundary.
    """

    result: list[tuple[date, date, date]] = []
    if granularity == "day":
        current = start
        while current <= end:
            result.append((current, current, current))
            current += timedelta(days=1)
        return result
    if granularity == "week":
        cursor = week_start(start)
        while cursor <= end:
            bucket_end = min(cursor + timedelta(days=6), end)
            data_start = max(cursor, start)
            if data_start <= bucket_end:
                result.append((data_start, data_start, bucket_end))
            cursor += timedelta(days=7)
        return result
    cursor = month_start(start.year, start.month)
    while cursor <= end:
        bucket_end = min(month_end(cursor.year, cursor.month), end)
        data_start = max(cursor, start)
        if data_start <= bucket_end:
            result.append((data_start, data_start, bucket_end))
        year, month = shift_month(cursor.year, cursor.month, 1)
        cursor = month_start(year, month)
    return result


def _span_guard(start: date, end: date) -> None:
    if (end - start).days + 1 > MAX_REPORT_DAYS:
        raise validation_error({"to": [f"期間不可超過 {MAX_REPORT_DAYS} 天"]})


# ---------------------------------------------------------------------------
# aggregation
# ---------------------------------------------------------------------------
def _flow_rows(
    service: "LedgerService",
    start: date,
    end: date,
    *,
    exclude_projects: bool,
    budget_scope: bool = False,
) -> dict[str, tuple[int, int]]:
    """``currency -> (income_minor, expense_minor)`` for [start, end].

    Currencies with neither income nor expense are dropped, so a period that
    only contains transfers or card payments yields an empty map instead of a
    fabricated ``{"TWD": "0"}`` (FRONTEND-CONTRACT §1.2: only currencies that
    actually appear have a key).
    """

    rows = service.conn.execute(
        "SELECT t.currency AS currency,"
        " COALESCE(SUM(CASE WHEN t.transaction_type = 'income'"
        " THEN ledger_minor(t.amount_minor, t.amount, t.currency) ELSE 0 END), 0) AS income,"
        " COALESCE(SUM(CASE WHEN t.transaction_type IN " + EXPENSE_TYPES_SQL +
        _expense_condition(exclude_projects, budget_scope=budget_scope) +
        " THEN ledger_minor(t.amount_minor, t.amount, t.currency) ELSE 0 END), 0) AS expense"
        " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
        " WHERE t.date BETWEEN ? AND ? AND a.bucket <> 'investment'"
        " GROUP BY t.currency ORDER BY t.currency",
        (start.isoformat(), end.isoformat()),
    )
    result: dict[str, tuple[int, int]] = {}
    for row in rows:
        income = int(row["income"] or 0)
        expense = int(row["expense"] or 0)
        if income == 0 and expense == 0:
            continue
        result[str(row["currency"])] = (income, expense)
    return result


def _previous_month_window(year: int, month: int, today: date) -> tuple[date, date]:
    """§6 「上期第 1～N 天」for a monthly report: the previous *calendar* month.

    A 31-day March is not compared with the 31 days ending on 28 February —
    "上期" is February 1st through its N-th day.
    """

    start = month_start(year, month)
    end = month_end(year, month)
    elapsed = _elapsed_days(start, end, today)
    previous_year, previous_month = shift_month(year, month, -1)
    previous_start = month_start(previous_year, previous_month)
    previous_end = month_end(previous_year, previous_month)
    if elapsed <= 0:
        return previous_start, previous_end
    return previous_start, min(
        previous_end,
        previous_start + timedelta(days=min(elapsed, (end - start).days + 1) - 1),
    )


def _kpi(
    service: "LedgerService",
    start: date,
    end: date,
    *,
    exclude_projects: bool,
    want_compare: bool,
    today: date,
    compare_window: tuple[date, date] | None = None,
    budget_scope: bool = False,
) -> dict[str, Any]:
    current = _flow_rows(
        service, start, end, exclude_projects=exclude_projects, budget_scope=budget_scope
    )
    income: dict[str, str] = {}
    expense: dict[str, str] = {}
    net: dict[str, str] = {}
    for currency, (income_minor, expense_minor) in current.items():
        exponent = service.meta.exponent(currency)
        income[currency] = format_minor(income_minor, exponent)
        expense[currency] = format_minor(expense_minor, exponent)
        net[currency] = format_minor(income_minor - expense_minor, exponent)

    twd_income, twd_expense = current.get("TWD", (0, 0))
    savings_rate = None
    if twd_income:
        savings_rate = round(
            float(Decimal(twd_income - twd_expense) / Decimal(twd_income)), 6
        )

    compare = None
    if want_compare:
        if compare_window is None:
            previous_start, previous_end = _compare_window(start, end, today)
        else:
            previous_start, previous_end = compare_window
        previous = _flow_rows(
            service,
            previous_start,
            previous_end,
            exclude_projects=exclude_projects,
            budget_scope=budget_scope,
        )
        previous_income, previous_expense = previous.get("TWD", (0, 0))
        compare = {
            "income": _delta(service, twd_income, previous_income),
            "expense": _delta(service, twd_expense, previous_expense),
            "net": _delta(
                service, twd_income - twd_expense, previous_income - previous_expense
            ),
        }
    return {
        "income": income,
        "expense": expense,
        "net": net,
        "savings_rate": savings_rate,
        "compare": compare,
    }


def _expense_total(
    service: "LedgerService",
    start: date,
    end: date,
    *,
    exclude_projects: bool,
    budget_scope: bool = False,
) -> int:
    condition = _expense_condition(exclude_projects, budget_scope=budget_scope)
    row = service.conn.execute(
        "SELECT COALESCE(SUM(ledger_minor(t.amount_minor, t.amount, t.currency)), 0) AS total"
        " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
        " WHERE t.date BETWEEN ? AND ? AND t.currency = 'TWD'"
        " AND t.transaction_type IN " + EXPENSE_TYPES_SQL +
        " AND a.bucket <> 'investment'" + condition,
        (start.isoformat(), end.isoformat()),
    ).fetchone()
    return int(row["total"] or 0)


def _category_rows(
    service: "LedgerService",
    start: date,
    end: date,
    *,
    exclude_projects: bool,
    budget_scope: bool = False,
    currency: str = "TWD",
) -> list[sqlite3.Row]:
    condition = _expense_condition(exclude_projects, budget_scope=budget_scope)
    return list(
        service.conn.execute(
            "SELECT t.category_key AS category_key,"
            " SUM(ledger_minor(t.amount_minor, t.amount, t.currency)) AS amount,"
            " COUNT(*) AS row_count"
            " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
            " WHERE t.date BETWEEN ? AND ? AND t.currency = ?"
            " AND t.transaction_type IN " + EXPENSE_TYPES_SQL +
            " AND a.bucket <> 'investment'" + condition +
            " GROUP BY t.category_key",
            (start.isoformat(), end.isoformat(), currency),
        )
    )


def _slices(
    service: "LedgerService",
    start: date,
    end: date,
    *,
    exclude_projects: bool,
    compare_start: date | None = None,
    compare_end: date | None = None,
    budget_scope: bool = False,
) -> list[dict[str, Any]]:
    exponent = service.meta.exponent("TWD")
    slices = category_slices(
        service,
        _category_rows(
            service, start, end, exclude_projects=exclude_projects, budget_scope=budget_scope
        ),
        exponent=exponent,
    )
    if compare_start is not None and compare_end is not None:
        previous = {
            item["category_key"]: item["amount"]
            for item in category_slices(
                service,
                _category_rows(
                    service,
                    compare_start,
                    compare_end,
                    exclude_projects=exclude_projects,
                    budget_scope=budget_scope,
                ),
                exponent=exponent,
            )
        }
        for item in slices:
            item["compare_previous"] = previous.get(item["category_key"], "0")
    return slices


def _transaction_rows(
    service: "LedgerService",
    start: date,
    end: date,
    *,
    order: str = "DESC",
) -> list[dict[str, Any]]:
    """Serialised transaction rows for a date range (all types).

    No ``LIMIT``: every caller is a contract shape that returns a complete
    array (the daily report's ``transactions``).  A silent cap here made the
    detail shorter than the KPI it is supposed to explain.
    """

    sql = (
        "SELECT t.*, a.display_name AS account_name, a.account_group AS account_group,"
        " c.display_name AS category_name, c.parent_category AS category_parent,"
        " c.icon AS category_icon, p.name AS project_name"
        " FROM transactions t LEFT JOIN accounts a ON a.account_key = t.account_key"
        " LEFT JOIN categories c ON c.category_key = t.category_key"
        " LEFT JOIN projects p ON p.project_id = t.project_id"
        " WHERE t.date BETWEEN ? AND ?"
        f" ORDER BY t.timestamp {order}, t.id {order}"
    )
    rows = list(service.conn.execute(sql, (start.isoformat(), end.isoformat())))
    return _serialise(service, rows)


def _serialise(service: "LedgerService", rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    tags_by_transaction, counterpart_by_transaction, fee_by_id = service._page_extras(rows)
    return [
        serialize_transaction(
            row,
            service.meta,
            tags=tags_by_transaction.get(int(row["id"]), []),
            counterpart=counterpart_by_transaction.get(int(row["id"])),
            fee=fee_by_id.get(
                int(row["fee_of_transaction_id"]) if row["fee_of_transaction_id"] else -1
            ),
        )
        for row in rows
    ]


def _top_expenses(
    service: "LedgerService",
    start: date,
    end: date,
    *,
    limit: int,
    exclude_projects: bool,
    budget_scope: bool = False,
) -> list[dict[str, Any]]:
    condition = _expense_condition(exclude_projects, budget_scope=budget_scope)
    rows = list(
        service.conn.execute(
            "SELECT t.*, a.display_name AS account_name, a.account_group AS account_group,"
            " c.display_name AS category_name, c.parent_category AS category_parent,"
            " c.icon AS category_icon, p.name AS project_name"
            " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
            " LEFT JOIN categories c ON c.category_key = t.category_key"
            " LEFT JOIN projects p ON p.project_id = t.project_id"
            " WHERE t.date BETWEEN ? AND ? AND t.currency = 'TWD'"
            " AND t.transaction_type IN " + EXPENSE_TYPES_SQL +
            " AND a.bucket <> 'investment'" + condition +
            " ORDER BY ledger_minor(t.amount_minor, t.amount, t.currency) DESC, t.id DESC"
            " LIMIT ?",
            (start.isoformat(), end.isoformat(), int(limit)),
        )
    )
    return _serialise(service, rows)


def _series(
    service: "LedgerService",
    periods: list[tuple[date, date, date]],
    *,
    exclude_projects: bool,
    cumulative: bool = False,
    budget_total_minor: int | None = None,
    budget_scope: bool = False,
) -> list[dict[str, Any]]:
    exponent = service.meta.exponent("TWD")
    running = 0
    points: list[dict[str, Any]] = []
    for label, data_start, data_end in periods:
        flows = _flow_rows(
            service,
            data_start,
            data_end,
            exclude_projects=exclude_projects,
            budget_scope=budget_scope,
        )
        income_minor, expense_minor = flows.get("TWD", (0, 0))
        point: dict[str, Any] = {
            "date": label.isoformat(),
            "income": format_minor(income_minor, exponent),
            "expense": format_minor(expense_minor, exponent),
        }
        if cumulative:
            running += expense_minor
            point["cumulative_expense"] = format_minor(running, exponent)
        if budget_total_minor is not None:
            total_days = days_in_month(data_end.year, data_end.month)
            # Same single-quantisation rule as every derived amount: the
            # cumulative line is a budget figure, not a floored minor total.
            point["budget_line"] = divide_minor(
                budget_total_minor * data_end.day, total_days, exponent
            )
        points.append(point)
    return points


def _budget_total_minor(budget: dict[str, Any] | None) -> int | None:
    """The month's total budget limit in minor units, or ``None``.

    A configured month total (``category_key IS NULL``) wins; otherwise the
    category limits are summed, which is exactly what ``BudgetSummary`` labels
    with ``total_is_sum_of_categories`` (TECH-SPEC §6.2).  The summary's own
    decimal strings are the source, so the line can never disagree with it.
    """

    if budget is None:
        return None
    decimals = [item["limit"] for item in budget["lines"]]
    if budget["total"] is not None:
        decimals = [budget["total"]["limit"]]
    total = Decimal(0)
    for text in decimals:
        total += Decimal(text)
    return int(total.scaleb(2))


def _merchant_ranks(
    service: "LedgerService",
    start: date,
    end: date,
    *,
    limit: int,
    exclude_projects: bool,
    budget_scope: bool = False,
) -> list[dict[str, Any]]:
    condition = _expense_condition(exclude_projects, budget_scope=budget_scope)
    exponent = service.meta.exponent("TWD")
    rows = service.conn.execute(
        "SELECT TRIM(t.merchant) AS merchant,"
        " COALESCE(SUM(ledger_minor(t.amount_minor, t.amount, t.currency)), 0) AS amount,"
        " COUNT(*) AS row_count"
        " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
        " WHERE t.date BETWEEN ? AND ? AND t.currency = 'TWD'"
        " AND t.transaction_type IN " + EXPENSE_TYPES_SQL +
        " AND a.bucket <> 'investment'"
        " AND t.merchant IS NOT NULL AND TRIM(t.merchant) <> ''" + condition +
        " GROUP BY TRIM(t.merchant)"
        " ORDER BY amount DESC, merchant"
        " LIMIT ?",
        (start.isoformat(), end.isoformat(), int(limit)),
    )
    return [
        {
            "merchant": str(row["merchant"]),
            "amount": format_minor(int(row["amount"] or 0), exponent),
            "count": int(row["row_count"] or 0),
        }
        for row in rows
    ]


def _account_flows(
    service: "LedgerService",
    start: date,
    end: date,
    *,
    exclude_projects: bool,
    budget_scope: bool = False,
) -> list[dict[str, Any]]:
    """Per-account inflow/outflow over every transaction type.

    The project rule only removes 專案支出, so it is applied inside both CASE
    expressions instead of as a WHERE clause: a project's income still shows as
    an inflow and its transfer / card-payment legs still move the account
    (LEDGER-1C review ``t_e99b40fb`` P1-1).
    """

    excluded = _expense_condition(exclude_projects, budget_scope=budget_scope)
    exponent = service.meta.exponent("TWD")
    rows = service.conn.execute(
        "SELECT t.account_key AS account_key,"
        " COALESCE(SUM(CASE WHEN ledger_minor(t.signed_amount_minor, t.signed_amount, t.currency) > 0"
        + excluded +
        " THEN ledger_minor(t.signed_amount_minor, t.signed_amount, t.currency) ELSE 0 END), 0)"
        " AS inflow,"
        " COALESCE(SUM(CASE WHEN ledger_minor(t.signed_amount_minor, t.signed_amount, t.currency) < 0"
        + excluded +
        " THEN -ledger_minor(t.signed_amount_minor, t.signed_amount, t.currency) ELSE 0 END), 0)"
        " AS outflow"
        " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
        " WHERE t.date BETWEEN ? AND ? AND t.currency = 'TWD'"
        " AND a.bucket <> 'investment'"
        " GROUP BY t.account_key"
        " ORDER BY outflow DESC, t.account_key",
        (start.isoformat(), end.isoformat()),
    )
    result = []
    for row in rows:
        inflow = int(row["inflow"] or 0)
        outflow = int(row["outflow"] or 0)
        if inflow == 0 and outflow == 0:
            continue
        account = service.meta.accounts.get(str(row["account_key"]))
        result.append(
            {
                "account_key": str(row["account_key"]),
                "name": account.name if account else str(row["account_key"]),
                "inflow": format_minor(inflow, exponent),
                "outflow": format_minor(outflow, exponent),
            }
        )
    return result


def _fixed_vs_variable(
    service: "LedgerService",
    start: date,
    end: date,
    *,
    exclude_projects: bool,
    budget_scope: bool = False,
) -> dict[str, str]:
    """§6 固定支出: a recurring rule on the row, or a fixed-expense category."""

    condition = _expense_condition(exclude_projects, budget_scope=budget_scope)
    exponent = service.meta.exponent("TWD")
    row = service.conn.execute(
        "SELECT"
        " COALESCE(SUM(CASE WHEN t.recurring_rule_id IS NOT NULL"
        " OR COALESCE(c.is_fixed_expense, 0) = 1"
        " THEN ledger_minor(t.amount_minor, t.amount, t.currency) ELSE 0 END), 0) AS fixed,"
        " COALESCE(SUM(ledger_minor(t.amount_minor, t.amount, t.currency)), 0) AS total"
        " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
        " LEFT JOIN categories c ON c.category_key = t.category_key"
        " WHERE t.date BETWEEN ? AND ? AND t.currency = 'TWD'"
        " AND t.transaction_type IN " + EXPENSE_TYPES_SQL +
        " AND a.bucket <> 'investment'" + condition,
        (start.isoformat(), end.isoformat()),
    ).fetchone()
    fixed = int(row["fixed"] or 0)
    total = int(row["total"] or 0)
    return {
        "fixed": format_minor(fixed, exponent),
        "variable": format_minor(total - fixed, exponent),
    }


def _report_flags(params: QueryParams) -> tuple[bool, bool]:
    exclude_projects = _parse_bool(
        params.scalar("exclude_projects"), "exclude_projects", default=False
    )
    want_compare = _parse_bool(params.scalar("compare"), "compare", default=True)
    return exclude_projects, want_compare


# ---------------------------------------------------------------------------
# GET /api/ledger/reports/daily
# ---------------------------------------------------------------------------
def daily_report(service: "LedgerService", params: QueryParams) -> dict[str, Any]:
    date_text = params.date("date", required=True)
    assert date_text is not None
    day = date.fromisoformat(date_text)
    exclude_projects, want_compare = _report_flags(params)
    today = service.now.date()

    average_start = day - timedelta(days=29)
    average_total = _expense_total(
        service, average_start, day, exclude_projects=exclude_projects
    )
    exponent = service.meta.exponent("TWD")
    # FRONTEND-CONTRACT §2.4 types ``transactions`` as a plain array with no
    # truncation or next-page field: the day's detail is returned in full, so
    # the rows always agree with the KPI (review ``t_e99b40fb`` P1-3).
    transactions = _transaction_rows(service, day, day)
    return {
        "date": day.isoformat(),
        "kpi": _kpi(
            service,
            day,
            day,
            exclude_projects=exclude_projects,
            want_compare=want_compare,
            today=today,
        ),
        # Divide in Decimal and quantise once: ``// 30`` floored 0.20/30 to 0
        # instead of 0.01 (review ``t_e99b40fb`` P1-4).
        "daily_average_expense": divide_minor(average_total, 30, exponent),
        "transactions": transactions,
        "categories": _slices(service, day, day, exclude_projects=exclude_projects),
    }


# ---------------------------------------------------------------------------
# GET /api/ledger/reports/weekly
# ---------------------------------------------------------------------------
def weekly_report(service: "LedgerService", params: QueryParams) -> dict[str, Any]:
    raw_week = params.required("week")
    try:
        monday = parse_iso_week(raw_week, field="week")
    except ValueError as exc:
        raise validation_error({"week": [str(exc)]}) from exc
    sunday = monday + timedelta(days=6)
    exclude_projects, want_compare = _report_flags(params)
    today = service.now.date()

    periods = _periods(monday, sunday, "day")
    budget = _budget_summary(service, monday.year, monday.month)
    return {
        "week": iso_week_label(monday),
        "start": monday.isoformat(),
        "end": sunday.isoformat(),
        "kpi": _kpi(
            service,
            monday,
            sunday,
            exclude_projects=exclude_projects,
            want_compare=want_compare,
            today=today,
        ),
        "series": _series(service, periods, exclude_projects=exclude_projects, cumulative=True),
        "categories": _slices(service, monday, sunday, exclude_projects=exclude_projects),
        "top_expenses": _top_expenses(
            service, monday, sunday, limit=3, exclude_projects=exclude_projects
        ),
        "budget": budget,
    }


# ---------------------------------------------------------------------------
# GET /api/ledger/reports/monthly
# ---------------------------------------------------------------------------
def monthly_report(service: "LedgerService", params: QueryParams) -> dict[str, Any]:
    month_text = params.month("month", required=True)
    assert month_text is not None
    year, month = int(month_text[:4]), int(month_text[5:7])
    start = month_start(year, month)
    end = month_end(year, month)
    exclude_projects, want_compare = _report_flags(params)
    today = service.now.date()

    budget = _budget_summary(service, year, month)
    compare_window = None
    if want_compare:
        compare_window = _previous_month_window(year, month, today)
    periods = _periods(start, end, "day")
    return {
        "month": month_text,
        "kpi": _kpi(
            service,
            start,
            end,
            exclude_projects=exclude_projects,
            want_compare=want_compare,
            today=today,
            compare_window=compare_window,
            budget_scope=True,
        ),
        "series": _series(
            service,
            periods,
            exclude_projects=exclude_projects,
            cumulative=True,
            budget_total_minor=_budget_total_minor(budget),
            budget_scope=True,
        ),
        "categories": _slices(
            service,
            start,
            end,
            exclude_projects=exclude_projects,
            compare_start=compare_window[0] if compare_window else None,
            compare_end=compare_window[1] if compare_window else None,
            budget_scope=True,
        ),
        "accounts": _account_flows(
            service, start, end, exclude_projects=exclude_projects, budget_scope=True
        ),
        "merchants": _merchant_ranks(
            service,
            start,
            end,
            limit=10,
            exclude_projects=exclude_projects,
            budget_scope=True,
        ),
        "budget": budget,
        "fixed_vs_variable": _fixed_vs_variable(
            service, start, end, exclude_projects=exclude_projects, budget_scope=True
        ),
        "data_notice": _data_notice(start, end, today),
    }


def _data_notice(start: date, end: date, today: date) -> str | None:
    """A generic incompleteness notice — never a hard-coded data issue.

    A month that has not finished yet cannot be complete, so it is flagged.
    The known D-11 duplicate allowance is deliberately **not** special-cased:
    the reports compute what the data says (no exclusion, no adjustment).
    """

    if end > today:
        return "這段期間資料不完整（尚未結束）"
    return None


# ---------------------------------------------------------------------------
# GET /api/ledger/reports/range
# ---------------------------------------------------------------------------
def range_report(service: "LedgerService", params: QueryParams) -> dict[str, Any]:
    from_text = params.date("from", required=True)
    to_text = params.date("to", required=True)
    assert from_text and to_text
    ensure_range(from_text, to_text)
    start = date.fromisoformat(from_text)
    end = date.fromisoformat(to_text)
    _span_guard(start, end)
    exclude_projects, want_compare = _report_flags(params)
    today = service.now.date()

    periods = _periods(start, end, "month")
    series = _series(service, periods, exclude_projects=exclude_projects)
    stacked = []
    monthly_expense: list[tuple[str, int]] = []
    exponent = service.meta.exponent("TWD")
    for (label, data_start, data_end), point in zip(periods, series):
        slices = _slices(service, data_start, data_end, exclude_projects=exclude_projects)
        stacked.append(
            {
                "date": label.isoformat(),
                "by_category": {item["category_key"]: item["amount"] for item in slices},
            }
        )
        monthly_expense.append((label.strftime("%Y-%m"), int(Decimal(point["expense"]).scaleb(exponent))))

    total = sum(amount for _, amount in monthly_expense)
    average = (
        divide_minor(total, len(monthly_expense), exponent)
        if monthly_expense
        else format_minor(0, exponent)
    )
    maximum = minimum = None
    if monthly_expense and total != 0:
        max_item = max(monthly_expense, key=lambda item: (item[1], item[0]))
        min_item = min(monthly_expense, key=lambda item: (item[1], item[0]))
        maximum = {"month": max_item[0], "expense": format_minor(max_item[1], exponent)}
        minimum = {"month": min_item[0], "expense": format_minor(min_item[1], exponent)}

    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "granularity": "month",
        "kpi": _kpi(
            service,
            start,
            end,
            exclude_projects=exclude_projects,
            want_compare=want_compare,
            today=today,
        ),
        "series": series,
        "stacked": stacked,
        "stats": {
            "average_expense": average,
            "max_month": maximum,
            "min_month": minimum,
        },
    }


# ---------------------------------------------------------------------------
# GET /api/ledger/reports/trend
# ---------------------------------------------------------------------------
def trend_report(service: "LedgerService", params: QueryParams) -> dict[str, Any]:
    category = params.scalar("category")
    merchant = params.scalar("merchant")
    category = category.strip() if category is not None and category.strip() != "" else None
    merchant = merchant.strip() if merchant is not None and merchant.strip() != "" else None
    if category is None and merchant is None:
        raise validation_error({"category": ["category 或 merchant 必須擇一"]})
    if category is not None and merchant is not None:
        raise validation_error({"merchant": ["category 與 merchant 只能擇一"]})

    from_text = params.date("from", required=True)
    to_text = params.date("to", required=True)
    assert from_text and to_text
    ensure_range(from_text, to_text)
    start = date.fromisoformat(from_text)
    end = date.fromisoformat(to_text)
    _span_guard(start, end)
    granularity = params.enum("granularity", ("day", "week", "month"), None)
    if granularity is None:
        raise validation_error({"granularity": ["此欄位為必填"]})
    exclude_projects, _ = _report_flags(params)

    if category is not None:
        info = service.meta.categories.get(category)
        if info is None:
            from .errors import ApiError

            raise ApiError(
                "UNKNOWN_CATEGORY",
                "分類不存在",
                details={"category": [f"未知的分類：{category}"]},
            )
        keys = service.meta.descendants(category)
        condition = " AND t.category_key IN (" + ",".join("?" for _ in keys) + ")"
        extra: tuple[Any, ...] = tuple(keys)
        target = {"kind": "category", "key": info.key, "name": info.name}
    else:
        assert merchant is not None
        condition = " AND TRIM(t.merchant) = ?"
        extra = (merchant,)
        target = {"kind": "merchant", "key": merchant, "name": merchant}

    project_condition = _expense_condition(exclude_projects, budget_scope=False)
    exponent = service.meta.exponent("TWD")
    points = []
    for label, data_start, data_end in _periods(start, end, granularity):
        row = service.conn.execute(
            "SELECT COALESCE(SUM(ledger_minor(t.amount_minor, t.amount, t.currency)), 0)"
            " AS amount, COUNT(*) AS row_count"
            " FROM transactions t JOIN accounts a ON a.account_key = t.account_key"
            " WHERE t.date BETWEEN ? AND ? AND t.currency = 'TWD'"
            " AND t.transaction_type IN " + EXPENSE_TYPES_SQL +
            " AND a.bucket <> 'investment'" + project_condition + condition,
            (data_start.isoformat(), data_end.isoformat(), *extra),
        ).fetchone()
        points.append(
            {
                "date": label.isoformat(),
                "amount": format_minor(int(row["amount"] or 0), exponent),
                "count": int(row["row_count"] or 0),
            }
        )

    return {"target": target, "granularity": granularity, "points": points}
