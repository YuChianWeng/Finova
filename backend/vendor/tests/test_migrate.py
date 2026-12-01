from __future__ import annotations

import json
import os
import sqlite3
import stat

import pytest

from finance_core import db, migrate, schema_v1, schema_v2
from finance_core.migrate import (
    MigrationError,
    conservation_snapshot,
    digest_table,
    sha256_file,
    table_spec,
)

TABLES = schema_v1.V1_DATA_TABLES


def _open(path):
    return db.open_readonly(path)


def _schema_version(path) -> str:
    connection = _open(path)
    try:
        return connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    finally:
        connection.close()


def _table_names(path) -> set[str]:
    connection = _open(path)
    try:
        return {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        connection.close()


def _digests(path, specs=None) -> dict[str, str]:
    connection = _open(path)
    try:
        if specs is None:
            specs = {table: table_spec(connection, table) for table in TABLES}
        return {table: digest_table(connection, table, *specs[table]).digest for table in TABLES}
    finally:
        connection.close()


def _specs(path) -> dict[str, tuple[tuple[str, ...], tuple[str, ...]]]:
    connection = _open(path)
    try:
        return {table: table_spec(connection, table) for table in TABLES}
    finally:
        connection.close()


def test_migration_succeeds_and_preserves_existing_rows(fixture_db, tmp_path):
    specs = _specs(fixture_db)
    before = _digests(fixture_db, specs)
    sha_before = sha256_file(fixture_db)
    report = migrate.migrate_database(
        fixture_db,
        report_path=tmp_path / "report.json",
        backup_dir=tmp_path / "backups",
    )

    assert report["status"] == "migrated"
    assert report["dry_run"] is False
    assert report["production_updated"] is False
    assert report["schema_version_before"] == "1"
    assert report["schema_version_after"] == "2"
    assert report["file_sha256_before"] == sha_before
    assert report["file_sha256_after"] != sha_before  # the committed migration changed the file
    assert _schema_version(fixture_db) == "2"
    assert set(report["schema"]["new_tables"]) == set(schema_v2.NEW_TABLES)
    assert set(report["schema"]["new_views"]) == set(schema_v2.NEW_VIEWS)
    assert set(report["schema"]["new_indexes"]) == set(schema_v2.NEW_INDEXES)
    for table, columns in schema_v2.NEW_COLUMNS.items():
        assert set(report["schema"]["new_columns"][table]) == set(columns)

    assert report["checks"]["integrity_check"] == "ok"
    assert report["checks"]["foreign_key_violations"] == 0
    assert report["checks"]["amount_minor"]["null"] == 0
    assert report["checks"]["amount_minor"]["exceptions"] == 0
    assert report["checks"]["amount_minor"]["rows"] == 18
    assert report["checks"]["account_group"]["null"] == 0
    assert report["checks"]["category_kind"]["null"] == 0
    assert report["checks"]["conservation"]["all_match"] is True
    assert report["checks"]["all_original_columns_identical"] is True
    assert all(row["digest_equal"] for row in report["tables"])
    assert {row["name"] for row in report["tables"]} == set(TABLES)

    # Existing tables are byte-identical (original columns) and well formed.
    assert _digests(fixture_db, specs) == before
    connection = _open(fixture_db)
    try:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 18
        assert connection.execute(
            "SELECT COUNT(*) FROM transactions WHERE amount_minor IS NULL"
            " OR signed_amount_minor IS NULL"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM accounts WHERE account_group IS NULL"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM categories WHERE kind IS NULL"
        ).fetchone()[0] == 0
        # appendix-B style mapping wins over the account_type fallback
        assert connection.execute(
            "SELECT account_group FROM accounts WHERE account_key='TestCard'"
        ).fetchone()[0] == "credit_card"
        # accounts outside 附錄 B fall back conservatively and are counted
        assert connection.execute(
            "SELECT account_group FROM accounts WHERE account_key='TestWallet'"
        ).fetchone()[0] == "other"
        assert connection.execute(
            "SELECT account_group FROM accounts WHERE account_key='TestDebtOther'"
        ).fetchone()[0] == "other"
        assert report["checks"]["account_group"]["fallback"] == 9
    finally:
        connection.close()

    # mode 0600 report + backup
    report_path = tmp_path / "report.json"
    assert stat.S_IMODE(os.stat(report_path).st_mode) == 0o600
    backup = report["backup"]
    assert backup["mode"] == "0o600"
    assert backup["integrity_check"] == "ok"
    assert backup["foreign_key_violations"] == 0
    assert all(row["matches_source"] for row in backup["tables"])
    assert os.path.exists(backup["path"])


def test_amount_minor_backfill_uses_currency_precision_and_half_even(fixture_db, tmp_path):
    migrate.migrate_database(fixture_db, backup_dir=tmp_path / "backups")
    connection = _open(fixture_db)
    try:
        rows = {
            key: (minor, signed)
            for key, minor, signed in connection.execute(
                "SELECT idempotency_key, amount_minor, signed_amount_minor FROM transactions"
            )
        }
    finally:
        connection.close()
    assert rows["fixture-exp-1"] == (11111, -11111)
    # 123.455 * 100 = 12345.5 -> half-even -> 12346
    assert rows["fixture-exp-3"] == (12346, -12346)
    assert rows["fixture-usdt-1"] == (12345678, -12345678)
    assert rows["fixture-usdt-2"] == (1, 1)


def test_category_kind_backfill(fixture_db, tmp_path):
    migrate.migrate_database(fixture_db, backup_dir=tmp_path / "backups")
    connection = _open(fixture_db)
    try:
        kinds = dict(connection.execute("SELECT category_key, kind FROM categories"))
    finally:
        connection.close()
    assert kinds["income"] == "income"
    assert kinds["investment"] == "system"
    assert kinds["loan_principal"] == "system"
    assert kinds["food"] == "expense"
    assert kinds["loan_interest"] == "expense"


def test_account_group_map_takes_priority_over_fallback(fixture_db, tmp_path, monkeypatch):
    monkeypatch.setitem(schema_v2.ACCOUNT_GROUP_MAP, "TestWallet", "stored_value")
    migrate.migrate_database(fixture_db, backup_dir=tmp_path / "backups")
    connection = _open(fixture_db)
    try:
        assert connection.execute(
            "SELECT account_group FROM accounts WHERE account_key='TestWallet'"
        ).fetchone()[0] == "stored_value"
    finally:
        connection.close()


def test_migration_is_idempotent(fixture_db, tmp_path):
    migrate.migrate_database(fixture_db, backup_dir=tmp_path / "backups")
    sha_after_first = sha256_file(fixture_db)
    report = migrate.migrate_database(
        fixture_db,
        report_path=tmp_path / "second.json",
        backup_dir=tmp_path / "backups",
    )
    assert report["status"] == "already_v2"
    assert report["backup"] is None
    assert report["production_updated"] is False
    assert sha256_file(fixture_db) == sha_after_first
    assert report["file_sha256_unchanged"] is True


def test_dry_run_rolls_back_and_leaves_file_untouched(fixture_db, tmp_path):
    sha_before = sha256_file(fixture_db)
    report = migrate.migrate_database(
        fixture_db,
        dry_run=True,
        report_path=tmp_path / "dry.json",
        backup_dir=tmp_path / "backups",
    )
    assert report["status"] == "dry_run_ok"
    assert report["dry_run"] is True
    assert report["production_updated"] is False
    assert report["file_sha256_before"] == report["file_sha256_after"] == sha_before
    assert report["file_sha256_unchanged"] is True
    assert _schema_version(fixture_db) == "1"
    assert not set(schema_v2.NEW_TABLES) & _table_names(fixture_db)
    assert sha256_file(fixture_db) == sha_before
    # a dry run still verifies everything
    assert report["checks"]["all_original_columns_identical"] is True
    assert report["checks"]["conservation"]["all_match"] is True


def test_dry_run_on_v2_is_a_noop(fixture_db, tmp_path):
    migrate.migrate_database(fixture_db, backup_dir=tmp_path / "backups")
    sha = sha256_file(fixture_db)
    report = migrate.migrate_database(fixture_db, dry_run=True, backup_dir=tmp_path / "backups")
    assert report["status"] == "already_v2"
    assert sha256_file(fixture_db) == sha


@pytest.mark.parametrize(
    "stage", ["snapshot_done", "ddl_done", "backfill_done", "verify_done", "before_commit"]
)
def test_failure_rolls_back_completely(fixture_db, tmp_path, stage):
    sha_before = sha256_file(fixture_db)
    before = _digests(fixture_db)

    class Boom(RuntimeError):
        pass

    def hook(current: str, _connection) -> None:
        if current == stage:
            raise Boom(f"injected failure at {current}")

    with pytest.raises(Boom):
        migrate.migrate_database(fixture_db, backup_dir=tmp_path / "backups", fault_hook=hook)

    assert sha256_file(fixture_db) == sha_before
    assert _schema_version(fixture_db) == "1"
    assert not set(schema_v2.NEW_TABLES) & _table_names(fixture_db)
    assert _digests(fixture_db) == before
    connection = _open(fixture_db)
    try:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        connection.close()


def test_verification_detects_tampering_and_rolls_back(fixture_db, tmp_path):
    sha_before = sha256_file(fixture_db)

    def hook(stage: str, connection) -> None:
        if stage == "backfill_done":
            # simulate a bug that rewrites an existing column before verification
            connection.execute("UPDATE transactions SET amount = amount + 1 WHERE id = 1")

    with pytest.raises(MigrationError) as excinfo:
        migrate.migrate_database(fixture_db, backup_dir=tmp_path / "backups", fault_hook=hook)
    assert excinfo.value.code == "VERIFICATION_FAILED"
    assert excinfo.value.step == "digest"
    assert sha256_file(fixture_db) == sha_before
    assert _schema_version(fixture_db) == "1"
    assert not set(schema_v2.NEW_TABLES) & _table_names(fixture_db)


def test_conservation_check_is_not_vacuous(fixture_db, tmp_path):
    copy = tmp_path / "tampered.db"
    copy.write_bytes(fixture_db.read_bytes())
    connection = sqlite3.connect(copy, isolation_level=None)
    try:
        connection.execute("UPDATE transactions SET amount = amount + 1 WHERE id = 1")
    finally:
        connection.close()

    connection = _open(fixture_db)
    try:
        original = conservation_snapshot(connection)
    finally:
        connection.close()
    connection = _open(copy)
    try:
        tampered = conservation_snapshot(connection)
    finally:
        connection.close()
    assert original["periods"] == tampered["periods"] > 0
    assert original["digest"] != tampered["digest"]


def test_precheck_rejects_bad_schema_version(fixture_db, tmp_path):
    connection = db.open_rw(fixture_db)
    try:
        connection.execute("UPDATE meta SET value='3' WHERE key='schema_version'")
    finally:
        connection.close()
    with pytest.raises(MigrationError) as excinfo:
        migrate.migrate_database(fixture_db)
    assert excinfo.value.code == "SCHEMA_VERSION_UNSUPPORTED"


def test_precheck_rejects_foreign_key_violations(fixture_db, tmp_path):
    connection = sqlite3.connect(fixture_db, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute(
            "INSERT INTO transactions (idempotency_key, timestamp, date, time, transaction_type,"
            " account_key, amount, signed_amount, currency, source, created_at, updated_at)"
            " VALUES ('broken','t','2023-05-01','00:00:00','expense','missing-account',1,-1,"
            "'TWD','fixture','t','t')"
        )
    finally:
        connection.close()
    with pytest.raises(MigrationError) as excinfo:
        migrate.migrate_database(fixture_db)
    assert excinfo.value.code == "PRECHECK_FAILED"


def test_unsupported_target(fixture_db):
    with pytest.raises(MigrationError) as excinfo:
        migrate.migrate_database(fixture_db, to=1)
    assert excinfo.value.code == "UNSUPPORTED_TARGET"


def test_report_contains_no_transaction_content(fixture_db, tmp_path):
    report_path = tmp_path / "report.json"
    migrate.migrate_database(
        fixture_db, report_path=report_path, backup_dir=tmp_path / "backups"
    )
    text = report_path.read_text(encoding="utf-8")
    for forbidden in (
        "測試早餐店",
        "測試交通行",
        "測試公司",
        "測試鏈上商店",
        "合成備註",
        "TestWallet",
        "TestBankA",
        "123.455",
        "4444.44",
        "12.345678",
    ):
        assert forbidden not in text
    payload = json.loads(text)
    assert payload["production_updated"] is False
    assert payload["checks"]["conservation"]["all_match"] is True


def test_backup_is_a_real_v1_copy(fixture_db, tmp_path):
    before = _digests(fixture_db)
    report = migrate.migrate_database(fixture_db, backup_dir=tmp_path / "backups")
    backup_path = report["backup"]["path"]
    assert _schema_version(backup_path) == "1"
    connection = _open(backup_path)
    try:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        connection.close()
    assert _digests(backup_path) == before


def test_cli_migrate_and_dry_run(fixture_db, tmp_path, capsys):
    from finance_core import __main__ as cli

    code = cli.main(
        [
            "migrate",
            "--db",
            str(fixture_db),
            "--to",
            "2",
            "--dry-run",
            "--report",
            str(tmp_path / "dry.json"),
            "--backup-dir",
            str(tmp_path / "backups"),
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["status"] == "dry_run_ok"
    assert payload["production_updated"] is False

    code = cli.main(
        [
            "migrate",
            "--db",
            str(fixture_db),
            "--to",
            "2",
            "--report",
            str(tmp_path / "real.json"),
            "--backup-dir",
            str(tmp_path / "backups"),
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["status"] == "migrated"
    assert payload["conservation_all_match"] is True


def test_cli_fails_cleanly_when_database_is_read_only(fixture_db, tmp_path, capsys):
    from finance_core import __main__ as cli

    os.chmod(fixture_db, 0o444)
    try:
        code = cli.main(
            [
                "migrate",
                "--db",
                str(fixture_db),
                "--backup-dir",
                str(tmp_path / "backups"),
            ]
        )
    finally:
        os.chmod(fixture_db, 0o644)
    assert code == 3
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["status"] == "failed"
    assert payload["error"] in ("MIGRATION_FAILED", "BACKUP_FAILED")
    assert _schema_version(fixture_db) == "1"
