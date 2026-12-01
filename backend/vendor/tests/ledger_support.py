"""Synthetic v2 databases and a live API client for the ledger-api tests.

Everything here is fictional: account keys, names, merchants, notes and amounts
are invented.  The production database is never opened by this module.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Any, Iterator

import pytest

from finance_core import db as core_db
from finance_core import migrate, schema_v1
from ledger_api.config import Config
from ledger_api.money import exact_minor, format_minor
from ledger_api.server import create_server
from ledger_api.timeutil import TAIPEI, now_taipei
from tests.fixtures import make_fixture_db

FIXED_NOW = datetime(2026, 11, 5, 12, 0, 0, tzinfo=TAIPEI)


def _minor(value: float | str, exponent: int) -> int:
    scaled = Decimal(str(value)).scaleb(exponent)
    return int(scaled.to_integral_value(rounding=ROUND_HALF_EVEN))


def normalise_supported_amounts(path: Path) -> Path:
    """Keep the shared *API* fixture inside the supported range (R5 §2 I2/I3).

    ``make_fixture_db`` deliberately stores one v1 amount (``123.455`` TWD) that
    is not an exact number of minor units, so the migration's half-even backfill
    stays covered by ``test_migrate``.  R5 §2 defines such a row as unsupported
    input, and the API refuses to serve unsupported data, so this fixture snaps
    each REAL to the amount its backfilled ``*_minor`` already means.  Every
    API-visible value is unchanged (read paths derive amounts from the minor
    columns); only the raw REAL becomes exactly representable.  Migration tests
    keep using the unmodified v1 fixture.
    """

    connection = core_db.open_rw(path)
    try:
        exponents = {
            str(row[0]): int(row[1])
            for row in connection.execute("SELECT code, minor_exponent FROM currencies")
        }
        updates: list[tuple[float, float, int]] = []
        for row in connection.execute(
            "SELECT id, amount, signed_amount, amount_minor, signed_amount_minor, currency"
            " FROM transactions"
        ):
            row_id, amount, signed = row[0], row[1], row[2]
            amount_minor, signed_minor, currency = row[3], row[4], row[5]
            if amount_minor is None or signed_minor is None:
                continue
            exponent = exponents.get(str(currency), 2)
            if (
                exact_minor(None, amount, exponent) is None
                or exact_minor(None, signed, exponent) is None
            ):
                updates.append(
                    (
                        float(format_minor(int(amount_minor), exponent)),
                        float(format_minor(int(signed_minor), exponent)),
                        int(row_id),
                    )
                )
        if updates:
            connection.executemany(
                "UPDATE transactions SET amount = ?, signed_amount = ? WHERE id = ?", updates
            )
        connection.commit()
    finally:
        connection.close()
    return path


def build_migrated(path: Path) -> Path:
    make_fixture_db.build(path)
    report = migrate.migrate_database(path)
    assert report["status"] == "migrated", report["status"]
    assert int(report["schema_version_after"]) == 2
    return normalise_supported_amounts(path)


def build_empty_migrated(path: Path) -> Path:
    connection = core_db.open_new_file(path)
    try:
        schema_v1.create_v1_schema(connection)
        connection.execute(
            "INSERT INTO meta (key, value, updated_at) VALUES ('schema_version','1',?)",
            ("2026-01-01T00:00:00+08:00",),
        )
        connection.commit()
    finally:
        connection.close()
    report = migrate.migrate_database(path)
    assert report["status"] == "migrated", report["status"]
    return path


def db_rows(path: Path, sql: str, params: tuple = ()) -> list[tuple]:
    with core_db.open_readonly(str(path)) as connection:
        return [tuple(row) for row in connection.execute(sql, params)]


def _insert_transaction(
    connection: sqlite3.Connection,
    *,
    idempotency_key: str,
    timestamp: str,
    transaction_type: str,
    account_key: str,
    amount: str,
    signed_amount: str,
    currency: str,
    category_key: str | None = None,
    merchant: str | None = None,
    note: str | None = None,
    source: str = "web",
    project_id: str | None = None,
    transfer_group_id: str | None = None,
    transfer_leg: str | None = None,
    fee_of_transaction_id: int | None = None,
) -> int:
    exponent = {"TWD": 2, "USDT": 6, "USD": 2, "JPY": 0}.get(currency, 2)
    amount_minor = _minor(amount, exponent)
    signed_minor = _minor(signed_amount, exponent)
    date_value = timestamp[:10]
    time_value = timestamp[11:19]
    cursor = connection.execute(
        "INSERT INTO transactions ("
        "idempotency_key, timestamp, date, time, transaction_type, account_key,"
        " amount, signed_amount, currency, category_key, merchant, note, source, status,"
        " data_quality, created_at, updated_at, amount_minor, signed_amount_minor,"
        " project_id, transfer_group_id, transfer_leg, version, fee_of_transaction_id)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'confirmed','user_entered',?,?,?,?,?,?,?,1,?)",
        (
            idempotency_key,
            timestamp,
            date_value,
            time_value,
            transaction_type,
            account_key,
            float(amount),
            float(signed_amount),
            currency,
            category_key,
            merchant,
            note,
            source,
            timestamp,
            timestamp,
            amount_minor,
            signed_minor,
            project_id,
            transfer_group_id,
            transfer_leg,
            fee_of_transaction_id,
        ),
    )
    return int(cursor.lastrowid)


def enrich_v2(path: Path) -> Path:
    """Add synthetic v2-only rows (children, transfers, budgets, ...)."""

    connection = core_db.open_rw(path)
    try:
        connection.execute("BEGIN")
        stamp = "2026-01-01T00:00:00+08:00"

        for key, group in (
            ("TestWallet", "cash"),
            ("TestBankA", "bank"),
            ("TestCard", "credit_card"),
            ("TestBroker", "investment"),
            ("TestCrypto", "investment"),
            ("TestLoanPayable", "liability"),
            ("TestReceivable", "receivable"),
            ("TestOther", "other"),
            ("TestDebtOther", "liability"),
        ):
            connection.execute(
                "UPDATE accounts SET account_group = ? WHERE account_key = ?", (group, key)
            )
        for key, opening_minor, opening_date in (
            ("TestWallet", 4000000, "2023-05-01"),
            ("TestBankA", 10000000, "2023-05-01"),
            ("TestCard", -500000, "2023-05-01"),
        ):
            connection.execute(
                "UPDATE accounts SET opening_balance_minor = ?, opening_date = ?"
                " WHERE account_key = ?",
                (opening_minor, opening_date, key),
            )
        connection.execute(
            "UPDATE accounts SET statement_day = 25, due_day = 15, credit_limit_minor = 5000000"
            " WHERE account_key = 'TestCard'"
        )
        connection.execute(
            "UPDATE accounts SET is_active = 0 WHERE account_key = 'TestOther'"
        )

        for key, name, parent in (
            # Synthetic, test-only child categories.  They exist solely to
            # prove that a main-category filter expands to its children; the
            # production migration deliberately adds no §8 categories.
            ("food.lunch", "測試午餐", "food"),
            ("food.dinner", "測試晚餐", "food"),
            ("transport.taxi", "測試計程車", "transport"),
        ):
            parent_kind = connection.execute(
                "SELECT kind FROM categories WHERE category_key = ?", (parent,)
            ).fetchone()[0]
            connection.execute(
                "INSERT INTO categories (category_key, display_name, parent_category, is_active,"
                " created_at, updated_at, kind, sort_order, icon, is_hidden, is_fixed_expense)"
                " VALUES (?,?,?,1,?,?,?,?,NULL,0,0)",
                (key, name, parent, stamp, stamp, parent_kind, 10),
            )

        connection.execute(
            "INSERT INTO tags (tag_id, name, sort_order, created_at, updated_at)"
            " VALUES ('tag-lunch','測試標籤',1,?,?)",
            (stamp, stamp),
        )
        connection.execute(
            "INSERT INTO projects (project_id, name, start_date, end_date, status,"
            " count_in_monthly_budget, note, created_at, updated_at)"
            " VALUES ('proj-test','測試專案','2026-01-01','2026-12-31','active',1,?,?,?)",
            ("合成專案", stamp, stamp),
        )
        connection.execute(
            "INSERT INTO project_budgets (project_id, currency, category_key, amount_minor)"
            " VALUES ('proj-test','TWD',NULL,500000)"
        )
        connection.execute(
            "INSERT INTO project_budgets (project_id, currency, category_key, amount_minor)"
            " VALUES ('proj-test','TWD','food',300000)"
        )

        fixture_transfer = {
            "fixture-trf-out": ("grp-fixture-trf", "out"),
            "fixture-trf-in": ("grp-fixture-trf", "in"),
            "fixture-ccp-card": ("grp-fixture-ccp", "in"),
            "fixture-ccp-bank": ("grp-fixture-ccp", "out"),
        }
        for idem, (group, leg) in fixture_transfer.items():
            connection.execute(
                "UPDATE transactions SET transfer_group_id = ?, transfer_leg = ?"
                " WHERE idempotency_key = ?",
                (group, leg, idem),
            )

        tx1 = connection.execute(
            "SELECT id FROM transactions WHERE idempotency_key = 'fixture-exp-1'"
        ).fetchone()[0]
        connection.execute("UPDATE transactions SET project_id = 'proj-test' WHERE id = ?", (tx1,))
        connection.execute(
            "INSERT INTO transaction_tags (transaction_id, tag_id) VALUES (?, 'tag-lunch')", (tx1,)
        )
        connection.execute(
            "INSERT INTO transaction_history (transaction_id, action, actor, request_id,"
            " before_json, after_json, changed_fields, created_at)"
            " VALUES (?, 'create', 'web:test', 'req-1', NULL, ?, '[\"amount\"]', ?)",
            (tx1, json.dumps({"amount": "111.11"}, ensure_ascii=False), stamp),
        )
        connection.execute(
            "INSERT INTO transaction_history (transaction_id, action, actor, request_id,"
            " before_json, after_json, changed_fields, created_at)"
            " VALUES (?, 'update', 'telegram-hermes', 'req-2', ?, ?, '[\"category\"]', ?)",
            (
                tx1,
                json.dumps({"category_key": "other"}, ensure_ascii=False),
                json.dumps({"category_key": "food"}, ensure_ascii=False),
                stamp,
            ),
        )

        _insert_transaction(
            connection,
            idempotency_key="v2-income-nov",
            timestamp="2026-11-01T09:00:00+08:00",
            transaction_type="income",
            account_key="TestBankA",
            amount="50000",
            signed_amount="50000",
            currency="TWD",
            category_key="income",
            merchant="測試公司",
            note="合成月薪",
        )
        lunch_id = _insert_transaction(
            connection,
            idempotency_key="v2-lunch-nov",
            timestamp="2026-11-04T12:00:00+08:00",
            transaction_type="expense",
            account_key="TestWallet",
            amount="250",
            signed_amount="-250",
            currency="TWD",
            category_key="food.lunch",
            merchant="測試午餐店",
            note="合成午餐",
            project_id="proj-test",
        )
        connection.execute(
            "INSERT INTO transaction_tags (transaction_id, tag_id) VALUES (?, 'tag-lunch')",
            (lunch_id,),
        )
        _insert_transaction(
            connection,
            idempotency_key="v2-subscription-nov",
            timestamp="2026-11-03T08:00:00+08:00",
            transaction_type="expense",
            account_key="TestBankA",
            amount="150",
            signed_amount="-150",
            currency="TWD",
            category_key="subscription",
            merchant="測試訂閱",
            note=None,
        )
        _insert_transaction(
            connection,
            idempotency_key="v2-usdt-expense",
            timestamp="2026-11-02T10:00:00+08:00",
            transaction_type="expense",
            account_key="TestCrypto",
            amount="5",
            signed_amount="-5",
            currency="USDT",
            category_key="other",
            merchant="測試鏈上商店",
        )
        _insert_transaction(
            connection,
            idempotency_key="v2-usdt-income",
            timestamp="2026-11-03T10:00:00+08:00",
            transaction_type="income",
            account_key="TestCrypto",
            amount="100",
            signed_amount="100",
            currency="USDT",
            category_key="income",
            merchant="測試鏈上收入",
        )

        transfer_out = _insert_transaction(
            connection,
            idempotency_key="v2-transfer-out",
            timestamp="2026-11-05T10:00:00+08:00",
            transaction_type="transfer",
            account_key="TestBankA",
            amount="1000",
            signed_amount="-1000",
            currency="TWD",
            transfer_group_id="grp-2026-trf",
            transfer_leg="out",
            note="合成轉出",
        )
        _insert_transaction(
            connection,
            idempotency_key="v2-transfer-in",
            timestamp="2026-11-05T10:00:00+08:00",
            transaction_type="transfer",
            account_key="TestWallet",
            amount="1000",
            signed_amount="1000",
            currency="TWD",
            transfer_group_id="grp-2026-trf",
            transfer_leg="in",
            note="合成轉入",
        )
        _insert_transaction(
            connection,
            idempotency_key="v2-transfer-fee",
            timestamp="2026-11-05T10:00:00+08:00",
            transaction_type="expense",
            account_key="TestBankA",
            amount="15",
            signed_amount="-15",
            currency="TWD",
            category_key="other",
            merchant="測試銀行",
            note="合成手續費",
        )
        fee_id = connection.execute(
            "SELECT id FROM transactions WHERE idempotency_key = 'v2-transfer-fee'"
        ).fetchone()[0]
        connection.execute(
            "UPDATE transactions SET fee_of_transaction_id = ? WHERE id = ?", (fee_id, transfer_out)
        )

        _insert_transaction(
            connection,
            idempotency_key="v2-card-expense",
            timestamp="2026-10-20T19:00:00+08:00",
            transaction_type="expense",
            account_key="TestCard",
            amount="300",
            signed_amount="-300",
            currency="TWD",
            category_key="food.dinner",
            merchant="測試晚餐店",
        )
        _insert_transaction(
            connection,
            idempotency_key="v2-card-payment",
            timestamp="2026-10-28T09:00:00+08:00",
            transaction_type="credit_card_payment",
            account_key="TestCard",
            amount="100",
            signed_amount="100",
            currency="TWD",
            transfer_group_id="grp-card-payment",
            transfer_leg="in",
        )
        _insert_transaction(
            connection,
            idempotency_key="v2-card-payment-out",
            timestamp="2026-10-28T09:00:00+08:00",
            transaction_type="credit_card_payment",
            account_key="TestBankA",
            amount="100",
            signed_amount="-100",
            currency="TWD",
            transfer_group_id="grp-card-payment",
            transfer_leg="out",
        )

        connection.execute(
            "INSERT INTO reconciliations (reconciliation_id, account_key, as_of, currency,"
            " actual_minor, computed_minor, diff_minor, resolution, adjustment_transaction_id,"
            " balance_snapshot_id, actor, note, created_at)"
            " VALUES ('recon-test-1','TestWallet','2026-10-01T00:00:00+08:00','TWD',"
            " 4000000, 4000000, 0, 'matched', NULL, NULL, 'web:test', NULL, ?)",
            (stamp,),
        )
        connection.execute(
            "INSERT INTO budgets (budget_id, category_key, currency, amount_minor,"
            " effective_from, rollover, created_at, updated_at)"
            " VALUES ('budget-food','food','TWD',100000,'2026-11',0,?,?)",
            (stamp, stamp),
        )
        connection.execute(
            "INSERT INTO budgets (budget_id, category_key, currency, amount_minor,"
            " effective_from, rollover, created_at, updated_at)"
            " VALUES ('budget-sub','subscription','TWD',10000,'2026-11',0,?,?)",
            (stamp, stamp),
        )
        connection.execute(
            "INSERT INTO savings_goals (goal_id, name, currency, target_minor, start_minor,"
            " start_date, deadline, progress_mode, linked_account_key, status, note,"
            " created_at, updated_at)"
            " VALUES ('goal-test','測試目標','TWD',10000000,2000000,'2026-01-01','2026-12-31',"
            " 'manual', NULL, 'active', NULL, ?, ?)",
            (stamp, stamp),
        )
        connection.execute(
            "INSERT INTO savings_goal_entries (entry_id, goal_id, entry_date, amount_minor,"
            " note, linked_transaction_id, created_at)"
            " VALUES ('entry-test','goal-test','2026-06-01',500000,NULL,NULL,?)",
            (stamp,),
        )
        template = json.dumps(
            {
                "type": "expense",
                "amount": "500",
                "currency": "TWD",
                "account_key": "TestWallet",
                "category_key": "food",
            },
            ensure_ascii=False,
        )
        connection.execute(
            "INSERT INTO recurring_rules (rule_id, name, template_json, freq, interval,"
            " by_weekday, by_monthday, time_local, start_date, end_date, mode, is_active,"
            " created_at, updated_at)"
            " VALUES ('rule-test','測試週期',?,'monthly',1,NULL,5,'08:00:00',"
            " '2026-01-01',NULL,'confirm',1,?,?)",
            (template, stamp, stamp),
        )
        connection.execute(
            "INSERT INTO recurring_occurrences (rule_id, due_date, status, transaction_id, decided_at)"
            " VALUES ('rule-test','2026-11-06','pending',NULL,NULL)"
        )

        deleted_row = {
            "id": 9001,
            "idempotency_key": "v2-trash",
            "timestamp": "2026-09-01T09:00:00+08:00",
            "date": "2026-09-01",
            "time": "09:00:00",
            "transaction_type": "expense",
            "account_key": "TestWallet",
            "amount": 77.0,
            "signed_amount": -77.0,
            "currency": "TWD",
            "category_key": "food",
            "merchant": "測試垃圾桶",
            "note": "合成刪除",
            "source": "web",
            "status": "confirmed",
            "data_quality": "user_entered",
            "created_at": "2026-09-01T09:00:00+08:00",
            "updated_at": "2026-09-01T09:00:00+08:00",
            "amount_minor": 7700,
            "signed_amount_minor": -7700,
            "version": 1,
            "project_id": None,
            "transfer_group_id": None,
            "transfer_leg": None,
            "recurring_rule_id": None,
            "fee_of_transaction_id": None,
        }
        connection.execute(
            "INSERT INTO transactions_trash (id, row_json, idempotency_key, transfer_group_id,"
            " date, account_key, deleted_at, deleted_by, delete_reason, purge_after)"
            " VALUES (9001, ?, 'v2-trash', NULL, '2026-09-01', 'TestWallet',"
            " '2026-09-02T09:00:00+08:00','web:test','合成刪除','2026-10-02T09:00:00+08:00')",
            (json.dumps(deleted_row, ensure_ascii=False),),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()
    return path


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    def text(self) -> str:
        return self.body.decode("utf-8")


class ApiClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/") + "/api/ledger"

    def get(self, path: str) -> Response:
        url = self.base_url + path
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                return Response(response.status, dict(response.headers), response.read())
        except urllib.error.HTTPError as error:
            return Response(error.code, dict(error.headers), error.read())

    def json(self, path: str) -> Any:
        response = self.get(path)
        assert response.status == 200, (path, response.status, response.body[:400])
        return response.json()


@contextmanager
def running_server(db_path: Path, *, now: datetime = FIXED_NOW) -> Iterator[ApiClient]:
    server = create_server(Config(db_path=str(db_path), port=0, now=now))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield ApiClient(f"http://{host}:{port}")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(scope="session")
def migrated_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("ledger-api-migrated") / "fixture-v2.db"
    return build_migrated(path)


@pytest.fixture(scope="session")
def rich_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("ledger-api-rich") / "fixture-rich-v2.db"
    build_migrated(path)
    return enrich_v2(path)


@pytest.fixture(scope="session")
def empty_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("ledger-api-empty") / "empty-v2.db"
    return build_empty_migrated(path)


@pytest.fixture(scope="session")
def migrated_api(migrated_db: Path) -> Iterator[ApiClient]:
    with running_server(migrated_db) as client:
        yield client


@pytest.fixture(scope="session")
def rich_api(rich_db: Path) -> Iterator[ApiClient]:
    with running_server(rich_db) as client:
        yield client


@pytest.fixture(scope="session")
def empty_api(empty_db: Path) -> Iterator[ApiClient]:
    with running_server(empty_db) as client:
        yield client
