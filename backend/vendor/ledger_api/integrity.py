"""The supported data range: one read-only integrity audit (R5 §2).

The API deliberately supports only data a correct writer can produce.  Instead
of handling every schema-legal-but-never-written shape inside each read path,
this module defines the supported range as six named rules and reports how many
rows fall outside it.  A row that breaks a rule is *not* supported input: the
API's only obligation towards it is to never serve a number computed from it,
which it does by refusing to start (``create_server``) or by failing closed per
request (:class:`IntegrityGate`).

Rules (one independent function each, all read-only):

===== ==========================================================================
I1    ``amount`` / ``signed_amount`` are finite numbers (not inf, NaN, text, NULL)
I2    both are exactly representable as an integer minor of the row currency
      through :func:`ledger_api.money.exact_minor` -- the same function every
      read path uses for a NULL ``*_minor``, with the one shared float-artefact
      tolerance (R6 §1C) -- and fit SQLite's int64
I3    each non-NULL ``amount_minor`` / ``signed_amount_minor`` equals the exact
      conversion of its own amount; a single NULL side (either direction) and
      both NULL are legal (R6 §1B)
I4    ``timestamp`` parses to an instant with an explicit UTC offset and the
      stored ``date`` is literally ``YYYY-MM-DD`` and that instant's
      Asia/Taipei date (R6 §1A: compared as stored, never stripped)
I5    ``currency`` exists in the ``currencies`` table
I6    no category key (main or sub) contains the synthetic ``__none__`` marker
      the category drill-down reserves for itself
===== ==========================================================================

A report contains counts and at most :data:`MAX_SAMPLE_IDS` row ids per rule --
never an amount, merchant, note or any other stored value.  Adding a rule is the
only sanctioned way to reject a new "a writer should never produce this" shape
(R5 §2 I7); read paths must not grow their own ad-hoc guards.
"""

from __future__ import annotations

import math
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Iterable

from .errors import ApiError
from .meta import Metadata, load_metadata
from .money import exact_minor
from .timeutil import TAIPEI

#: Rule ids in report order.
RULES: tuple[str, ...] = ("I1", "I2", "I3", "I4", "I5", "I6")

#: Rules that only report instead of blocking.  R5 §2: a rule that fires on the
#: real copy is demoted here -- with its counts reported to the orchestrator --
#: and is never loosened to make data pass.  Empty means every rule blocks.
DEFAULT_WARN_RULES: tuple[str, ...] = ()

#: The one fixed, non-revealing message a request gets while the audit fails.
INTERNAL_ERROR_MESSAGE = "伺服器內部錯誤"

#: How many violating row ids a rule may report (R5 §2).
MAX_SAMPLE_IDS = 5

#: Largest finite IEEE-754 double; SQLite stores anything beyond it as +/-Inf.
#: Complementary to ``typeof()``: no NaN can be stored in a REAL column at all
#: (sqlite3 binds NaN as NULL and this schema is NOT NULL), so a non-finite
#: value is always one of these two infinities.
_REAL_MAX_SQL = repr(1.7976931348623157e308)
_NOT_FINITE = (
    "(amount IS NULL OR typeof(amount) NOT IN ('integer','real')"
    f" OR amount > {_REAL_MAX_SQL} OR amount < -{_REAL_MAX_SQL}"
    " OR signed_amount IS NULL OR typeof(signed_amount) NOT IN ('integer','real')"
    f" OR signed_amount > {_REAL_MAX_SQL} OR signed_amount < -{_REAL_MAX_SQL})"
)

#: I6 targets: every column that stores a category key, with the id column used
#: for the (id-only) sample.  ``categories.parent_category`` is the "sub" side
#: of the tree; the rest are plain category references.
_CATEGORY_KEY_TARGETS: tuple[tuple[str, str, str], ...] = (
    ("transactions", "id", "instr(coalesce(category_key,''),'__none__') > 0"),
    (
        "categories",
        "rowid",
        "instr(coalesce(category_key,''),'__none__') > 0"
        " OR instr(coalesce(parent_category,''),'__none__') > 0",
    ),
    ("budgets", "rowid", "instr(coalesce(category_key,''),'__none__') > 0"),
    ("project_budgets", "rowid", "instr(coalesce(category_key,''),'__none__') > 0"),
    ("category_aliases", "rowid", "instr(coalesce(category_key,''),'__none__') > 0"),
)


