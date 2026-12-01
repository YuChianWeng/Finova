"""v1 -> v2 structural migration (TECH-SPEC §3, §4, §14.3).

The migration only adds structure (tables, columns, indexes, one view) and
fills the three structural backfills named by the card: ``amount_minor`` /
``signed_amount_minor``, ``accounts.account_group`` and ``categories.kind``.
It never rewrites an existing column: every original column of every existing
row is digested before and after and must be byte-identical.

Flow (§4 steps 1-7):

1. prechecks (schema_version 1, integrity_check ok, foreign_key_check empty)
2. SQLite backup API backup + verification (row counts and digests)
3. full rehearsal on a copy of that backup
4. one ``BEGIN IMMEDIATE`` transaction on the target: DDL + backfills
5. in-transaction verification (digests, FK, integrity, amount exceptions)
6. ``COMMIT`` with ``meta.schema_version`` flipped to 2 in the same transaction
7. report (counts and hashes only)

There is deliberately no reverse DDL (§4 step 8): restore the step-2 backup.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from . import db, schema_v1, schema_v2

TZ_TAIPEI = ZoneInfo("Asia/Taipei")

ERROR_UNSUPPORTED_TARGET = "UNSUPPORTED_TARGET"
ERROR_DB_NOT_FOUND = "DB_NOT_FOUND"
ERROR_SCHEMA_VERSION_MISSING = "SCHEMA_VERSION_MISSING"
ERROR_SCHEMA_VERSION_UNSUPPORTED = "SCHEMA_VERSION_UNSUPPORTED"
ERROR_PRECHECK_FAILED = "PRECHECK_FAILED"
ERROR_BACKUP_FAILED = "BACKUP_FAILED"
ERROR_BACKUP_VERIFICATION_FAILED = "BACKUP_VERIFICATION_FAILED"
ERROR_REHEARSAL_FAILED = "REHEARSAL_FAILED"
ERROR_MIGRATION_FAILED = "MIGRATION_FAILED"
ERROR_VERIFICATION_FAILED = "VERIFICATION_FAILED"
ERROR_DRY_RUN_MODIFIED_FILE = "DRY_RUN_MODIFIED_FILE"
ERROR_RESTORE_FAILED = "RESTORE_FAILED"
ERROR_RESTORE_REFUSED_INVALID_BACKUP = "RESTORE_REFUSED_INVALID_BACKUP"
ERROR_RESTORE_TARGET_BUSY = "RESTORE_TARGET_BUSY"

# R4 §2A: explicit phase state.  The phase is updated exactly at the line where
# the commit succeeds (``COMMIT`` for migrate, ``os.replace`` for restore) and
# never inferred from where an exception happened.
PHASE_PRE_COMMIT = "pre_commit"
PHASE_COMMITTED = "committed"
PHASE_DRY_RUN = "dry_run"

REPORT_STATUS_COMMITTED_FAILED = "committed_report_failed"
REPORT_STATUS_RESTORED_FAILED = "restored_report_failed"
REPORT_STATUS_DRY_RUN_FAILED = "dry_run_report_failed"


class _PhaseTracker:
    """One command's phase, advanced only on the successful commit line."""

    def __init__(self, phase: str):
        self.phase = phase
        self.facts: MigrationFacts | None = None
        self.extra: dict[str, Any] | None = None

    def mark_committed(self, facts: "MigrationFacts | None" = None) -> None:
        """Advance to COMMITTED; the caller invokes this on the commit line only."""
        self.phase = PHASE_COMMITTED
        if facts is not None:
            self.facts = facts


class _SidecarRegistry:
    """The ``-journal``/``-wal``/``-shm`` names this call is allowed to remove.

    A user-provided target is checked exactly once at entry; the names proven
    absent there are registered here and any file that later appears at one of
    them is this call's own artefact (R4 §2C).  Tool-created databases register
    their sidecar names without a check.  The first cleanup exception is kept
    on :attr:`failure` so a post-commit cleanup failure can still report the
    original errno instead of a flattened string (R5 §2.3).
    """

    def __init__(self) -> None:
        self._names: list[str] = []
        self.failure: BaseException | None = None

    def add(self, names) -> None:
        for name in names:
            if name not in self._names:
                self._names.append(name)

    def names_for(self, value: str | os.PathLike[str]) -> tuple[str, ...]:
        return db._sidecar_candidates(value)

    def claim_if_absent(
        self, value: str | os.PathLike[str]
    ) -> db._SidecarOwnership | None:
        """Register the three names only when all are absent right now."""
        names = self.names_for(value)
        for candidate in names:
            if db._lstat_sidecar(candidate) is not None:
                return None
        self.add(names)
        return db._SidecarOwnership(names)

    def cleanup(self) -> dict[str, Any]:
        """Remove registered names that are regular files of this UID.

        A non-empty ``-wal`` is never deleted (it may still hold committed
        pages) and is reported as a leftover instead.  The first failure is
        preserved as an exception on :attr:`failure`; later iterations still
        run so the report lists everything that stayed behind.
        """
        removed: list[str] = []
        leftovers: list[str] = []
        failures: list[str] = []
        for candidate in self._names:
            try:
                info = os.lstat(candidate)
            except FileNotFoundError:
                removed.append(candidate)
                continue
            except OSError as exc:
                failures.append(f"cannot inspect {candidate}: {exc}")
                if self.failure is None:
                    self.failure = db.CleanupFailed(
                        f"{db.ERROR_CLEANUP_FAILED}: cannot inspect {candidate}: {exc}"
                    )
                    self.failure.__cause__ = exc
                continue
            if candidate.endswith("-wal") and info.st_size > 0:
                leftovers.append(candidate)
                continue
            try:
                db._remove_created_sidecar(candidate)
            except db.CleanupFailed as exc:
                failures.append(str(exc))
                if self.failure is None:
                    self.failure = exc
            if os.path.lexists(candidate):
                leftovers.append(candidate)
            else:
                removed.append(candidate)
        return {"removed": removed, "leftovers": leftovers, "failures": failures}


def _assert_output_sidecar_names(
    databases: tuple[str | os.PathLike[str], ...],
    outputs: tuple[str | os.PathLike[str] | None, ...],
) -> None:
    """R4 §2D: an output may not be named like a participating DB sidecar.

    Comparison happens on resolved paths (symlinks followed) and on inode
    identity (hardlinks), before the first side effect.
    """
    guarded: dict[str, str] = {}
    for database in databases:
        canonical = db.canonical_path(database)
        if canonical is None:
            continue
        for candidate in db._sidecar_paths(canonical):
            guarded[candidate.casefold()] = candidate
    guarded_inodes: set[tuple[int, int]] = set()
    for candidate in guarded.values():
        info = db._stat_optional(candidate)
        if info is not None:
            guarded_inodes.add((info.st_dev, info.st_ino))
    for output in outputs:
        if output is None:
            continue
        canonical = db.canonical_path(output)
        if canonical is None:
            continue
        if canonical.casefold() in guarded:
            raise MigrationError(
                "PATH_COLLISION",
                f"output path {output} equals a database sidecar name",
                step="precheck",
            )
        info = db._stat_optional(canonical)
        if info is not None and (info.st_dev, info.st_ino) in guarded_inodes:
            raise MigrationError(
                "PATH_COLLISION",
                f"output path {output} is a hardlink to a database sidecar",
                step="precheck",
            )


def _raise_cleanup_failure(cleanup: dict[str, Any], exc: BaseException | None) -> None:
    problems = list(cleanup.get("failures", ())) + list(cleanup.get("leftovers", ()))
    if not problems:
        return
    error = db.CleanupFailed(
        f"{db.ERROR_CLEANUP_FAILED}: could not clean up this call's sidecars: "
        + "; ".join(problems)
    )
    if exc is not None:
        raise error from exc
    raise error


FaultHook = Callable[[str, sqlite3.Connection], None]


class MigrationError(RuntimeError):
    """A migration/restore failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str, *, step: str | None = None):
        self.code = code
        self.step = step
        super().__init__(f"{code}: {message}")


@dataclass
class TableDigest:
    name: str
    columns: tuple[str, ...]
    pk: tuple[str, ...]
    rows: int
    digest: str

    def as_report(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "rows": self.rows,
            "digest": self.digest,
        }


@dataclass
class MigrationFacts:
    tables_before: dict[str, TableDigest] = field(default_factory=dict)
    tables_after: dict[str, TableDigest] = field(default_factory=dict)
    new_tables: list[str] = field(default_factory=list)
    new_views: list[str] = field(default_factory=list)
    new_indexes: list[str] = field(default_factory=list)
    new_columns: dict[str, list[str]] = field(default_factory=dict)
    integrity_check: str = ""
    foreign_key_violations: int = 0
    amount_rows: int = 0
    amount_backfilled: int = 0
    amount_null: int = 0
    amount_exceptions: int = 0
    account_group_by_group: dict[str, int] = field(default_factory=dict)
    account_group_fallback: int = 0
    account_group_null: int = 0
    category_kind_by_kind: dict[str, int] = field(default_factory=dict)
    conservation_before: dict[str, Any] = field(default_factory=dict)
    conservation_after: dict[str, Any] = field(default_factory=dict)
    meta_before: dict[str, tuple[str, str]] = field(default_factory=dict)
    meta_schema_version_after: str = ""
    meta_other_rows_equal: bool = False
    committed: bool = False

    def digest_map(self) -> dict[str, str]:
        return {name: item.digest for name, item in self.tables_after.items()}


def now_taipei() -> str:
    return datetime.now(TZ_TAIPEI).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def stamp_taipei() -> str:
    return datetime.now(TZ_TAIPEI).strftime("%Y%m%d-%H%M%S")


def sha256_file(path: str | os.PathLike[str]) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _json_row(values: tuple[Any, ...]) -> bytes:
    return json.dumps(
        list(values), ensure_ascii=False, separators=(",", ":"), default=repr
    ).encode("utf-8")


def table_spec(connection: sqlite3.Connection, table: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return (original columns, primary key columns) for *table*."""

    info = connection.execute(f"PRAGMA table_info({_quote_ident(table)})").fetchall()
    columns = tuple(row[1] for row in info)
    pk = tuple(
        row[1] for row in sorted((r for r in info if r[5] > 0), key=lambda r: r[5])
    )
    return columns, pk


