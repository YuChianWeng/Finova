"""Tiny explicit router for ``/api/ledger/*`` GET endpoints."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import unquote

from . import planning, reporting, reports
from .errors import router_not_found, validation_error
from .params import QueryParams
from .service import LedgerService

TRANSACTION_FILTER_PARAMS = (
    "from",
    "to",
    "accounts",
    "categories",
    "types",
    "projects",
    "tags",
    "min",
    "max",
    "sources",
    "currency",
    "q",
    "sort",
    "order",
    "cursor",
    "limit",
)

ALLOWED_PARAMS: dict[str, tuple[str, ...]] = {
    "catalog": (),
    "overview": ("month",),
    "transactions": TRANSACTION_FILTER_PARAMS,
    "transaction": (),
    "export": TRANSACTION_FILTER_PARAMS,
    "accounts": ("include_archived",),
    "account": ("from", "to"),
    "balance_series": ("from", "to", "granularity"),
    "delete_preview": (),
    "opening": (),
    "merchants": ("q", "limit"),
    "trash": (),
    # LEDGER-1C read endpoints.  ``exclude_projects``/``compare`` are the two
    # report-wide switches of FRONTEND-CONTRACT §2.4.
    "report_daily": ("date", "exclude_projects", "compare"),
    "report_weekly": ("week", "exclude_projects", "compare"),
    "report_monthly": ("month", "exclude_projects", "compare"),
    "report_range": ("from", "to", "exclude_projects", "compare"),
    "report_trend": ("category", "merchant", "from", "to", "granularity", "exclude_projects", "compare"),
    "budgets": ("month",),
    "projects": ("status",),
    "project": (),
    "goals": ("status",),
    "goal": (),
    "reconciliations": ("account",),
    "recurring": (),
}


@dataclass(frozen=True)
class Route:
    name: str
    pattern: re.Pattern[str]
    handler: Callable[[LedgerService, re.Match[str], QueryParams], Any]


def _transaction_id(match: re.Match[str]) -> int:
    raw = match.group("id")
    try:
        value = int(raw)
    except ValueError as exc:
        raise validation_error({"id": ["id 必須是整數"]}) from exc
    if value <= 0:
        raise validation_error({"id": ["id 必須大於 0"]})
    return value


def _key(match: re.Match[str]) -> str:
    return unquote(match.group("key"))


ROUTES: tuple[Route, ...] = (
    Route("catalog", re.compile(r"^/api/ledger/catalog$"), lambda service, match, params: service.catalog()),
    Route("overview", re.compile(r"^/api/ledger/overview$"), lambda service, match, params: reporting.overview(service, params)),
    Route(
        "transactions",
        re.compile(r"^/api/ledger/transactions$"),
        lambda service, match, params: service.transactions(params),
    ),
    Route(
        "transaction",
        re.compile(r"^/api/ledger/transactions/(?P<id>[^/]+)$"),
        lambda service, match, params: service.transaction_detail(_transaction_id(match)),
    ),
    Route(
        "export",
        re.compile(r"^/api/ledger/export\.csv$"),
        lambda service, match, params: service.export_rows(params),
    ),
    Route(
        "opening",
        re.compile(r"^/api/ledger/accounts/opening$"),
        lambda service, match, params: reporting.opening_wizard(service),
    ),
    Route(
        "balance_series",
        re.compile(r"^/api/ledger/accounts/(?P<key>[^/]+)/balance-series$"),
        lambda service, match, params: reporting.balance_series(service, _key(match), params),
    ),
    Route(
        "delete_preview",
        re.compile(r"^/api/ledger/accounts/(?P<key>[^/]+)/delete-preview$"),
        lambda service, match, params: reporting.delete_preview(service, _key(match)),
    ),
    Route(
        "accounts",
        re.compile(r"^/api/ledger/accounts$"),
        lambda service, match, params: reporting.accounts_response(service, params),
    ),
    Route(
        "account",
        re.compile(r"^/api/ledger/accounts/(?P<key>[^/]+)$"),
        lambda service, match, params: reporting.account_detail(service, _key(match), params),
    ),
    Route(
        "merchants",
        re.compile(r"^/api/ledger/merchants$"),
        lambda service, match, params: service.merchants(params),
    ),
    Route("trash", re.compile(r"^/api/ledger/trash$"), lambda service, match, params: service.trash()),
    Route(
        "report_daily",
        re.compile(r"^/api/ledger/reports/daily$"),
        lambda service, match, params: reports.daily_report(service, params),
    ),
    Route(
        "report_weekly",
        re.compile(r"^/api/ledger/reports/weekly$"),
        lambda service, match, params: reports.weekly_report(service, params),
    ),
    Route(
        "report_monthly",
        re.compile(r"^/api/ledger/reports/monthly$"),
        lambda service, match, params: reports.monthly_report(service, params),
    ),
    Route(
        "report_range",
        re.compile(r"^/api/ledger/reports/range$"),
        lambda service, match, params: reports.range_report(service, params),
    ),
    Route(
        "report_trend",
        re.compile(r"^/api/ledger/reports/trend$"),
        lambda service, match, params: reports.trend_report(service, params),
    ),
    Route(
        "budgets",
        re.compile(r"^/api/ledger/budgets$"),
        lambda service, match, params: planning.budgets_response(service, params),
    ),
    Route(
        "projects",
        re.compile(r"^/api/ledger/projects$"),
        lambda service, match, params: planning.projects_response(service, params),
    ),
    Route(
        "project",
        re.compile(r"^/api/ledger/projects/(?P<id>[^/]+)$"),
        lambda service, match, params: planning.project_detail(service, unquote(match.group("id"))),
    ),
    Route(
        "goals",
        re.compile(r"^/api/ledger/goals$"),
        lambda service, match, params: planning.goals_response(service, params),
    ),
    Route(
        "goal",
        re.compile(r"^/api/ledger/goals/(?P<id>[^/]+)$"),
        lambda service, match, params: planning.goal_detail(service, unquote(match.group("id"))),
    ),
    Route(
        "reconciliations",
        re.compile(r"^/api/ledger/reconciliations$"),
        lambda service, match, params: planning.reconciliations_response(service, params),
    ),
    Route(
        "recurring",
        re.compile(r"^/api/ledger/recurring$"),
        lambda service, match, params: planning.recurring_response(service),
    ),
)


def resolve(path: str, query: str) -> tuple[Route, re.Match[str], QueryParams]:
    normalized = path.rstrip("/") or "/"
    for route in ROUTES:
        match = route.pattern.match(normalized)
        if match:
            params = QueryParams.parse(query, ALLOWED_PARAMS[route.name])
            return route, match, params
    raise router_not_found()