@dataclass(frozen=True)
class RuleResult:
    """One rule's outcome: a count plus at most five row ids."""

    rule: str
    violations: int
    sample_ids: tuple[int, ...] = ()
    severity: str = "enforce"

    @property
    def blocking(self) -> bool:
        return self.violations > 0 and self.severity != "warn"


@dataclass(frozen=True)
class Report:
    """The audit result.  Counts and ids only -- never stored content."""

    results: tuple[RuleResult, ...]
    duration_ms: float
    data_version: int

    @property
    def blocking(self) -> tuple[RuleResult, ...]:
        return tuple(result for result in self.results if result.blocking)

    @property
    def ok(self) -> bool:
        return not self.blocking

    def counts(self) -> dict[str, int]:
        return {result.rule: result.violations for result in self.results}

    def failure_line(self) -> str:
        """``I1=2 I3=1`` -- the only thing a failed startup prints."""
        return " ".join(f"{result.rule}={result.violations}" for result in self.blocking)


# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------
def data_version(connection: sqlite3.Connection) -> int:
    """``PRAGMA data_version``: changes when another connection commits."""

    row = connection.execute("PRAGMA data_version").fetchone()
    return 0 if row is None else int(row[0])


def _finite(value: object) -> Decimal | None:
    """Exact decimal for a stored amount, or ``None`` when it is not a number."""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value)) if math.isfinite(value) else None
    return None


def _stored_minor(value: object) -> int | None:
    """Integer value of a stored ``*_minor`` column, or ``None`` when unusable.

    ``*_minor`` is an INTEGER column, but SQLite affinity still stores a value it
    cannot convert as TEXT (a writer bug or a hand edit), so the audit must
    classify that as a violation instead of raising while comparing.
    """

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value == int(value) else None
    return None


def _count_and_ids(
    connection: sqlite3.Connection,
    count_sql: str,
    ids_sql: str,
    params: Iterable[object] = (),
) -> tuple[int, tuple[int, ...]]:
    total = int(connection.execute(count_sql, tuple(params)).fetchone()[0])
    ids = tuple(int(row[0]) for row in connection.execute(ids_sql, tuple(params)))
    return total, ids


def _sql_rule(
    connection: sqlite3.Connection, table: str, id_column: str, where: str
) -> tuple[int, tuple[int, ...]]:
    return _count_and_ids(
        connection,
        f"SELECT COUNT(*) FROM {table} WHERE {where}",
        f"SELECT {id_column} FROM {table} WHERE {where} ORDER BY {id_column} LIMIT {MAX_SAMPLE_IDS}",
    )


# ---------------------------------------------------------------------------
# I1  finite numeric amounts
# ---------------------------------------------------------------------------
def check_i1(connection: sqlite3.Connection) -> RuleResult:
    """I1: inf / NaN / text / NULL amounts are not supported input."""

    total, ids = _sql_rule(connection, "transactions", "id", _NOT_FINITE)
    return RuleResult("I1", total, ids)


# ---------------------------------------------------------------------------
# I2  exactly representable minor units
# ---------------------------------------------------------------------------
def check_i2(connection: sqlite3.Connection, meta: Metadata) -> RuleResult:
    """I2: both amounts must convert to an exact int64 minor of their currency.

    :func:`ledger_api.money.exact_minor` is the very function every read path
    resolves a NULL ``*_minor`` with, so a row is supported exactly when the
    read path can represent it.  The two amounts are judged independently
    (R6 §2 P2): a non-number on one side is I1's finding and does not stop the
    other side from being checked, so each rule's count stays truthful.
    """

    total = 0
    ids: list[int] = []
    for row in connection.execute(
        "SELECT id, amount, signed_amount, currency FROM transactions ORDER BY id"
    ):
        row_id, amount, signed, currency = row[0], row[1], row[2], row[3]
        exponent = meta.exponent(str(currency))
        violation = False
        for value in (amount, signed):
            if _finite(value) is None:
                # R6 §2 P2: I1 owns a non-number; the other column is still
                # judgeable, so do not skip the row.
                continue
            if exact_minor(None, value, exponent) is None:
                violation = True
        if violation:
            total += 1
            if len(ids) < MAX_SAMPLE_IDS:
                ids.append(int(row_id))
    return RuleResult("I2", total, tuple(ids))