def digest_table(
    connection: sqlite3.Connection,
    table: str,
    columns: tuple[str, ...] | None = None,
    pk: tuple[str, ...] | None = None,
) -> TableDigest:
    if columns is None or pk is None:
        columns, pk = table_spec(connection, table)
    if not columns:
        raise MigrationError("SCHEMA_INVALID", f"table {table} has no columns")
    order = ", ".join(_quote_ident(name) for name in pk) if pk else "rowid"
    select = ", ".join(_quote_ident(name) for name in columns)
    digest = hashlib.sha256()
    rows = 0
    for row in connection.execute(
        f"SELECT {select} FROM {_quote_ident(table)} ORDER BY {order}"
    ):
        digest.update(_json_row(tuple(row)))
        digest.update(b"\n")
        rows += 1
    return TableDigest(
        name=table, columns=tuple(columns), pk=tuple(pk), rows=rows, digest=digest.hexdigest()
    )


def snapshot_tables(
    connection: sqlite3.Connection,
    tables: tuple[str, ...],
    specs: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] | None = None,
) -> dict[str, TableDigest]:
    result: dict[str, TableDigest] = {}
    for table in tables:
        columns, pk = specs[table] if specs else table_spec(connection, table)
        result[table] = digest_table(connection, table, columns, pk)
    return result


def read_schema_version(connection: sqlite3.Connection) -> str:
    try:
        row = connection.execute(
            "SELECT value FROM meta WHERE key='schema_version'"
        ).fetchone()
    except sqlite3.Error as exc:
        raise MigrationError(
            ERROR_SCHEMA_VERSION_MISSING, f"cannot read meta.schema_version: {exc}"
        ) from exc
    if row is None:
        raise MigrationError(ERROR_SCHEMA_VERSION_MISSING, "meta.schema_version is missing")
    return str(row[0])


def integrity_check(connection: sqlite3.Connection) -> str:
    rows = connection.execute("PRAGMA integrity_check").fetchall()
    if len(rows) == 1 and str(rows[0][0]).lower() == "ok":
        return "ok"
    return "; ".join(str(row[0]) for row in rows)


def foreign_key_violations(connection: sqlite3.Connection) -> int:
    return len(connection.execute("PRAGMA foreign_key_check").fetchall())


# ---------------------------------------------------------------------------
# Conservation (§14.4): identical query before and after; totals compared as
# exact decimals, never floats, so SQLite's row order cannot change the result.
# ---------------------------------------------------------------------------

CONSERVATION_SQL = """
SELECT substr(date, 1, 7) AS month,
       currency,
       transaction_type,
       amount
FROM transactions
ORDER BY id
"""


def conservation_snapshot(connection: sqlite3.Connection) -> dict[str, Any]:
    totals: dict[tuple[str, str], list[Any]] = {}
    for month, currency, transaction_type, amount in connection.execute(CONSERVATION_SQL):
        bucket = totals.setdefault((str(month), str(currency)), [Decimal(0), Decimal(0), 0])
        value = Decimal(str(amount))
        if transaction_type == "income":
            bucket[0] += value
        elif transaction_type in ("expense", "loan_interest_payment"):
            bucket[1] += value
        bucket[2] += 1
    series = [
        [month, currency, str(income), str(expense), count]
        for (month, currency), (income, expense, count) in sorted(totals.items())
    ]
    digest = hashlib.sha256(
        json.dumps(series, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {"periods": len(series), "digest": digest}


def _to_minor(value: float, exponent: int) -> int:
    scaled = Decimal(str(value)) * (Decimal(10) ** exponent)
    return int(scaled.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def _abs_to_minor(value: float, exponent: int) -> int:
    return _to_minor(abs(value), exponent)


# ---------------------------------------------------------------------------
# Backfills (§4 step 5, structural only)
# ---------------------------------------------------------------------------


def backfill_amounts(connection: sqlite3.Connection) -> dict[str, int]:
    exponents = {
        str(code): int(exp)
        for code, exp in connection.execute("SELECT code, minor_exponent FROM currencies")
    }
    rows = connection.execute(
        "SELECT id, amount, signed_amount, currency FROM transactions ORDER BY id"
    ).fetchall()
    updates: list[tuple[int, int, int]] = []
    exceptions = 0
    for row_id, amount, signed_amount, currency in rows:
        exponent = exponents.get(str(currency))
        if exponent is None:
            exceptions += 1
            continue
        updates.append(
            (
                _abs_to_minor(float(amount), exponent),
                _to_minor(float(signed_amount), exponent),
                int(row_id),
            )
        )
    connection.executemany(
        "UPDATE transactions SET amount_minor=?, signed_amount_minor=? WHERE id=?", updates
    )
    nulls = connection.execute(
        "SELECT COUNT(*) FROM transactions"
        " WHERE amount_minor IS NULL OR signed_amount_minor IS NULL"
    ).fetchone()[0]
    # Re-check against the stored values: abs(amount*10^exp - amount_minor) > 0.5
    verify_exceptions = 0
    for amount, signed_amount, currency, minor, signed_minor in connection.execute(
        "SELECT amount, signed_amount, currency, amount_minor, signed_amount_minor"
        " FROM transactions"
    ):
        exponent = exponents.get(str(currency))
        if exponent is None or minor is None or signed_minor is None:
            verify_exceptions += 1
            continue
        scale = Decimal(10) ** exponent
        if abs(Decimal(str(abs(amount))) * scale - Decimal(int(minor))) > Decimal("0.5"):
            verify_exceptions += 1
        elif abs(Decimal(str(signed_amount)) * scale - Decimal(int(signed_minor))) > Decimal("0.5"):
            verify_exceptions += 1
    return {
        "rows": len(rows),
        "updates": len(updates),
        "null": int(nulls),
        "exceptions": max(exceptions, verify_exceptions),
    }


def backfill_account_groups(connection: sqlite3.Connection) -> dict[str, Any]:
    rows = connection.execute(
        "SELECT account_key, account_type FROM accounts ORDER BY account_key"
    ).fetchall()
    counts: dict[str, int] = {}
    updates: list[tuple[str, str]] = []
    fallback = 0
    for account_key, account_type in rows:
        group = schema_v2.ACCOUNT_GROUP_MAP.get(str(account_key))
        if group is None:
            group = schema_v2.ACCOUNT_GROUP_FALLBACK_BY_TYPE.get(str(account_type), "other")
            fallback += 1
        counts[group] = counts.get(group, 0) + 1
        updates.append((group, str(account_key)))
    connection.executemany(
        "UPDATE accounts SET account_group=? WHERE account_key=?", updates
    )
    nulls = connection.execute(
        "SELECT COUNT(*) FROM accounts WHERE account_group IS NULL"
    ).fetchone()[0]
    return {"assigned": len(updates), "by_group": counts, "fallback": fallback, "null": int(nulls)}


def backfill_category_kinds(connection: sqlite3.Connection) -> dict[str, Any]:
    keys = [str(row[0]) for row in connection.execute("SELECT category_key FROM categories")]
    counts: dict[str, int] = {}
    updates: list[tuple[str, str]] = []
    for key in keys:
        if key == schema_v2.CATEGORY_KIND_INCOME:
            kind = "income"
        elif key in schema_v2.CATEGORY_KIND_SYSTEM:
            kind = "system"
        else:
            kind = schema_v2.CATEGORY_KIND_DEFAULT
        counts[kind] = counts.get(kind, 0) + 1
        updates.append((kind, key))
    connection.executemany("UPDATE categories SET kind=? WHERE category_key=?", updates)
    nulls = connection.execute(
        "SELECT COUNT(*) FROM categories WHERE kind IS NULL"
    ).fetchone()[0]
    return {"assigned": len(updates), "by_kind": counts, "null": int(nulls)}


# ---------------------------------------------------------------------------
# Schema conformance
# ---------------------------------------------------------------------------

REQUIRED_COLUMN_FLAGS: tuple[tuple[str, str, str, int, str | None], ...] = (
    ("transactions", "version", "INTEGER", 1, "1"),
    ("accounts", "sort_order", "INTEGER", 1, "0"),
    ("accounts", "reconcile_reminder_days", "INTEGER", 1, "30"),
    ("categories", "kind", "TEXT", 1, "'expense'"),
    ("categories", "sort_order", "INTEGER", 1, "0"),
    ("categories", "is_hidden", "INTEGER", 1, "0"),
    ("categories", "is_fixed_expense", "INTEGER", 1, "0"),
)


def schema_conformance(connection: sqlite3.Connection) -> dict[str, Any]:
    tables = {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    views = {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type='view'")
    }
    indexes = {
        str(row[0])
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type='index'")
    }
    missing_tables = [name for name in schema_v2.NEW_TABLES if name not in tables]
    missing_views = [name for name in schema_v2.NEW_VIEWS if name not in views]
    missing_indexes = [name for name in schema_v2.NEW_INDEXES if name not in indexes]
    missing_columns: dict[str, list[str]] = {}
    for table, expected in schema_v2.NEW_COLUMNS.items():
        present = {str(row[1]) for row in connection.execute(f"PRAGMA table_info({_quote_ident(table)})")}
        absent = [name for name in expected if name not in present]
        if absent:
            missing_columns[table] = absent
    flag_errors: list[str] = []
    for table, column, col_type, notnull, default in REQUIRED_COLUMN_FLAGS:
        info = connection.execute(f"PRAGMA table_info({_quote_ident(table)})").fetchall()
        match = [row for row in info if row[1] == column]
        if not match:
            flag_errors.append(f"{table}.{column}: missing")
            continue
        _, _, actual_type, actual_notnull, actual_default, _ = match[0]
        if str(actual_type).upper() != col_type or int(actual_notnull) != notnull:
            flag_errors.append(
                f"{table}.{column}: expected {col_type} NOT NULL={notnull},"
                f" got {actual_type} NOT NULL={actual_notnull}"
            )
        if default is not None and str(actual_default) != default:
            flag_errors.append(
                f"{table}.{column}: expected default {default}, got {actual_default}"
            )
    result = {
        "new_tables": [name for name in schema_v2.NEW_TABLES if name in tables],
        "new_views": [name for name in schema_v2.NEW_VIEWS if name in views],
        "new_indexes": [name for name in schema_v2.NEW_INDEXES if name in indexes],
        "new_columns": {
            table: [name for name in expected if name not in missing_columns.get(table, [])]
            for table, expected in schema_v2.NEW_COLUMNS.items()
        },
        "missing_tables": missing_tables,
        "missing_views": missing_views,
        "missing_indexes": missing_indexes,
        "missing_columns": missing_columns,
        "column_flag_errors": flag_errors,
    }
    if missing_tables or missing_views or missing_indexes or missing_columns or flag_errors:
        detail = {
            "missing_tables": missing_tables,
            "missing_views": missing_views,
            "missing_indexes": missing_indexes,
            "missing_columns": missing_columns,
            "column_flag_errors": flag_errors,
        }
        raise MigrationError(
            ERROR_VERIFICATION_FAILED,
            "v2 schema does not match TECH-SPEC §3.2: "
            + json.dumps(detail, ensure_ascii=False),
            step="schema_conformance",
        )
    return result


# ---------------------------------------------------------------------------
# The transaction body
# ---------------------------------------------------------------------------


def _apply_migration(
    connection: sqlite3.Connection, fault_hook: FaultHook | None = None
) -> MigrationFacts:
    """Run DDL + backfills + verification.  Caller owns BEGIN/COMMIT."""

    def fault(stage: str) -> None:
        if fault_hook is not None:
            fault_hook(stage, connection)

    facts = MigrationFacts()
    specs = {
        table: table_spec(connection, table) for table in schema_v1.V1_DATA_TABLES
    }
    facts.tables_before = snapshot_tables(connection, schema_v1.V1_DATA_TABLES, specs)
    facts.meta_before = {
        str(key): (str(value), str(updated_at))
        for key, value, updated_at in connection.execute("SELECT key, value, updated_at FROM meta")
    }
    facts.conservation_before = conservation_snapshot(connection)
    fault("snapshot_done")

    for statement in schema_v2.STEP_ALL:
        connection.execute(statement)
    fault("ddl_done")

    amounts = backfill_amounts(connection)
    groups = backfill_account_groups(connection)
    kinds = backfill_category_kinds(connection)
    fault("backfill_done")

    facts.tables_after = snapshot_tables(connection, schema_v1.V1_DATA_TABLES, specs)
    facts.conservation_after = conservation_snapshot(connection)
    facts.amount_rows = amounts["rows"]
    facts.amount_backfilled = amounts["updates"]
    facts.amount_null = amounts["null"]
    facts.amount_exceptions = amounts["exceptions"]
    facts.account_group_by_group = groups["by_group"]
    facts.account_group_fallback = groups["fallback"]
    facts.account_group_null = groups["null"]
    facts.category_kind_by_kind = kinds["by_kind"]

    if amounts["null"] or amounts["exceptions"]:
        raise MigrationError(
            ERROR_VERIFICATION_FAILED,
            f"amount_minor backfill incomplete: null={amounts['null']}"
            f" exceptions={amounts['exceptions']}",
            step="backfill_amounts",
        )
    if groups["null"] or kinds["null"]:
        raise MigrationError(
            ERROR_VERIFICATION_FAILED,
            f"structural backfill left NULLs: account_group={groups['null']} kind={kinds['null']}",
            step="backfill_structural",
        )

    mismatches = [
        name
        for name, before in facts.tables_before.items()
        if facts.tables_after[name].digest != before.digest
        or facts.tables_after[name].rows != before.rows
    ]
    if mismatches:
        raise MigrationError(
            ERROR_VERIFICATION_FAILED,
            f"existing rows changed during migration: {', '.join(mismatches)}",
            step="digest",
        )
    if facts.conservation_before["digest"] != facts.conservation_after["digest"]:
        raise MigrationError(
            ERROR_VERIFICATION_FAILED,
            "income/expense conservation check failed",
            step="conservation",
        )

    facts.integrity_check = integrity_check(connection)
    if facts.integrity_check != "ok":
        raise MigrationError(
            ERROR_VERIFICATION_FAILED,
            f"integrity_check after migration: {facts.integrity_check}",
            step="integrity",
        )
    facts.foreign_key_violations = foreign_key_violations(connection)
    if facts.foreign_key_violations:
        raise MigrationError(
            ERROR_VERIFICATION_FAILED,
            f"foreign_key_check returned {facts.foreign_key_violations} rows",
            step="foreign_key",
        )
    schema_info = schema_conformance(connection)
    facts.new_tables = schema_info["new_tables"]
    facts.new_views = schema_info["new_views"]
    facts.new_indexes = schema_info["new_indexes"]
    facts.new_columns = schema_info["new_columns"]
    fault("verify_done")

    updated = connection.execute(
        "UPDATE meta SET value='2', updated_at=? WHERE key='schema_version'", (now_taipei(),)
    ).rowcount
    if updated != 1:
        raise MigrationError(
            ERROR_VERIFICATION_FAILED,
            f"expected to update 1 schema_version row, updated {updated}",
            step="schema_version",
        )
    meta_after = {
        str(key): (str(value), str(updated_at))
        for key, value, updated_at in connection.execute("SELECT key, value, updated_at FROM meta")
    }
    facts.meta_schema_version_after = meta_after.get("schema_version", ("", ""))[0]
    facts.meta_other_rows_equal = set(meta_after) == set(facts.meta_before) and all(
        meta_after[key] == value
        for key, value in facts.meta_before.items()
        if key != "schema_version"
    )
    if not facts.meta_other_rows_equal or facts.meta_schema_version_after != "2":
        raise MigrationError(
            ERROR_VERIFICATION_FAILED, "meta table changed unexpectedly", step="meta"
        )
    if integrity_check(connection) != "ok":
        raise MigrationError(
            ERROR_VERIFICATION_FAILED, "integrity_check failed after schema_version flip",
            step="integrity_final",
        )
    fault("before_commit")
    return facts


def run_migration(
    db_path: str | os.PathLike[str],
    *,
    dry_run: bool = False,
    fault_hook: FaultHook | None = None,
    environment: db.WriteEnvironment | None = None,
    before_commit: Callable[[MigrationFacts], None] | None = None,
    phase: "_PhaseTracker | None" = None,
) -> tuple[MigrationFacts, dict[str, Any]]:
    """Public entry: apply v2 on *db_path* after this call's own precondition.

    ``before_commit`` runs inside the open transaction, after every check and
    immediately before ``COMMIT``/``ROLLBACK``.  ``migrate_database`` uses it to
    write the report to a same-directory staging file *before* the data can
    change (R3 §2); a failure there rolls the transaction back.

    ``phase`` is the caller's explicit phase record (R4 §2A).  When given, it
    is advanced to ``COMMITTED`` immediately after ``connection.commit()``
    returns -- never earlier and never later -- so a post-commit failure is
    reported as such instead of being guessed from the exception site.

    R5 §2.2: no ownership argument is accepted here.  This public entry always
    runs the one-time entry check itself; the orchestration path that already
    did so uses :func:`_run_migration_owned` with the private record.
    """

    env = db.refresh_write_environment(environment, db_path)
    db.assert_writable_target(db_path, environment=env)
    ownership = db.assert_target_sidecars_clean(db_path, environment=env)
    return _run_migration_owned(
        db_path,
        dry_run=dry_run,
        fault_hook=fault_hook,
        environment=env,
        before_commit=before_commit,
        phase=phase,
        ownership=ownership,
    )


def _run_migration_owned(
    db_path: str | os.PathLike[str],
    *,
    dry_run: bool,
    fault_hook: FaultHook | None,
    environment: db.WriteEnvironment,
    before_commit: Callable[[MigrationFacts], None] | None,
    phase: "_PhaseTracker | None",
    ownership: db._SidecarOwnership,
) -> tuple[MigrationFacts, dict[str, Any]]:
    """Internal entry: reuse the ownership record from this command's entry check."""

    tracker = phase if phase is not None else _PhaseTracker(
        PHASE_DRY_RUN if dry_run else PHASE_PRE_COMMIT
    )
    env = environment
    sha_before = sha256_file(db_path)
    connection = db._open_rw_owned(db_path, environment=env, ownership=ownership)
    try:
        connection.execute("BEGIN IMMEDIATE")
        try:
            facts = _apply_migration(connection, fault_hook)
            if before_commit is not None:
                before_commit(facts)
            if dry_run:
                connection.rollback()
                facts.committed = False
                if fault_hook is not None:
                    fault_hook("rolled_back", connection)
            else:
                connection.commit()
                tracker.mark_committed(facts)  # R4 §2A boundary: commit succeeded
                facts.committed = True
                if fault_hook is not None:
                    fault_hook("committed", connection)
        except BaseException:
            connection.rollback()
            raise
    finally:
        connection.close()
    sha_after = sha256_file(db_path)
    extra: dict[str, Any] = {
        "file_sha256_before": sha_before,
        "file_sha256_after": sha_after,
    }
    tracker.extra = extra
    if dry_run:
        if sha_before != sha_after:
            raise MigrationError(
                ERROR_DRY_RUN_MODIFIED_FILE,
                "dry-run changed the database file bytes",
                step="dry_run",
            )
        check = db.open_readonly(db_path, environment=env)
        try:
            version = read_schema_version(check)
            tables_after = {
                str(row[0])
                for row in check.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        finally:
            check.close()
        if version != "1":
            raise MigrationError(
                ERROR_DRY_RUN_MODIFIED_FILE,
                f"dry-run left schema_version={version}",
                step="dry_run",
            )
        leaked = [name for name in schema_v2.NEW_TABLES if name in tables_after]
        if leaked:
            raise MigrationError(
                ERROR_DRY_RUN_MODIFIED_FILE,
                f"dry-run left new tables behind: {', '.join(leaked)}",
                step="dry_run",
            )
    return facts, extra


# ---------------------------------------------------------------------------
# Backup / rehearsal
# ---------------------------------------------------------------------------


def _cleanup_created_artifacts(
    *,
    databases: tuple[db.CreatedDatabase | None, ...] = (),
    files: tuple[str | os.PathLike[str] | None, ...] = (),
    directories: tuple[str | os.PathLike[str] | None, ...] = (),
) -> db.CleanupFailed | None:
    """Best-effort removal of artefacts this operation created.

    Returns the first cleanup failure instead of raising, so callers can chain
    it from the original error (``CLEANUP_FAILED`` must never be swallowed).
    Only the files registered in a :class:`finance_core.db.CreatedDatabase` are
    removed: a sidecar that existed before the call is never touched.
    """
    failure: db.CleanupFailed | None = None
    for created in databases:
        if created is None:
            continue
        try:
            db._remove_created_database(created)
        except db.CleanupFailed as exc:
            failure = failure or exc
    for path in files:
        if path is None:
            continue
        try:
            db._remove_created_file(path)
        except db.CleanupFailed as exc:
            failure = failure or exc
    for path in directories:
        if path is None:
            continue
        try:
            db._remove_empty_created_directory(path)
        except db.CleanupFailed as exc:
            failure = failure or exc
    return failure


def create_backup(
    db_path: str | os.PathLike[str],
    backup_dir: str | os.PathLike[str],
    prefix: str = "finance-before-v2",
    *,
    target: Path | None = None,
    environment: db.WriteEnvironment | None = None,
) -> Path:
    env = db.refresh_write_environment(environment, db_path, backup_dir)
    _validate_paths(db_path, backup_dir, environment=env)
    directory = Path(backup_dir)
    if target is None:
        target = _backup_target(directory, prefix)
    # R4 §2D: the backup output may not be named like a source sidecar.
    _assert_output_sidecar_names((db_path,), (target,))
    db.assert_writable_target(target, environment=env)
    if db.canonical_path(target.parent) != db.canonical_path(directory):
        raise MigrationError('PATH_COLLISION', 'backup target is outside backup directory', step='precheck')
    source_name = db.canonical_path(db_path)
    target_name = db.canonical_path(target)
    source_info = db._stat_optional(source_name) if source_name is not None else None
    target_info = db._stat_optional(target_name) if target_name is not None else None
    if source_name == target_name or (source_info is not None and target_info is not None and
                                     (source_info.st_dev, source_info.st_ino) == (target_info.st_dev, target_info.st_ino)):
        raise MigrationError('PATH_COLLISION', 'backup target collides with source', step='precheck')
    # R3 §1: the backup destination may not inherit sidecars, and this check
    # runs before the backup directory is created (the first side effect).
    ownership = db.assert_target_sidecars_clean(target, environment=env)
    created = db.CreatedDatabase(str(target), True, ownership.names)
    created_dir = db.ensure_private_directory(directory, environment=env)
    created_target = False
    try:
        source = db.open_readonly(db_path, environment=env)
        try:
            destination = db.open_new_file(target, environment=env)
            created_target = True
            try:
                source.backup(destination)
            finally:
                destination.close()
        finally:
            source.close()
    except sqlite3.Error as exc:
        cleanup = _cleanup_created_artifacts(
            databases=(created,) if created_target else (),
            directories=(directory,) if created_dir else (),
        )
        if cleanup is not None:
            raise cleanup from exc
        raise MigrationError(
            ERROR_BACKUP_FAILED, f"SQLite backup API failed: {exc}", step="backup"
        ) from exc
    except BaseException as exc:
        cleanup = _cleanup_created_artifacts(
            databases=(created,) if created_target else (),
            directories=(directory,) if created_dir else (),
        )
        if cleanup is not None:
            raise cleanup from exc
        raise
    return target


def _backup_target(directory: Path, prefix: str = 'finance-before-v2') -> Path:
    stamp = stamp_taipei()
    target = directory / f"{prefix}-{stamp}.db"
    counter = 1
    while os.path.lexists(target):
        target = directory / f"{prefix}-{stamp}-{counter}.db"
        counter += 1
    return target


def verify_backup(
    source_path: str | os.PathLike[str],
    backup_path: str | os.PathLike[str],
    *,
    environment: db.WriteEnvironment | None = None,
) -> dict[str, Any]:
    """Compare a backup with its source, both opened read-only.

    R5 §2.2: read-only opens always run their own sidecar rule; no ownership
    argument is accepted from the caller.
    """
    env = db.refresh_write_environment(
        environment, source_path, backup_path, allow_uri=True
    )
    source = db.open_readonly(source_path, environment=env)
    backup = db.open_readonly(backup_path, environment=env)
    try:
        integrity = integrity_check(backup)
        fk = foreign_key_violations(backup)
        tables = list(schema_v1.V1_DATA_TABLES) + ["meta"]
        source_digests = snapshot_tables(source, tuple(tables))
        backup_digests = snapshot_tables(backup, tuple(tables))
    finally:
        source.close()
        backup.close()
    rows: list[dict[str, Any]] = []
    problems: list[str] = []
    for table in tables:
        same = (
            source_digests[table].digest == backup_digests[table].digest
            and source_digests[table].rows == backup_digests[table].rows
        )
        rows.append(
            {
                "name": table,
                "rows": backup_digests[table].rows,
                "digest": backup_digests[table].digest,
                "matches_source": same,
            }
        )
        if not same:
            problems.append(table)
    if integrity != "ok":
        problems.append("integrity_check")
    if fk:
        problems.append("foreign_key_check")
    if problems:
        raise MigrationError(
            ERROR_BACKUP_VERIFICATION_FAILED,
            f"backup verification failed for: {', '.join(problems)}",
            step="backup_verify",
        )
    return {
        "path": str(Path(backup_path).resolve()),
        "sha256": sha256_file(backup_path),
        "size_bytes": os.path.getsize(backup_path),
        "mode": oct(os.stat(backup_path).st_mode & 0o777),
        "integrity_check": integrity,
        "foreign_key_violations": fk,
        "tables": rows,
    }


def rehearse(
    backup_path: str | os.PathLike[str],
    backup_dir: str | os.PathLike[str],
    *,
    environment: db.WriteEnvironment | None = None,
) -> dict[str, Any]:
    env = db.refresh_write_environment(environment, backup_path, backup_dir)
    _validate_paths(backup_path, backup_dir, environment=env)
    directory = Path(backup_dir)
    created_dir = db.ensure_private_directory(directory, environment=env)
    tmp_dir: Path | None = None
    rehearsal_path: Path | None = None
    rehearsal_created: db.CreatedDatabase | None = None
    try:
        tmp_dir = db.create_private_tempdir(directory, "rehearsal-", environment=env)
        rehearsal_path = tmp_dir / "rehearsal-v2.db"
        ownership = db.assert_target_sidecars_clean(rehearsal_path, environment=env)
        rehearsal_created = db.CreatedDatabase(str(rehearsal_path), True, ownership.names)
        source = db.open_readonly(backup_path, environment=env)
        try:
            destination = db.open_new_file(rehearsal_path, environment=env)
            try:
                source.backup(destination)
            finally:
                destination.close()
        finally:
            source.close()
        started = time.monotonic()
        facts, _ = _run_migration_owned(
            rehearsal_path,
            dry_run=False,
            fault_hook=None,
            environment=env,
            before_commit=None,
            phase=None,
            ownership=ownership,
        )
        duration = round((time.monotonic() - started) * 1000, 1)
        result = {
            "status": "ok",
            "duration_ms": duration,
            "tables": [
                {"name": name, "rows": item.rows, "digest": item.digest}
                for name, item in sorted(facts.tables_after.items())
            ],
            "conservation_digest": facts.conservation_after["digest"],
            "integrity_check": facts.integrity_check,
            "foreign_key_violations": facts.foreign_key_violations,
        }
    except MigrationError as exc:
        cleanup = _cleanup_created_artifacts(
            databases=(rehearsal_created,),
            directories=(tmp_dir, directory if created_dir else None),
        )
        if cleanup is not None:
            raise cleanup from exc
        raise MigrationError(
            ERROR_REHEARSAL_FAILED,
            f"rehearsal on a copy of the backup failed: {exc}",
            step="rehearsal",
        ) from exc
    except BaseException as exc:
        cleanup = _cleanup_created_artifacts(
            databases=(rehearsal_created,),
            directories=(tmp_dir, directory if created_dir else None),
        )
        if cleanup is not None:
            raise cleanup from exc
        raise
    # Success: remove the rehearsal copy (never recursively) before returning.
    # A failed removal is reported with the leftovers instead of being dropped:
    # the rehearsal itself succeeded, so this is a visible warning, not a lie.
    cleanup = _cleanup_created_artifacts(
        databases=(rehearsal_created,),
        directories=(tmp_dir,),
    )
    leftovers = sorted(
        str(path)
        for path in (
            rehearsal_path,
            *(Path(str(rehearsal_path) + suffix) for suffix in ("-journal", "-wal", "-shm")),
            tmp_dir,
        )
        if path is not None and os.path.lexists(path)
    )
    if cleanup is not None:
        result["cleanup_error"] = str(cleanup)
    if leftovers:
        result["leftovers"] = leftovers
    return result


# ---------------------------------------------------------------------------
# Prechecks
# ---------------------------------------------------------------------------


def precheck(
    db_path: str | os.PathLike[str],
    *,
    environment: db.WriteEnvironment | None = None,
) -> dict[str, Any]:
    """Read-only precheck; the read-only open applies its own sidecar rule."""
    env = db.refresh_write_environment(environment, db_path, allow_uri=True)
    path = db.canonical_path(db_path)
    if path is None or not os.path.isfile(path):
        raise MigrationError(ERROR_DB_NOT_FOUND, f"database not found: {db_path}", step="precheck")
    connection = db.open_readonly(db_path, environment=env)
    try:
        version = read_schema_version(connection)
        integrity = integrity_check(connection)
        fk = foreign_key_violations(connection)
        tables = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        connection.close()
    if integrity != "ok":
        raise MigrationError(
            ERROR_PRECHECK_FAILED, f"integrity_check: {integrity}", step="precheck"
        )
    if fk:
        raise MigrationError(
            ERROR_PRECHECK_FAILED, f"foreign_key_check returned {fk} rows", step="precheck"
        )
    missing = [table for table in schema_v1.V1_CREATE_ORDER if table not in tables]
    if missing:
        raise MigrationError(
            ERROR_PRECHECK_FAILED,
            f"v1 tables missing: {', '.join(missing)}",
            step="precheck",
        )
    if version not in ("1", "2"):
        raise MigrationError(
            ERROR_SCHEMA_VERSION_UNSUPPORTED,
            f"schema_version={version}, expected 1 (or 2 for a no-op)",
            step="precheck",
        )
    return {
        "schema_version": version,
        "integrity_check": integrity,
        "foreign_key_violations": fk,
        "file_sha256": sha256_file(db_path),
    }


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _table_report(before: dict[str, TableDigest], after: dict[str, TableDigest]) -> list[dict[str, Any]]:
    rows = []
    for name in sorted(before):
        rows.append(
            {
                "name": name,
                "rows_before": before[name].rows,
                "rows_after": after[name].rows,
                "digest_before": before[name].digest,
                "digest_after": after[name].digest,
                "digest_equal": before[name].digest == after[name].digest,
            }
        )
    return rows


def build_report(
    *,
    status: str,
    db_path: str | os.PathLike[str],
    dry_run: bool,
    precheck_info: dict[str, Any],
    backup_info: dict[str, Any] | None,
    rehearsal_info: dict[str, Any] | None,
    facts: MigrationFacts | None,
    extra: dict[str, Any],
    durations: dict[str, float],
    notes: list[str],
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "tool": "finance_core.migrate",
        "spec": "TECH-SPEC §3/§4/§14.3",
        "generated_at": now_taipei(),
        "status": status,
        "dry_run": dry_run,
        "rehearsal_only": dry_run,
        "target_db": str(Path(db_path).resolve()),
        "schema_version_before": precheck_info["schema_version"],
        # R4 §2A: a dry run never changes the schema, so the rehearsal's 2 is
        # not reported as the actual result (it is rehearsal_schema_version_after).
        "schema_version_after": precheck_info["schema_version"] if dry_run else "2",
        "production_updated": False,
        "backup": backup_info,
        "rehearsal": rehearsal_info,
        "durations_ms": durations,
        "notes": notes,
    }
    if dry_run:
        report["rehearsal_schema_version_after"] = "2"
        report["target_unchanged"] = True
    if facts is not None:
        report["schema"] = {
            "new_tables": facts.new_tables,
            "new_views": facts.new_views,
            "new_indexes": facts.new_indexes,
            "new_columns": facts.new_columns,
        }
        report["tables"] = _table_report(facts.tables_before, facts.tables_after)
        report["meta"] = {
            "schema_version_before": facts.meta_before.get("schema_version", ("", ""))[0],
            "schema_version_after": facts.meta_schema_version_after,
            "other_rows_digest_equal": facts.meta_other_rows_equal,
            "note": "meta.schema_version is the only intentionally changed row",
        }
        report["checks"] = {
            "integrity_check": facts.integrity_check,
            "foreign_key_violations": facts.foreign_key_violations,
            "amount_minor": {
                "rows": facts.amount_rows,
                "backfilled": facts.amount_backfilled,
                "null": facts.amount_null,
                "exceptions": facts.amount_exceptions,
            },
            "account_group": {
                "assigned": sum(facts.account_group_by_group.values()),
                "by_group": dict(sorted(facts.account_group_by_group.items())),
                "fallback": facts.account_group_fallback,
                "null": facts.account_group_null,
            },
            "category_kind": {
                "assigned": sum(facts.category_kind_by_kind.values()),
                "by_kind": dict(sorted(facts.category_kind_by_kind.items())),
                "null": facts.category_kind_by_kind.get("null", 0),
            },
            "conservation": {
                "periods": facts.conservation_before["periods"],
                "digest_before": facts.conservation_before["digest"],
                "digest_after": facts.conservation_after["digest"],
                "all_match": facts.conservation_before["digest"]
                == facts.conservation_after["digest"],
            },
            "all_original_columns_identical": all(
                item["digest_equal"] for item in report["tables"]
            ),
        }
    report["file_sha256_before"] = extra.get("file_sha256_before")
    report["file_sha256_after"] = extra.get("file_sha256_after")
    before_sha = extra.get("file_sha256_before")
    after_sha = extra.get("file_sha256_after")
    report["file_sha256_unchanged"] = (
        None if before_sha is None or after_sha is None else before_sha == after_sha
    )
    return report


def _report_bytes(report: dict[str, Any]) -> bytes:
    return (
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=False).encode("utf-8") + b"\n"
    )


def write_report(
    report_path: str | os.PathLike[str],
    report: dict[str, Any],
    *,
    environment: db.WriteEnvironment | None = None,
) -> Path:
    env = db.refresh_write_environment(environment, report_path)
    return db.write_private_bytes(report_path, _report_bytes(report), environment=env)


@dataclass(frozen=True)
class _PreparedReport:
    """A fully written, fsynced report staging file awaiting ``os.replace``."""

    staging: Path
    target: Path
    sha_offset: int | None = None


def _prepare_report(
    report_path: str | os.PathLike[str],
    report: dict[str, Any],
    *,
    environment: db.WriteEnvironment | None = None,
    sha_placeholder: bool = False,
) -> _PreparedReport:
    """Create, write and fsync the report staging file as one owned action.

    R4 §2B: the ownership record (:class:`_PreparedReport`) exists as soon as
    the ``O_EXCL`` create returns, before any write/fsync/offset step can fail;
    every failure removes exactly that staging file, and a failed removal is
    raised as ``CLEANUP_FAILED``.  When ``sha_placeholder`` is true the payload
    carries 64 zeroes for ``file_sha256_after`` (unknowable before ``COMMIT``)
    and :func:`_finalize_report_digest` overwrites exactly that fixed-width
    field after the commit; nothing else is written post-commit.
    """
    env = db.refresh_write_environment(environment, report_path)
    db.assert_writable_target(report_path, environment=env)
    target = db._filesystem_path(report_path)
    if target is None:
        raise db.DatabaseOpenError('DB_OPEN_ERROR: filesystem path required')
    staging = Path(db._report_staging_path(target))
    payload = _report_bytes(report)
    offset = None
    if sha_placeholder:
        token = b'"file_sha256_after": "' + b"0" * 64 + b'"'
        offset = payload.index(token) + len(b'"file_sha256_after": "')
    prepared = _PreparedReport(staging, Path(target), offset)
    fd = db.create_private_file(staging, environment=env)
    try:
        db._write_all(fd, payload)
        os.close(fd)
        fd = None
        db._fsync_file(staging)
    except BaseException as exc:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            db._remove_created_file(staging)
        except db.CleanupFailed as cleanup:
            raise cleanup from exc
        raise
    return prepared



def _finalize_report_digest(prepared: _PreparedReport, digest: str) -> None:
    if prepared.sha_offset is None:
        return
    db._pwrite_file(prepared.staging, prepared.sha_offset, digest.encode("ascii"))


def _commit_report(
    prepared: _PreparedReport,
    *,
    environment: db.WriteEnvironment | None = None,
) -> None:
    """Atomically move the prepared report into place (the only post-commit step)."""
    db._atomic_replace_verified(prepared.staging, prepared.target, environment=environment)


def _errno_chain(exc: BaseException) -> int | None:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        value = getattr(current, "errno", None)
        if isinstance(value, int):
            return value
        current = current.__cause__ or current.__context__
    return None


def _mark_report_failed(
    report: dict[str, Any],
    status: str,
    exc: BaseException,
    prepared: _PreparedReport | None,
) -> dict[str, Any]:
    """R3 §2 / R4 §2A: the data changed, the report did not; say so, never the reverse."""
    report["status"] = status
    report["report_written"] = False
    report["report_error"] = {"errno": _errno_chain(exc), "message": str(exc)}
    if prepared is None:
        report["report_staging_removed"] = None
        return report
    try:
        db._remove_created_file(prepared.staging)
    except db.CleanupFailed as cleanup:
        report["report_staging_removed"] = False
        report["report_staging"] = str(prepared.staging)
        report["report_error"]["cleanup"] = str(cleanup)
    else:
        report["report_staging_removed"] = True
    return report


def _finish_report_failure(
    registry: _SidecarRegistry, report: dict[str, Any]
) -> dict[str, Any]:
    report["sidecar_cleanup"] = registry.cleanup()
    return report



def _validate_paths(
    *paths: str | os.PathLike[str] | None,
    report_path=None,
    environment: db.WriteEnvironment | None = None,
    sidecar_databases: tuple[str | os.PathLike[str], ...] = (),
) -> None:
    """Reject all path/inode collisions and unsafe outputs before side effects."""
    entries = [p for p in paths if p is not None]
    if report_path is not None:
        entries.append(report_path)
    env = db.refresh_write_environment(environment, *entries)
    identities = []
    for path in entries:
        db.assert_writable_target(path, environment=env)
        canonical = db.canonical_path(path)
        if canonical is None:
            raise db.DatabaseOpenError('DB_OPEN_ERROR: invalid path')
        info = db._stat_optional(canonical)
        identity = None if info is None else (info.st_dev, info.st_ino)
        for other_path, other_identity in identities:
            if canonical.casefold() == other_path.casefold() or (identity is not None and identity == other_identity):
                raise MigrationError('PATH_COLLISION', 'input and output paths collide', step='precheck')
        identities.append((canonical, identity))
        parent_fd = db.trusted_parent(path)
        os.close(parent_fd)
    # R4 §2D: no output may be a participating database's sidecar name
    # (resolved symlinks and hardlinks included), before any side effect.
    if sidecar_databases:
        _assert_output_sidecar_names(tuple(sidecar_databases), tuple(entries))
    if report_path is not None and os.path.lexists(report_path):
        raise MigrationError('REPORT_EXISTS', 'report already exists', step='precheck')


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def _committed_failure_report(
    exc: BaseException,
    *,
    tracker: _PhaseTracker,
    precheck_info: dict[str, Any] | None,
    backup_info: dict[str, Any] | None,
    rehearsal_info: dict[str, Any] | None,
    durations: dict[str, float],
    notes: list[str],
    db_path: str | os.PathLike[str],
    prepared: _PreparedReport | None,
) -> dict[str, Any]:
    """R4 §2A: after a successful COMMIT every failure is a report failure.

    Fields that are genuinely unknown (``file_sha256_after`` when hashing the
    committed file itself failed) stay ``None``; nothing is fabricated.
    """
    extra = dict(tracker.extra or {})
    extra.setdefault("file_sha256_before", (precheck_info or {}).get("file_sha256"))
    extra.setdefault("file_sha256_after", None)
    report = build_report(
        status=REPORT_STATUS_COMMITTED_FAILED,
        db_path=db_path,
        dry_run=False,
        precheck_info=precheck_info or {"schema_version": None},
        backup_info=backup_info,
        rehearsal_info=rehearsal_info,
        facts=tracker.facts,
        extra=extra,
        durations=durations,
        notes=notes,
    )
    return _mark_report_failed(
        report, REPORT_STATUS_COMMITTED_FAILED, exc, prepared
    )


def _dry_run_failure_report(
    exc: BaseException,
    *,
    precheck_info: dict[str, Any] | None,
    backup_info: dict[str, Any] | None,
    rehearsal_info: dict[str, Any] | None,
    facts: MigrationFacts | None,
    durations: dict[str, float],
    notes: list[str],
    db_path: str | os.PathLike[str],
    prepared: _PreparedReport | None,
) -> dict[str, Any]:
    """R4 §2A: a dry-run report failure is exit 3 and the target is unchanged."""
    sha = (precheck_info or {}).get("file_sha256")
    report = build_report(
        status=REPORT_STATUS_DRY_RUN_FAILED,
        db_path=db_path,
        dry_run=True,
        precheck_info=precheck_info or {"schema_version": None},
        backup_info=backup_info,
        rehearsal_info=rehearsal_info,
        facts=facts,
        extra={"file_sha256_before": sha, "file_sha256_after": sha},
        durations=durations,
        notes=notes,
    )
    report["target_unchanged"] = True
    return _mark_report_failed(report, REPORT_STATUS_DRY_RUN_FAILED, exc, prepared)


def migrate_database(
    db_path: str | os.PathLike[str],
    *,
    to: int = 2,
    dry_run: bool = False,
    report_path: str | os.PathLike[str] | None = None,
    backup_dir: str | os.PathLike[str] | None = None,
    fault_hook: FaultHook | None = None,
    environment: db.WriteEnvironment | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    durations: dict[str, float] = {}
    notes: list[str] = []
    if int(to) != 2:
        raise MigrationError(ERROR_UNSUPPORTED_TARGET, f"only --to 2 is supported, got {to}")
    # R5 §2.1: refuse a symlinked target before the preflight can touch
    # anything (the shared entry check below repeats it for every path).
    db._refuse_symlinked_database(db_path)

    # One preflight for the whole operation, before any side effect.
    canonical_db = db.canonical_path(db_path)
    if backup_dir is not None:
        resolved_backup_dir: Path | None = Path(backup_dir)
    elif canonical_db is not None:
        resolved_backup_dir = Path(canonical_db).parent / 'backups'
    else:
        resolved_backup_dir = None
    env = db.refresh_write_environment(
        environment, db_path, resolved_backup_dir, report_path
    )
    if canonical_db is None or not os.path.isfile(canonical_db):
        db.assert_writable_target(db_path, environment=env)
        raise MigrationError(ERROR_DB_NOT_FOUND, f"database not found: {db_path}", step="precheck")
    if resolved_backup_dir is None:
        raise MigrationError(ERROR_DB_NOT_FOUND, f"database not found: {db_path}", step="precheck")
    planned_backup = _backup_target(resolved_backup_dir)
    _validate_paths(
        db_path,
        resolved_backup_dir,
        report_path=report_path,
        environment=env,
        sidecar_databases=(db_path, planned_backup),
    )
    if report_path is not None:
        report_canonical = db.canonical_path(report_path)
        backup_canonical = db.canonical_path(planned_backup)
        if report_canonical is None or backup_canonical is None:
            raise db.DatabaseOpenError('DB_OPEN_ERROR: invalid planned path')
        if report_canonical.casefold() == backup_canonical.casefold():
            raise MigrationError('PATH_COLLISION', 'report collides with planned backup', step='precheck')

    # R4 §2C: exactly one sidecar precondition for the user-provided target.
    # It runs before the read-only precheck, and the names proven absent here
    # are this call's own artefacts when they appear later.
    target_owned = db.assert_target_sidecars_clean(db_path, environment=env)
    registry = _SidecarRegistry()
    registry.add(target_owned.names)
    # R4 §2A: one explicit phase per command; a dry run starts in DRY_RUN and
    # can never enter COMMITTED.
    tracker = _PhaseTracker(PHASE_DRY_RUN if dry_run else PHASE_PRE_COMMIT)
    prepared_holder: dict[str, Any] = {}
    context: dict[str, Any] = {"precheck": None, "backup": None, "rehearsal": None}
    try:
        step_started = time.monotonic()
        precheck_info = precheck(db_path, environment=env)
        context["precheck"] = precheck_info
        durations["precheck"] = round((time.monotonic() - step_started) * 1000, 1)

        if precheck_info["schema_version"] == "2":
            durations["total"] = round((time.monotonic() - started) * 1000, 1)
            report = build_report(
                status="already_v2",
                db_path=db_path,
                dry_run=dry_run,
                precheck_info=precheck_info,
                backup_info=None,
                rehearsal_info=None,
                facts=None,
                extra={"file_sha256_before": precheck_info["file_sha256"],
                       "file_sha256_after": precheck_info["file_sha256"]},
                durations=durations,
                notes=["already_v2: no-op, database untouched"],
            )
            if report_path is not None:
                try:
                    write_report(report_path, report, environment=env)
                except BaseException:
                    if dry_run:
                        prepared_holder["report_failed"] = True
                    raise
            report["sidecar_cleanup"] = registry.cleanup()
            return report

        if precheck_info["schema_version"] != "1":
            raise MigrationError(
                ERROR_SCHEMA_VERSION_UNSUPPORTED,
                f"schema_version={precheck_info['schema_version']}",
                step="precheck",
            )

        step_started = time.monotonic()
        backup_path = create_backup(
            db_path, resolved_backup_dir, target=planned_backup, environment=env
        )
        backup_owned = db._sidecar_candidates(backup_path)
        registry.add(backup_owned)
        backup_info = verify_backup(
            db_path,
            backup_path,
            environment=env,
        )
        context["backup"] = backup_info
        durations["backup"] = round((time.monotonic() - step_started) * 1000, 1)

        step_started = time.monotonic()
        rehearsal_info = rehearse(
            backup_path,
            resolved_backup_dir,
            environment=env,
        )
        context["rehearsal"] = rehearsal_info
        durations["rehearsal"] = round((time.monotonic() - step_started) * 1000, 1)

        rehearsal_digests = {item["name"]: item["digest"] for item in rehearsal_info["tables"]}
        notes.append("structural migration only: no category backfill, no opening balances, no MOZE import")
        notes.append(
            "category_aliases table is created empty; merging the three alias sources"
            " (§4 step 5) needs human conflict resolution and is out of scope"
        )
        notes.append("schema_version flip happens inside the same transaction as the DDL")
        if dry_run:
            status = "dry_run_ok"
            notes.append("dry-run rolled back; database file sha256 unchanged")
        else:
            status = "migrated"

        def prepare_before_commit(facts: MigrationFacts) -> None:
            """R3 §2: every check and the report happen before COMMIT can change data."""
            if rehearsal_digests != facts.digest_map():
                raise MigrationError(
                    ERROR_VERIFICATION_FAILED,
                    "rehearsal and real migration produced different table digests",
                    step="rehearsal_compare",
                )
            prepared_holder["facts"] = facts
            if report_path is None:
                return
            durations_now = dict(durations)
            durations_now["migration"] = round((time.monotonic() - step_started) * 1000, 1)
            durations_now["total"] = round((time.monotonic() - started) * 1000, 1)
            sha_after = precheck_info["file_sha256"] if dry_run else "0" * 64
            report = build_report(
                status=status,
                db_path=db_path,
                dry_run=dry_run,
                precheck_info=precheck_info,
                backup_info=backup_info,
                rehearsal_info=rehearsal_info,
                facts=facts,
                extra={
                    "file_sha256_before": precheck_info["file_sha256"],
                    "file_sha256_after": sha_after,
                },
                durations=durations_now,
                notes=notes,
            )
            prepared_holder["report"] = report
            try:
                prepared_holder["prepared"] = _prepare_report(
                    report_path, report, environment=env, sha_placeholder=not dry_run
                )
            except BaseException:
                if dry_run:
                    # R4 §2A: a dry-run report failure keeps its own status.
                    prepared_holder["report_failed"] = True
                raise

        step_started = time.monotonic()
        facts, extra = _run_migration_owned(
            db_path,
            dry_run=dry_run,
            fault_hook=fault_hook,
            environment=env,
            before_commit=prepare_before_commit,
            phase=tracker,
            ownership=target_owned,
        )
        durations["migration"] = round((time.monotonic() - step_started) * 1000, 1)
        durations["total"] = round((time.monotonic() - started) * 1000, 1)

        if report_path is None:
            report = build_report(
                status=status,
                db_path=db_path,
                dry_run=dry_run,
                precheck_info=precheck_info,
                backup_info=backup_info,
                rehearsal_info=rehearsal_info,
                facts=facts,
                extra=extra,
                durations=durations,
                notes=notes,
            )
        else:
            report = prepared_holder["report"]
            prepared = prepared_holder["prepared"]
            if not dry_run:
                digest = extra["file_sha256_after"]
                report["file_sha256_after"] = digest
                report["file_sha256_unchanged"] = extra["file_sha256_before"] == digest
                try:
                    _finalize_report_digest(prepared, digest)
                except BaseException as exc:
                    return _finish_report_failure(
                        registry,
                        _mark_report_failed(
                            report, REPORT_STATUS_COMMITTED_FAILED, exc, prepared
                        ),
                    )
        # R5 §2.3: the cleanup result decides the status.  Cleanup runs before
        # the report is published, so a published report never claims success
        # for a run that left its own artefacts behind; the underlying
        # exception (with its errno chain) is preserved instead of a flat
        # string, and a second cleanup failure cannot mask the first.
        prepared = prepared_holder.get("prepared")
        cleanup = registry.cleanup()
        report["sidecar_cleanup"] = cleanup
        if cleanup["failures"]:
            failure_exc = registry.failure or db.CleanupFailed(
                f"{db.ERROR_CLEANUP_FAILED}: could not clean up this call's"
                " sidecars: " + "; ".join(cleanup["failures"])
            )
            if tracker.phase == PHASE_COMMITTED:
                failure = _committed_failure_report(
                    failure_exc,
                    tracker=tracker,
                    precheck_info=context["precheck"],
                    backup_info=context["backup"],
                    rehearsal_info=context["rehearsal"],
                    durations=durations,
                    notes=notes,
                    db_path=db_path,
                    prepared=prepared,
                )
            else:
                # DRY_RUN never commits, so the target is unchanged; the status
                # stays the dry-run one and the CLI exits 3, never 4.
                failure = _dry_run_failure_report(
                    failure_exc,
                    precheck_info=context["precheck"],
                    backup_info=context["backup"],
                    rehearsal_info=context["rehearsal"],
                    facts=prepared_holder.get("facts"),
                    durations=durations,
                    notes=notes,
                    db_path=db_path,
                    prepared=prepared,
                )
            failure["sidecar_cleanup"] = cleanup
            return failure
        if report_path is not None:
            try:
                _commit_report(prepared, environment=env)
            except BaseException as exc:
                failure_status = (
                    REPORT_STATUS_DRY_RUN_FAILED if dry_run else REPORT_STATUS_COMMITTED_FAILED
                )
                return _mark_report_failed(report, failure_status, exc, prepared)
        return report
    except BaseException as exc:
        prepared = prepared_holder.get("prepared")
        cleanup = registry.cleanup()
        if tracker.phase == PHASE_COMMITTED:
            # R4 §2A: the COMMIT line was crossed, so nothing here may be
            # reported as ``failed`` (which would imply the target is unchanged).
            report = _committed_failure_report(
                exc,
                tracker=tracker,
                precheck_info=context["precheck"],
                backup_info=context["backup"],
                rehearsal_info=context["rehearsal"],
                durations=durations,
                notes=notes,
                db_path=db_path,
                prepared=prepared,
            )
            report["sidecar_cleanup"] = cleanup
            return report
        if dry_run and prepared_holder.get("report_failed"):
            report = _dry_run_failure_report(
                exc,
                precheck_info=context["precheck"],
                backup_info=context["backup"],
                rehearsal_info=context["rehearsal"],
                facts=prepared_holder.get("facts"),
                durations=durations,
                notes=notes,
                db_path=db_path,
                prepared=prepared,
            )
            report["sidecar_cleanup"] = cleanup
            return report
        _raise_cleanup_failure(cleanup, exc)
        if prepared is not None:
            try:
                db._remove_created_file(prepared.staging)
            except db.CleanupFailed as cleanup_error:
                raise cleanup_error from exc
        if isinstance(exc, MigrationError):
            raise
        if isinstance(exc, sqlite3.Error):
            raise MigrationError(
                ERROR_MIGRATION_FAILED, f"SQLite error during migration: {exc}", step="migrate"
            ) from exc
        raise


def _restore_tables(connection: sqlite3.Connection) -> tuple[str, ...]:
    return tuple(
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    )


def _validate_restore_backup(
    connection: sqlite3.Connection,
) -> tuple[str, tuple[str, ...], dict[str, TableDigest]]:
    """Validate a backup *before* the target is touched.

    Any integrity/FK/version/read failure is a refusal
    (``RESTORE_REFUSED_INVALID_BACKUP``), not a restore attempt.
    """
    try:
        integrity = integrity_check(connection)
        fk = foreign_key_violations(connection)
        version = read_schema_version(connection)
        tables = _restore_tables(connection)
        expected = snapshot_tables(connection, tables)
    except (sqlite3.Error, MigrationError) as exc:
        raise MigrationError(
            ERROR_RESTORE_REFUSED_INVALID_BACKUP,
            f"backup is not restorable: {exc}",
            step="restore_validate",
        ) from exc
    problems: list[str] = []
    if integrity != "ok":
        problems.append(f"integrity_check={integrity}")
    if fk:
        problems.append(f"foreign_key_violations={fk}")
    if version not in ("1", "2"):
        problems.append(f"schema_version={version}")
    if problems:
        raise MigrationError(
            ERROR_RESTORE_REFUSED_INVALID_BACKUP,
            "backup is not restorable: " + ", ".join(problems),
            step="restore_validate",
        )
    return version, tables, expected


def _verify_restored_database(
    connection: sqlite3.Connection,
    version: str,
    tables: tuple[str, ...],
    expected: dict[str, TableDigest],
) -> tuple[str, int, str, dict[str, TableDigest], tuple[str, ...]]:
    integrity = integrity_check(connection)
    fk = foreign_key_violations(connection)
    restored_version = read_schema_version(connection)
    actual = snapshot_tables(connection, tables)
    restored_tables = _restore_tables(connection)
    mismatches = [name for name in tables if actual[name].digest != expected[name].digest]
    if (
        integrity != "ok"
        or fk
        or restored_version != version
        or mismatches
        or restored_tables != tables
    ):
        raise MigrationError(
            ERROR_RESTORE_FAILED,
            f"restore verification failed: integrity={integrity} fk={fk}"
            f" version={restored_version} mismatches={mismatches}",
            step="restore_verify",
        )
    return integrity, fk, restored_version, actual, restored_tables


def _restore_staging_path(target: str) -> Path:
    parent = Path(target).parent
    for _ in range(16):
        candidate = parent / (
            f".{Path(target).name}.restore-{os.getpid()}-{secrets.token_hex(8)}.tmp"
        )
        if not os.path.lexists(candidate):
            return candidate
    raise MigrationError(
        ERROR_RESTORE_FAILED, "cannot allocate a staging file name", step="restore"
    )


def _assert_restore_target_clean(target: str, environment: db.WriteEnvironment) -> None:
    """R3 §1: any sidecar next to the restore target means the old DB is busy.

    A hot rollback journal or an uncheckpointed WAL belongs to the database
    being replaced; replacing under it would apply the old journal to the new
    bytes.  The caller must close the database cleanly (or recover it) first.
    """
    try:
        db.assert_target_sidecars_clean(
            target, environment=environment, code=ERROR_RESTORE_TARGET_BUSY
        )
    except db.TargetSidecarPresent as exc:
        raise MigrationError(
            ERROR_RESTORE_TARGET_BUSY,
            f"target is busy: {exc.sidecar} exists;"
            " close the database cleanly or recover it before restoring",
            step="restore",
        ) from exc


def _remove_staging_sidecars(created: db.CreatedDatabase | None) -> dict[str, Any]:
    """P2 (R3 §3): remove only the staging sidecars this restore created.

    A ``-wal`` that is still non-empty means the staging database was not fully
    checkpointed; deleting it would drop data, so it is reported as a leftover
    and the caller aborts before the swap.
    """
    if created is None:
        return {"removed": [], "leftovers": [], "failures": []}
    removed: list[str] = []
    leftovers: list[str] = []
    failures: list[str] = []
    for candidate in created.owned:
        try:
            info = os.lstat(candidate)
        except FileNotFoundError:
            removed.append(candidate)
            continue
        except OSError as exc:
            failures.append(f"cannot inspect {candidate}: {exc}")
            continue
        if candidate.endswith("-wal") and info.st_size > 0:
            leftovers.append(candidate)
            continue
        try:
            db._remove_created_sidecar(candidate)
        except db.CleanupFailed as exc:
            failures.append(str(exc))
        if not os.path.lexists(candidate):
            removed.append(candidate)
        else:
            leftovers.append(candidate)
    return {"removed": removed, "leftovers": leftovers, "failures": failures}


def _restored_failure_report(
    report: dict[str, Any],
    exc: BaseException,
    prepared: _PreparedReport | None,
) -> dict[str, Any]:
    """R4 §2A: after the target was replaced every failure is a report failure."""
    if not report:
        report = {
            "tool": "finance_core.restore",
            "generated_at": now_taipei(),
            "status": REPORT_STATUS_RESTORED_FAILED,
            "backup": None,
            "backup_sha256": None,
            "target_db": None,
            "schema_version": None,
            "integrity_check": None,
            "foreign_key_violations": None,
            "tables": [],
            "all_digests_equal": None,
            "production_updated": False,
        }
    return _mark_report_failed(report, REPORT_STATUS_RESTORED_FAILED, exc, prepared)


def restore_database(
    backup_path: str | os.PathLike[str],
    db_path: str | os.PathLike[str],
    *,
    report_path: str | os.PathLike[str] | None = None,
    environment: db.WriteEnvironment | None = None,
) -> dict[str, Any]:
    """Restore a copy from a backup (§4 step 8).  Production paths are refused.

    Order matters: the backup is validated first, the restored bytes are built
    in a same-directory staging file (``O_EXCL|O_NOFOLLOW|dir_fd``, ``0600``),
    that staging file is verified against the backup digests, the report is
    written to a same-directory staging file, and only then is the database
    committed with an atomic ``os.replace`` followed by the report's
    ``os.replace``.  Any failure before the replace leaves the target and the
    backup byte-identical and removes what this call created; any failure after
    the replace is reported as ``restored_report_failed`` (R4 §2A), never as a
    plain failure that would imply an unchanged target.
    """

    env = db.refresh_write_environment(environment, backup_path, db_path, report_path)
    _validate_paths(
        backup_path,
        db_path,
        report_path=report_path,
        environment=env,
        sidecar_databases=(backup_path, db_path),
    )
    # R5 §2.1: ``os.replace`` onto a symlink would replace the link, not the
    # database it points at; refuse before any side effect.
    db._refuse_symlinked_database(db_path)
    backup_canonical = db.canonical_path(backup_path)
    if backup_canonical is None or not os.path.isfile(backup_canonical):
        raise MigrationError(ERROR_DB_NOT_FOUND, f"backup not found: {backup_path}", step="restore")
    target_canonical = db.canonical_path(db_path)
    if target_canonical is None:
        raise MigrationError(ERROR_DB_NOT_FOUND, f"invalid target: {db_path}", step="restore")
    _assert_restore_target_clean(target_canonical, env)
    # R4 §2C: the backup is read-only here, so its absent sidecars become this
    # call's own artefacts and are removed at the end.
    registry = _SidecarRegistry()
    registry.claim_if_absent(backup_path)
    tracker = _PhaseTracker(PHASE_PRE_COMMIT)
    backup_sha256 = sha256_file(backup_path)
    staging: Path | None = None
    staging_created: db.CreatedDatabase | None = None
    staging_ownership: db._SidecarOwnership | None = None
    prepared: _PreparedReport | None = None
    report: dict[str, Any] = {}
    source = None
    try:
        source = db.open_readonly(backup_path, environment=env)
        version, tables, expected = _validate_restore_backup(source)
        staging_path = _restore_staging_path(target_canonical)
        staging_ownership = db.assert_target_sidecars_clean(
            staging_path, environment=env, code=ERROR_RESTORE_TARGET_BUSY
        )
        # R4 §2B: register ownership immediately after the O_EXCL create; the
        # close is already inside the owned region.
        fd = db.create_private_file(staging_path, environment=env)
        staging = staging_path
        staging_created = db.CreatedDatabase(
            str(staging_path), True, staging_ownership.names
        )
        try:
            os.close(fd)
        except BaseException:
            db._remove_created_database(staging_created)
            raise
        destination = db._open_rw_owned(
            staging, environment=env, ownership=staging_ownership
        )
        try:
            source.backup(destination)
            # A WAL-mode backup leaves the copied pages in the staging WAL;
            # checkpoint them into the main file before anything is swapped.
            destination.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            destination.close()
        if sha256_file(backup_path) != backup_sha256:
            raise MigrationError(
                ERROR_RESTORE_REFUSED_INVALID_BACKUP,
                "backup changed while it was being copied",
                step="restore_validate",
            )
        check = db.open_readonly(staging, environment=env)
        try:
            integrity, fk, restored_version, actual, restored_tables = _verify_restored_database(
                check, version, tables, expected
            )
        finally:
            check.close()
        # P2 (R3 §3): the staging database is complete and checkpointed, so the
        # sidecars this restore created can be removed before the swap; the
        # result is part of the report prepared below.
        sidecar_cleanup = _remove_staging_sidecars(staging_created)
        if sidecar_cleanup["leftovers"]:
            raise MigrationError(
                ERROR_RESTORE_FAILED,
                "staging sidecars still hold data: " + ", ".join(sidecar_cleanup["leftovers"]),
                step="restore",
            )
        # The backup is no longer needed: close it before the commit boundary,
        # so a close failure is still a pre-commit failure (target untouched).
        source.close()
        source = None
        # R4 §2C: the tool-created sidecars next to the backup are cleaned
        # before the report is prepared, so the report tells the truth about
        # the final directory state.
        backup_sidecars = registry.cleanup()
        _raise_cleanup_failure(backup_sidecars, None)
        report = {
            "tool": "finance_core.restore",
            "generated_at": now_taipei(),
            "status": "restored",
            "backup": str(Path(backup_canonical).resolve()),
            "backup_sha256": backup_sha256,
            "target_db": str(Path(target_canonical).resolve()),
            "schema_version": restored_version,
            "integrity_check": integrity,
            "foreign_key_violations": fk,
            "tables": [
                {
                    "name": name,
                    "rows": actual[name].rows,
                    "digest": actual[name].digest,
                    "digest_equal_to_backup": actual[name].digest == expected[name].digest,
                }
                for name in tables
            ],
            "all_digests_equal": tables == restored_tables,
            "staging_sidecars": sidecar_cleanup,
            "sidecar_cleanup": backup_sidecars,
            "production_updated": False,
        }
        if report_path is not None:
            # R3 §2: the report is fully written and fsynced before the swap.
            prepared = _prepare_report(report_path, report, environment=env)
        db._atomic_replace_verified(
            staging,
            target_canonical,
            environment=env,
            # R5 §2.4: the phase advances on the ``os.replace`` line itself,
            # before this helper's fd cleanup can fail.
            on_replaced=lambda: tracker.mark_committed(),
        )
        staging = None
    except BaseException as exc:
        if source is not None:
            try:
                source.close()
            except BaseException:
                pass
            source = None
        sidecars = registry.cleanup()
        if tracker.phase == PHASE_COMMITTED:
            report = _restored_failure_report(report, exc, prepared)
            report["sidecar_cleanup"] = sidecars
            return report
        _raise_cleanup_failure(sidecars, exc)
        cleanup = _cleanup_created_artifacts(
            databases=(staging_created,),
            files=(prepared.staging if prepared is not None else None,),
        )
        if cleanup is not None:
            raise cleanup from exc
        if isinstance(exc, MigrationError):
            raise
        if isinstance(exc, sqlite3.Error):
            raise MigrationError(
                ERROR_RESTORE_FAILED, f"SQLite error during restore: {exc}", step="restore"
            ) from exc
        raise
    # Committed.  Move the prepared report into place (the only post-commit
    # step; the staging sidecars were already cleaned before the swap).
    if prepared is not None:
        try:
            _commit_report(prepared, environment=env)
        except BaseException as exc:
            return _mark_report_failed(
                report, REPORT_STATUS_RESTORED_FAILED, exc, prepared
            )
    return report