# ---------------------------------------------------------------------------
# I3  stored minor units agree with the stored amounts
# ---------------------------------------------------------------------------
def check_i3(connection: sqlite3.Connection, meta: Metadata) -> RuleResult:
    """I3: each stored ``*_minor`` column agrees with its own amount.

    R6 §1B: ``amount_minor`` and ``signed_amount_minor`` are judged
    **independently**.  A column is a violation only when it is non-NULL and
    disagrees with the exact conversion of the amount it belongs to; a single
    NULL side -- in either direction -- is legal, and both NULL is the
    documented exact fallback (R4 §2 P1-4).  I2 already guarantees both amounts
    convert exactly, so every read path's "minor if present, else the exact
    conversion" resolves the NULL side to the stored amount.

    A column whose amount is not a finite number is left to I1, and one whose
    amount has no exact minor is left to I2: the other column is still judged
    on its own (R6 §2 P2), so the per-rule counts stay truthful.
    """

    total = 0
    ids: list[int] = []
    for row in connection.execute(
        "SELECT id, amount, signed_amount, amount_minor, signed_amount_minor, currency"
        " FROM transactions ORDER BY id"
    ):
        row_id, amount, signed = row[0], row[1], row[2]
        amount_minor, signed_minor, currency = row[3], row[4], row[5]
        exponent = meta.exponent(str(currency))
        violation = False
        for minor_value, real_value in (
            (amount_minor, amount),
            (signed_minor, signed),
        ):
            if minor_value is None:
                continue
            stored = _stored_minor(minor_value)
            if stored is None:
                violation = True
                continue
            expected = exact_minor(None, real_value, exponent)
            if expected is None:
                # Not judgeable for this column: I1 owns a non-number and I2
                # owns an amount without an exact minor.
                continue
            if stored != expected:
                violation = True
        if violation:
            total += 1
            if len(ids) < MAX_SAMPLE_IDS:
                ids.append(int(row_id))
    return RuleResult("I3", total, tuple(ids))


# ---------------------------------------------------------------------------
# I4  timestamp / date agree in Asia/Taipei
# ---------------------------------------------------------------------------
#: R6 §1A: the stored date must be *literally* ten characters.  Every read path
#: compares ``transactions.date`` as a string (range filters, GROUP BY, the
#: date column), so accepting a padded or suffixed value here would let the audit
#: pass data whose day attribution the read paths cannot reproduce.  The audit
#: therefore never normalises the stored value to fit the data.
_DATE_LITERAL = re.compile(r"\d{4}-\d{2}-\d{2}")


def _taipei_date_matches(timestamp: object, stored_date: object) -> bool:
    text = "" if timestamp is None else str(timestamp).strip()
    if len(text) < 19:
        return False
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return False
    if parsed.tzinfo is None:
        # A naive timestamp is not an instant; v1 writers always stored +08:00.
        return False
    # R6 §1A: ``fullmatch`` on the *stored* string -- no ``strip()``, no prefix
    # slice, no timezone suffix.  A value the read paths would group under a
    # different day is unsupported input, not something to normalise away.
    if not isinstance(stored_date, str) or _DATE_LITERAL.fullmatch(stored_date) is None:
        return False
    return parsed.astimezone(TAIPEI).date().isoformat() == stored_date


def check_i4(connection: sqlite3.Connection) -> RuleResult:
    """I4: ``timestamp`` is an explicit-offset instant and ``date`` is its day."""

    total = 0
    ids: list[int] = []
    for row in connection.execute("SELECT id, timestamp, date FROM transactions ORDER BY id"):
        if not _taipei_date_matches(row[1], row[2]):
            total += 1
            if len(ids) < MAX_SAMPLE_IDS:
                ids.append(int(row[0]))
    return RuleResult("I4", total, tuple(ids))


# ---------------------------------------------------------------------------
# I5  currency exists
# ---------------------------------------------------------------------------
def check_i5(connection: sqlite3.Connection) -> RuleResult:
    """I5: the row currency must exist in ``currencies``."""

    where = "NOT EXISTS (SELECT 1 FROM currencies c WHERE c.code = transactions.currency)"
    total, ids = _sql_rule(connection, "transactions", "id", where)
    return RuleResult("I5", total, ids)


# ---------------------------------------------------------------------------
# I6  no reserved __none__ category key
# ---------------------------------------------------------------------------
def check_i6(connection: sqlite3.Connection) -> RuleResult:
    """I6: no stored category key may collide with the synthetic ``__none__``.

    Only ids are reported (``rowid`` for the reference tables), so a violated
    category key is never echoed.
    """

    total = 0
    ids: list[int] = []
    for table, id_column, where in _CATEGORY_KEY_TARGETS:
        found, samples = _sql_rule(connection, table, id_column, where)
        total += found
        for sample in samples:
            if len(ids) < MAX_SAMPLE_IDS:
                ids.append(sample)
    return RuleResult("I6", total, tuple(ids))


CHECKS = (
    ("I1", check_i1),
    ("I2", check_i2),
    ("I3", check_i3),
    ("I4", check_i4),
    ("I5", check_i5),
    ("I6", check_i6),
)


# ---------------------------------------------------------------------------
# the audit
# ---------------------------------------------------------------------------
def _load_metadata(connection: sqlite3.Connection) -> Metadata:
    """Load the metadata snapshot even on a connection without a Row factory.

    Every API connection uses ``sqlite3.Row`` (``ledger_api.db``), but the audit
    is also callable from a bare connection (a migration check, a test); the row
    factory is restored afterwards so the caller's connection is left as it was.
    """

    previous = connection.row_factory
    if previous is not sqlite3.Row:
        connection.row_factory = sqlite3.Row
    try:
        return load_metadata(connection)
    finally:
        if previous is not sqlite3.Row:
            connection.row_factory = previous


def audit(
    connection: sqlite3.Connection,
    meta: Metadata | None = None,
    *,
    warn_rules: Iterable[str] = DEFAULT_WARN_RULES,
) -> Report:
    """Run every rule once and return counts plus at most five row ids each.

    Read-only: the audit never writes, and the report never carries stored
    content.  *meta* is the metadata snapshot the read paths use (for the
    currency exponents); it is loaded from *connection* when omitted.
    """

    started = time.perf_counter()
    metadata = meta if meta is not None else _load_metadata(connection)
    warn = frozenset(str(rule).strip().upper() for rule in warn_rules)
    results: list[RuleResult] = []
    for name, check in CHECKS:
        if name in ("I2", "I3"):
            result = check(connection, metadata)  # type: ignore[operator]
        else:
            result = check(connection)  # type: ignore[operator]
        results.append(
            RuleResult(
                rule=name,
                violations=result.violations,
                sample_ids=result.sample_ids,
                severity="warn" if name in warn else "enforce",
            )
        )
    duration = (time.perf_counter() - started) * 1000.0
    return Report(tuple(results), round(duration, 1), data_version(connection))


class IntegrityGate:
    """Per-request fail-closed gate keyed on ``PRAGMA data_version``.

    ``check`` re-runs the audit only when another connection has committed
    since the cached run, and raises the contract's fixed ``INTERNAL_ERROR``
    while the audit fails, so no endpoint can serve a number derived from
    unsupported data.  The next successful run clears the failure automatically
    (R5 §2).  Instances live on the server's database thread only.
    """

    def __init__(self, *, warn_rules: Iterable[str] = DEFAULT_WARN_RULES) -> None:
        self._warn_rules = tuple(warn_rules)
        self._report: Report | None = None

    @property
    def report(self) -> Report | None:
        return self._report

    def seed(self, report: Report) -> None:
        """Accept the startup report so the first request does not repeat it."""

        self._report = report

    def check(self, connection: sqlite3.Connection) -> Report:
        report = self._report
        if report is None or data_version(connection) != report.data_version:
            report = audit(connection, warn_rules=self._warn_rules)
            self._report = report
        if not report.ok:
            raise ApiError("INTERNAL_ERROR", INTERNAL_ERROR_MESSAGE)
        return report
