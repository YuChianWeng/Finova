"""P2-C1b: ``create_transaction`` / ``create_transfer`` and their evidence.

Contract: ``projects/finance-redesign/TECH-SPEC-APPENDIX-C-P2-SANDBOX.md``
§7.2, §7.3, §8 and §9.  Every case runs against a synthetic, migrated copy of
the fixture database under ``private-data/`` (``pytest.ini`` sets
``--basetemp=private-data/pytest-work``); the production ledger is never
opened, and the last test proves ``open_rw`` refuses it even when the
production directory is listed in ``allow_roots``.

The rollback cases use real SQLite triggers rather than monkeypatched helpers:
the second leg fails *inside* the database, so what is proven is the actual
transaction boundary, not the test's own bookkeeping.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from finance_core import db, write
from finance_core.errors import (
    AMOUNT_NOT_POSITIVE,
    AMOUNT_PRECISION,
    CARD_PAYMENT_TARGET_NOT_CARD,
    CATEGORY_KIND_MISMATCH,
    IDEMPOTENCY_CONFLICT,
    INVARIANT_VIOLATION,
    TRANSFER_SAME_ACCOUNT,
    UNKNOWN_ACCOUNT,
    UNKNOWN_CATEGORY,
    VALIDATION_ERROR,
    WriteError,
)
from ledger_api.timeutil import TAIPEI
from tests.ledger_support import build_migrated

REPO_ROOT = Path(__file__).resolve().parents[1]
PRIVATE_DATA = REPO_ROOT / "private-data"
PRODUCTION_DIR = "/home/ubuntu/data/finance"
PRODUCTION_DB = "/home/ubuntu/data/finance/finance.db"

#: One request's server-side clock; microseconds must be truncated (§9.2).
NOW = datetime(2026, 11, 12, 9, 30, 15, 654321, tzinfo=TAIPEI)
STAMP = "2026-11-12T09:30:15+08:00"

KEY = "web:3f6c1e0a-2b7d-4a8e-9b51-7c2f0d9e4a11"
TRANSFER_KEY = "web:8a1d2c3b-4e5f-4a6b-8c9d-0e1f2a3b4c5d"

TABLES = ("transactions", "raw_events", "transaction_history", "transaction_tags")


# ---------------------------------------------------------------------------
# sandbox
# ---------------------------------------------------------------------------
@pytest.fixture()
def sandbox(tmp_path: Path) -> Path:
    """Scratch space that must live under ``private-data/`` (never production)."""

    resolved = Path(os.path.realpath(tmp_path))
    assert PRIVATE_DATA in resolved.parents, (
        f"this suite must run under {PRIVATE_DATA} (pytest.ini --basetemp),"
        f" got {resolved}"
    )
    assert PRODUCTION_DIR not in str(resolved), f"refusing a production path: {resolved}"
    return resolved


@pytest.fixture()
def work(sandbox: Path) -> Path:
    """A private directory with the mode ``trusted_parent`` requires."""

    path = sandbox / "work"
    path.mkdir(mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


@pytest.fixture()
def db_path(work: Path) -> Path:
    path = work / "ledger-v2.db"
    build_migrated(path)
    return path


def _open(path: Path):
    return db.open_rw(path, allow_roots=[str(path.parent)])


# ---------------------------------------------------------------------------
# payloads
# ---------------------------------------------------------------------------
def _origin(**overrides) -> dict:
    origin = {
        "source": "web",
        "client": "wealth-dashboard",
        "actor": "web:fixture@example.test",
        "request_id": "req-0001",
    }
    origin.update(overrides)
    return origin


def _transaction(**overrides) -> dict:
    payload = {
        "idempotency_key": KEY,
        "type": "expense",
        "amount": "120",
        "currency": "TWD",
        "account_key": "TestWallet",
        "category_key": "food",
        "occurred_at": "2026-11-03T12:30:00+08:00",
        "merchant": "測試學餐",
        "note": None,
        "tag_ids": [],
        "project_id": None,
        "origin": _origin(),
    }
    payload.update(overrides)
    return payload


def _transfer(**overrides) -> dict:
    payload = {
        "idempotency_key": TRANSFER_KEY,
        "type": "transfer",
        "from_account_key": "TestBankA",
        "to_account_key": "TestWallet",
        "amount_out": "500",
        "occurred_at": "2026-11-04T08:00:00+08:00",
        "note": "測試轉帳",
        "origin": _origin(),
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# read helpers
# ---------------------------------------------------------------------------
def _one(connection, sql: str, params: tuple = ()) -> tuple | None:
    return connection.execute(sql, params).fetchone()


def _scalar(connection, sql: str, params: tuple = ()) -> int:
    return int(connection.execute(sql, params).fetchone()[0])


def _counts(connection) -> dict[str, int]:
    return {table: _scalar(connection, f"SELECT COUNT(*) FROM {table}") for table in TABLES}


def _transaction_row(connection, transaction_id: int) -> dict:
    columns = (
        "id",
        "idempotency_key",
        "timestamp",
        "date",
        "time",
        "transaction_type",
        "account_key",
        "amount",
        "signed_amount",
        "amount_minor",
        "signed_amount_minor",
        "currency",
        "category_key",
        "merchant",
        "note",
        "client",
        "source",
        "status",
        "data_quality",
        "raw_event_id",
        "created_at",
        "updated_at",
        "transfer_group_id",
        "transfer_leg",
        "version",
    )
    row = connection.execute(
        f"SELECT {', '.join(columns)} FROM transactions WHERE id = ?", (transaction_id,)
    ).fetchone()
    assert row is not None, f"transaction {transaction_id} not found"
    return dict(zip(columns, row))


def _raw_event(connection, key: str) -> dict:
    columns = ("id", "received_at", "source", "event_type", "idempotency_key", "payload_json", "status", "created_at")
    row = connection.execute(
        f"SELECT {', '.join(columns)} FROM raw_events WHERE idempotency_key = ?", (key,)
    ).fetchone()
    assert row is not None, f"raw event for {key} not found"
    return dict(zip(columns, row))


# ---------------------------------------------------------------------------
# create_transaction
# ---------------------------------------------------------------------------
def test_create_transaction_writes_all_four_tables(db_path: Path):
    with _open(db_path) as connection:
        connection.execute(
            "INSERT INTO tags (tag_id, name, sort_order, created_at, updated_at)"
            " VALUES ('tag_food', '飲食', 0, ?, ?)",
            (STAMP, STAMP),
        )
        connection.commit()

        result = write.create_transaction(
            connection,
            _transaction(tag_ids=["tag_food"]),
            now=NOW,
        )

        assert result.status == "created"
        assert result.created is True
        assert len(result.ids) == 1
        assert result.version == 1
        assert result.raw_event_id is not None

        row = _transaction_row(connection, result.ids[0])
        assert row["idempotency_key"] == KEY
        assert row["timestamp"] == "2026-11-03T12:30:00+08:00"
        assert row["date"] == "2026-11-03"
        assert row["time"] == "12:30:00"
        assert row["transaction_type"] == "expense"
        assert row["account_key"] == "TestWallet"
        assert row["amount_minor"] == 12000
        assert row["signed_amount_minor"] == -12000
        assert row["currency"] == "TWD"
        assert row["category_key"] == "food"
        assert row["merchant"] == "測試學餐"
        assert row["source"] == "web"
        assert row["client"] == "wealth-dashboard"
        assert row["status"] == "confirmed"
        assert row["data_quality"] == "user_entered"
        assert row["version"] == 1
        assert row["raw_event_id"] == result.raw_event_id
        # §9.2: every write timestamp is the server's now(), truncated to the second.
        assert row["created_at"] == STAMP
        assert row["updated_at"] == STAMP

        event = _raw_event(connection, KEY)
        assert event["id"] == result.raw_event_id
        assert event["received_at"] == STAMP
        assert event["source"] == "web"
        assert event["event_type"] == "finance_transaction"
        assert event["status"] == "ok"
        assert event["created_at"] == STAMP
        payload = json.loads(event["payload_json"])
        assert payload["request_id"] == "req-0001"
        assert payload["request"]["amount"] == "120"
        assert isinstance(payload["request"]["amount"], str)  # no float in canonical JSON

        history = connection.execute(
            "SELECT action, actor, request_id, before_json, after_json, created_at"
            " FROM transaction_history WHERE transaction_id = ?",
            (result.ids[0],),
        ).fetchone()
        assert history is not None
        assert history[0] == "create"
        assert history[1] == "web:fixture@example.test"
        assert history[2] == "req-0001"
        assert history[3] is None
        assert json.loads(history[4])["amount"] == "120"
        assert history[5] == STAMP

        assert connection.execute(
            "SELECT tag_id FROM transaction_tags WHERE transaction_id = ?",
            (result.ids[0],),
        ).fetchall() == [("tag_food",)]


def test_signed_amount_follows_the_sign_table(db_path: Path):
    with _open(db_path) as connection:
        expense = write.create_transaction(connection, _transaction(), now=NOW)
        income = write.create_transaction(
            connection,
            _transaction(
                idempotency_key=KEY + "-income",
                type="income",
                amount="4444.44",
                category_key="income",
                merchant="測試公司",
            ),
            now=NOW,
        )
        expense_row = _transaction_row(connection, expense.ids[0])
        income_row = _transaction_row(connection, income.ids[0])
        assert (expense_row["amount_minor"], expense_row["signed_amount_minor"]) == (12000, -12000)
        assert (income_row["amount_minor"], income_row["signed_amount_minor"]) == (444444, 444444)
        assert expense_row["signed_amount"] < 0 < income_row["signed_amount"]


@pytest.mark.parametrize(
    "occurred_at,stored,day",
    [
        # An explicit offset is the same instant, stored in Taipei time.
        ("2026-11-03T04:30:00+00:00", "2026-11-03T12:30:00+08:00", "2026-11-03"),
        # Crossing midnight in UTC is a different Taipei day, and date follows I4.
        ("2026-11-03T20:00:00+00:00", "2026-11-04T04:00:00+08:00", "2026-11-04"),
        # Sub-second precision is dropped to the schema's HH:MM:SS granularity.
        ("2026-11-03T12:30:00.987+08:00", "2026-11-03T12:30:00+08:00", "2026-11-03"),
    ],
)
def test_occurred_at_is_normalised_to_taipei(db_path: Path, occurred_at, stored, day):
    with _open(db_path) as connection:
        result = write.create_transaction(
            connection, _transaction(occurred_at=occurred_at), now=NOW
        )
        row = _transaction_row(connection, result.ids[0])
        assert row["timestamp"] == stored
        assert row["date"] == day
        assert row["time"] == stored[11:19]


@pytest.mark.parametrize(
    "occurred_at",
    [
        "2026-11-03T12:30:00",  # naive string, no offset (§15.3 C14)
        datetime(2026, 11, 3, 12, 30, 0),  # naive datetime object
    ],
)
def test_occurred_at_without_offset_is_refused(db_path: Path, occurred_at):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transaction(
                connection, _transaction(occurred_at=occurred_at), now=NOW
            )
        assert caught.value.code == VALIDATION_ERROR
        assert caught.value.api_code == VALIDATION_ERROR
        assert set(caught.value.details or {}) == {"occurred_at"}
        assert _counts(connection) == before
        assert connection.in_transaction is False


def test_transfer_refuses_occurred_at_without_offset(db_path: Path):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transfer(
                connection, _transfer(occurred_at="2026-11-04T08:00:00"), now=NOW
            )
        assert caught.value.code == VALIDATION_ERROR
        assert "occurred_at" in (caught.value.details or {})
        assert _counts(connection) == before
        assert connection.in_transaction is False


def test_occurred_at_without_a_time_is_refused(db_path: Path):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transaction(connection, _transaction(occurred_at="2026-11-03"), now=NOW)
        assert caught.value.code == VALIDATION_ERROR
        assert "occurred_at" in (caught.value.details or {})
        assert _counts(connection) == before


def test_duplicate_returns_the_existing_id_and_writes_nothing(db_path: Path):
    with _open(db_path) as connection:
        first = write.create_transaction(connection, _transaction(), now=NOW)
        before = _counts(connection)

        second = write.create_transaction(connection, _transaction(), now=NOW)

        assert second.status == "duplicate"
        assert second.duplicated is True
        assert second.ids == first.ids
        assert second.raw_event_id is None
        assert _counts(connection) == before
        assert connection.execute(
            "SELECT COUNT(*) FROM transactions WHERE idempotency_key = ?", (KEY,)
        ).fetchone()[0] == 1


def test_idempotency_conflict_does_not_overwrite(db_path: Path):
    with _open(db_path) as connection:
        created = write.create_transaction(connection, _transaction(), now=NOW)
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.create_transaction(connection, _transaction(amount="121"), now=NOW)

        assert caught.value.code == IDEMPOTENCY_CONFLICT
        assert caught.value.api_code == IDEMPOTENCY_CONFLICT
        assert caught.value.details == {"idempotency_key": [KEY]}
        assert _counts(connection) == before
        row = _transaction_row(connection, created.ids[0])
        assert row["amount_minor"] == 12000  # the original value is untouched
        assert row["version"] == 1


@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_idempotency_key_is_refused(db_path: Path, value):
    with _open(db_path) as connection:
        before = _counts(connection)
        payload = _transaction()
        payload["idempotency_key"] = value
        with pytest.raises(WriteError) as caught:
            write.create_transaction(connection, payload, now=NOW)
        assert caught.value.code == VALIDATION_ERROR
        assert "idempotency_key" in (caught.value.details or {})
        assert _counts(connection) == before
        assert connection.in_transaction is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("created_at", STAMP),
        ("updated_at", STAMP),
        ("received_at", STAMP),
        ("source", "web"),
        ("version", 1),
        ("raw_event_id", 1),
        ("transfer_group_id", "group-1"),
        # date/time are NOT reserved any more: C14 derives them from
        # occurred_at and only refuses a value that contradicts it.  Every
        # other server-decided write field is still refused (§9.2, §9.4).
    ],
)
def test_caller_supplied_server_fields_are_refused(db_path: Path, field, value):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transaction(connection, _transaction(**{field: value}), now=NOW)
        assert caught.value.code == VALIDATION_ERROR
        assert field in (caught.value.details or {})
        assert _counts(connection) == before
        assert connection.in_transaction is False


# ---------------------------------------------------------------------------
# date/time echoed by the caller (§15.3 C14: matching is allowed)
# ---------------------------------------------------------------------------
def test_matching_date_is_accepted_and_the_row_uses_the_derived_date(db_path: Path):
    with _open(db_path) as connection:
        result = write.create_transaction(connection, _transaction(date="2026-11-03"), now=NOW)

        assert result.status == "created"
        row = _transaction_row(connection, result.ids[0])
        assert row["date"] == "2026-11-03"
        assert row["timestamp"] == "2026-11-03T12:30:00+08:00"


def test_date_is_compared_after_conversion_to_taipei(db_path: Path):
    """The comparison uses the converted instant, not the caller's string.

    ``2026-11-03T20:00:00+00:00`` is ``2026-11-04`` in Taipei, so echoing the
    UTC date must be refused even though ``occurred_at`` starts with it.
    """

    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transaction(
                connection,
                _transaction(
                    occurred_at="2026-11-03T20:00:00+00:00", date="2026-11-03"
                ),
                now=NOW,
            )
        assert caught.value.code == VALIDATION_ERROR
        assert set(caught.value.details or {}) == {"date"}
        assert _counts(connection) == before

        result = write.create_transaction(
            connection,
            _transaction(
                occurred_at="2026-11-03T20:00:00+00:00", date="2026-11-04"
            ),
            now=NOW,
        )
        row = _transaction_row(connection, result.ids[0])
        assert row["date"] == "2026-11-04"
        assert row["time"] == "04:00:00"


@pytest.mark.parametrize("date", ["2026-11-04", "2026-11-03T00:00:00", 20261103])
def test_mismatched_date_is_refused(db_path: Path, date):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transaction(connection, _transaction(date=date), now=NOW)
        assert caught.value.code == VALIDATION_ERROR
        assert caught.value.api_code == VALIDATION_ERROR
        assert set(caught.value.details or {}) == {"date"}
        assert _counts(connection) == before
        assert connection.in_transaction is False


@pytest.mark.parametrize("time", ["12:30", "12:30:00"])
def test_matching_time_is_accepted(db_path: Path, time):
    with _open(db_path) as connection:
        result = write.create_transaction(connection, _transaction(time=time), now=NOW)

        assert result.status == "created"
        row = _transaction_row(connection, result.ids[0])
        assert row["time"] == "12:30:00"
        assert row["timestamp"] == "2026-11-03T12:30:00+08:00"


@pytest.mark.parametrize("time", ["12:31", "12:30:59", "12:30:00+08:00"])
def test_mismatched_time_is_refused(db_path: Path, time):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transaction(connection, _transaction(time=time), now=NOW)
        assert caught.value.code == VALIDATION_ERROR
        assert set(caught.value.details or {}) == {"time"}
        assert _counts(connection) == before
        assert connection.in_transaction is False


def test_null_date_and_time_mean_omitted(db_path: Path):
    with _open(db_path) as connection:
        result = write.create_transaction(
            connection, _transaction(date=None, time=None), now=NOW
        )
        assert result.status == "created"


def test_finova_shaped_payload_is_accepted(db_path: Path):
    """A payload in the shape the web form produces must not be a 400.

    ``projects/Finova/src/ui/entry.ts`` keeps ``date``/``time`` in the entry
    state and builds ``occurred_at`` with ``isoDateTime(e.date, e.time)``;
    ``splitDT`` turns an instant back into exactly those two values
    (``YYYY-MM-DD`` and ``HH:MM``).  A payload carrying the pair alongside
    ``occurred_at`` is therefore self-consistent by construction, and C14
    requires that a matching ``date`` be accepted rather than refused for its
    presence.
    """

    occurred_at = "2026-11-03T12:30:00+08:00"
    shaped = _transaction(
        occurred_at=occurred_at, date=occurred_at[:10], time=occurred_at[11:16]
    )

    with _open(db_path) as connection:
        result = write.create_transaction(connection, shaped, now=NOW)

        assert result.status == "created"
        row = _transaction_row(connection, result.ids[0])
        assert (row["date"], row["time"]) == ("2026-11-03", "12:30:00")
        assert row["timestamp"] == occurred_at


def test_finova_shaped_transfer_payload_is_accepted(db_path: Path):
    occurred_at = "2026-11-04T08:00:00+08:00"
    with _open(db_path) as connection:
        result = write.create_transfer(
            connection,
            _transfer(
                occurred_at=occurred_at,
                date=occurred_at[:10],
                time=occurred_at[11:16],
            ),
            now=NOW,
        )

        assert result.status == "created"
        for transaction_id in result.ids:
            row = _transaction_row(connection, transaction_id)
            assert (row["date"], row["time"]) == ("2026-11-04", "08:00:00")


@pytest.mark.parametrize(
    "overrides",
    [
        {"date": "2026-11-04"},
        {"time": "08:00"},
        {"date": "2026-11-04", "time": "08:00:00"},
    ],
)
def test_transfer_accepts_matching_date_and_time(db_path: Path, overrides):
    with _open(db_path) as connection:
        result = write.create_transfer(connection, _transfer(**overrides), now=NOW)

        assert result.status == "created"
        for transaction_id in result.ids:
            row = _transaction_row(connection, transaction_id)
            assert (row["date"], row["time"]) == ("2026-11-04", "08:00:00")


@pytest.mark.parametrize("field,value", [("date", "2026-11-05"), ("time", "08:01")])
def test_transfer_refuses_mismatched_date_and_time(db_path: Path, field, value):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transfer(connection, _transfer(**{field: value}), now=NOW)
        assert caught.value.code == VALIDATION_ERROR
        assert set(caught.value.details or {}) == {field}
        assert _counts(connection) == before
        assert connection.in_transaction is False


def test_unknown_origin_is_refused(db_path: Path):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transaction(
                connection, _transaction(origin=_origin(source="other")), now=NOW
            )
        assert caught.value.code == VALIDATION_ERROR
        assert caught.value.details == {"origin": ["未知來源，寫入拒絕"]}
        assert _counts(connection) == before


@pytest.mark.parametrize(
    "amount,code",
    [
        ("120.005", AMOUNT_PRECISION),  # half a minor: I2's frozen boundary
        ("0", AMOUNT_NOT_POSITIVE),
        ("-1", AMOUNT_NOT_POSITIVE),
        ("10000000000.01", VALIDATION_ERROR),  # §7.3.8 cap
        ("abc", VALIDATION_ERROR),
        (120.0, VALIDATION_ERROR),  # float input is refused, never rounded
    ],
)
def test_amount_validation_writes_nothing(db_path: Path, amount, code):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transaction(connection, _transaction(amount=amount), now=NOW)
        assert caught.value.code == code
        assert _counts(connection) == before
        assert connection.in_transaction is False


def test_amount_is_stored_as_exact_minor_not_float_arithmetic(db_path: Path):
    with _open(db_path) as connection:
        result = write.create_transaction(
            connection, _transaction(amount="0.07"), now=NOW
        )
        row = _transaction_row(connection, result.ids[0])
        assert row["amount_minor"] == 7
        assert row["signed_amount_minor"] == -7
        # The REAL column still resolves to exactly the same minor (I3 agrees).
        assert Decimal(str(row["amount"])) == Decimal("0.07")


def test_account_resolution_uses_key_name_and_alias(db_path: Path):
    with _open(db_path) as connection:
        by_name = write.create_transaction(
            connection,
            _transaction(idempotency_key=KEY + "-name", account_key="測試錢包"),
            now=NOW,
        )
        by_alias = write.create_transaction(
            connection,
            _transaction(idempotency_key=KEY + "-alias", account_key="測試錢包暱稱"),
            now=NOW,
        )
        assert _transaction_row(connection, by_name.ids[0])["account_key"] == "TestWallet"
        assert _transaction_row(connection, by_alias.ids[0])["account_key"] == "TestWallet"


@pytest.mark.parametrize(
    "overrides,code",
    [
        ({"account_key": "NoSuchAccount"}, UNKNOWN_ACCOUNT),
        ({"category_key": "no.such.category"}, UNKNOWN_CATEGORY),
        ({"category_key": "income"}, CATEGORY_KIND_MISMATCH),
    ],
)
def test_unknown_or_mismatched_references_are_refused(db_path: Path, overrides, code):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transaction(connection, _transaction(**overrides), now=NOW)
        assert caught.value.code == code
        assert _counts(connection) == before


# ---------------------------------------------------------------------------
# create_transfer
# ---------------------------------------------------------------------------
def test_create_transfer_writes_two_legs_in_one_transaction(db_path: Path):
    with _open(db_path) as connection:
        result = write.create_transfer(connection, _transfer(), now=NOW)

        assert result.status == "created"
        assert len(result.ids) == 2
        assert result.transfer_group_id == TRANSFER_KEY
        out_row = _transaction_row(connection, result.ids[0])
        in_row = _transaction_row(connection, result.ids[1])

        assert out_row["idempotency_key"] == TRANSFER_KEY + "#out"
        assert in_row["idempotency_key"] == TRANSFER_KEY + "#in"
        assert out_row["transfer_group_id"] == in_row["transfer_group_id"] == TRANSFER_KEY
        assert (out_row["transfer_leg"], in_row["transfer_leg"]) == ("out", "in")
        assert out_row["account_key"] == "TestBankA"
        assert in_row["account_key"] == "TestWallet"
        assert out_row["signed_amount_minor"] == -50000
        assert in_row["signed_amount_minor"] == 50000
        assert out_row["amount_minor"] == in_row["amount_minor"] == 50000
        assert out_row["transaction_type"] == "transfer"
        assert out_row["timestamp"] == in_row["timestamp"] == "2026-11-04T08:00:00+08:00"
        assert out_row["note"] == in_row["note"] == "測試轉帳"
        assert out_row["raw_event_id"] == in_row["raw_event_id"] == result.raw_event_id

        event = _raw_event(connection, TRANSFER_KEY)
        payload = json.loads(event["payload_json"])
        assert [leg["transfer_leg"] for leg in payload["legs"]] == ["out", "in"]
        assert payload["legs"][0]["signed_amount"] == "-500"
        assert payload["legs"][1]["signed_amount"] == "500"

        history = connection.execute(
            "SELECT transaction_id FROM transaction_history ORDER BY id"
        ).fetchall()
        assert [row[0] for row in history] == list(result.ids)


def test_transfer_same_account_is_refused(db_path: Path):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transfer(connection, _transfer(to_account_key="TestBankA"), now=NOW)
        assert caught.value.code == TRANSFER_SAME_ACCOUNT
        assert _counts(connection) == before
        assert connection.in_transaction is False


def test_credit_card_payment_requires_a_credit_card_target(db_path: Path):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transfer(
                connection,
                _transfer(type="credit_card_payment", to_account_key="TestOther"),
                now=NOW,
            )
        assert caught.value.code == CARD_PAYMENT_TARGET_NOT_CARD
        assert _counts(connection) == before

        result = write.create_transfer(
            connection,
            _transfer(idempotency_key=TRANSFER_KEY + "-card", type="credit_card_payment", to_account_key="TestCard"),
            now=NOW,
        )
        assert result.status == "created"
        in_row = _transaction_row(connection, result.ids[1])
        assert in_row["account_key"] == "TestCard"
        assert in_row["signed_amount_minor"] == 50000  # 欠款減少


def test_cross_currency_transfer_requires_amount_in(db_path: Path):
    with _open(db_path) as connection:
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.create_transfer(connection, _transfer(to_account_key="TestCrypto"), now=NOW)
        assert caught.value.code == VALIDATION_ERROR
        assert "amount_in" in (caught.value.details or {})
        assert _counts(connection) == before

        result = write.create_transfer(
            connection,
            _transfer(
                idempotency_key=TRANSFER_KEY + "-fx",
                to_account_key="TestCrypto",
                amount_out="500",
                amount_in="15.5",
            ),
            now=NOW,
        )
        out_row = _transaction_row(connection, result.ids[0])
        in_row = _transaction_row(connection, result.ids[1])
        assert (out_row["currency"], out_row["amount_minor"]) == ("TWD", 50000)
        assert (in_row["currency"], in_row["amount_minor"]) == ("USDT", 15500000)


def test_transfer_duplicate_and_conflict(db_path: Path):
    with _open(db_path) as connection:
        created = write.create_transfer(connection, _transfer(), now=NOW)
        before = _counts(connection)

        duplicate = write.create_transfer(connection, _transfer(), now=NOW)
        assert duplicate.status == "duplicate"
        assert duplicate.ids == created.ids
        assert _counts(connection) == before

        with pytest.raises(WriteError) as caught:
            write.create_transfer(connection, _transfer(amount_out="501"), now=NOW)
        assert caught.value.code == IDEMPOTENCY_CONFLICT
        assert _counts(connection) == before


def test_second_leg_failure_rolls_back_the_first_leg(db_path: Path):
    """Fault injection through a real trigger: the out leg must not survive."""

    with _open(db_path) as connection:
        connection.execute(
            "CREATE TRIGGER synthetic_second_leg_failure"
            " BEFORE INSERT ON transactions"
            " WHEN NEW.transfer_leg = 'in'"
            " BEGIN SELECT RAISE(ABORT, 'synthetic second-leg failure'); END"
        )
        connection.commit()
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.create_transfer(connection, _transfer(), now=NOW)

        assert caught.value.code == VALIDATION_ERROR  # sqlite3.IntegrityError, mapped
        assert _counts(connection) == before
        assert _scalar(
            connection,
            "SELECT COUNT(*) FROM transactions WHERE transfer_group_id = ?",
            (TRANSFER_KEY,),
        ) == 0
        assert _scalar(
            connection,
            "SELECT COUNT(*) FROM raw_events WHERE idempotency_key = ?",
            (TRANSFER_KEY,),
        ) == 0
        assert _scalar(connection, "SELECT COUNT(*) FROM transaction_history") == 0
        assert connection.in_transaction is False


# ---------------------------------------------------------------------------
# invariants (§8.3)
# ---------------------------------------------------------------------------
def test_candidate_invariant_violation_rolls_back_without_orphans(db_path: Path):
    """A row that breaks I2 inside our transaction must leave nothing behind."""

    with _open(db_path) as connection:
        connection.execute(
            "CREATE TRIGGER synthetic_invariant_break"
            " AFTER INSERT ON transactions"
            " BEGIN"
            "   INSERT INTO transactions ("
            "     idempotency_key, timestamp, date, time, transaction_type, account_key,"
            "     amount, signed_amount, currency, category_key, merchant, note, source,"
            "     status, data_quality, created_at, updated_at, amount_minor,"
            "     signed_amount_minor, version)"
            "   VALUES ('synthetic-bad-row', '2026-11-03T12:30:00+08:00', '2026-11-03',"
            "     '12:30:00', 'expense', 'TestWallet', 1.005, -1.005, 'TWD', 'food',"
            "     NULL, NULL, 'web', 'confirmed', 'user_entered',"
            "     '2026-11-03T12:30:00+08:00', '2026-11-03T12:30:00+08:00', NULL, NULL, 1);"
            " END"
        )
        connection.commit()
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.create_transaction(connection, _transaction(), now=NOW)

        assert caught.value.code == INVARIANT_VIOLATION
        assert caught.value.api_code == VALIDATION_ERROR  # §11.2: never its own API code
        assert (caught.value.details or {}).get("rule") == ["I2"]
        assert (caught.value.details or {}).get("request_id") == ["req-0001"]
        assert _counts(connection) == before
        assert _scalar(
            connection, "SELECT COUNT(*) FROM transactions WHERE idempotency_key = ?", (KEY,)
        ) == 0
        assert _scalar(
            connection, "SELECT COUNT(*) FROM raw_events WHERE idempotency_key = ?", (KEY,)
        ) == 0
        assert connection.in_transaction is False


def test_existing_violation_blocks_the_write(db_path: Path):
    """§8.3.2: never add rows to a database already outside the supported range."""

    with _open(db_path) as connection:
        connection.execute(
            "INSERT INTO transactions (idempotency_key, timestamp, date, time,"
            " transaction_type, account_key, amount, signed_amount, currency,"
            " category_key, source, status, data_quality, created_at, updated_at,"
            " amount_minor, signed_amount_minor, version)"
            " VALUES ('legacy-bad-row', '2026-11-01T10:00:00+08:00', '2026-11-01',"
            " '10:00:00', 'expense', 'TestWallet', 1.005, -1.005, 'TWD', 'food',"
            " 'legacy', 'confirmed', 'user_entered', '2026-11-01T10:00:00+08:00',"
            " '2026-11-01T10:00:00+08:00', NULL, NULL, 1)"
        )
        connection.commit()
        transactions_before = _scalar(connection, "SELECT COUNT(*) FROM transactions")
        raw_before = _scalar(connection, "SELECT COUNT(*) FROM raw_events")

        with pytest.raises(WriteError) as caught:
            write.create_transaction(connection, _transaction(), now=NOW)

        assert caught.value.code == INVARIANT_VIOLATION
        assert "I2" in (caught.value.details or {}).get("rule", [])
        assert _scalar(connection, "SELECT COUNT(*) FROM transactions") == transactions_before
        assert _scalar(connection, "SELECT COUNT(*) FROM raw_events") == raw_before
        assert _scalar(
            connection, "SELECT COUNT(*) FROM transactions WHERE idempotency_key = ?", (KEY,)
        ) == 0


# ---------------------------------------------------------------------------
# the production boundary
# ---------------------------------------------------------------------------
def test_fixture_database_lives_outside_production(db_path: Path):
    resolved = Path(os.path.realpath(db_path))
    assert PRIVATE_DATA in resolved.parents
    assert not str(resolved).startswith(str(Path(os.path.realpath(PRODUCTION_DIR))) + os.sep)


def test_open_rw_still_refuses_production_even_when_allow_listed(monkeypatch):
    """The test database cannot be production, because production cannot open."""

    def _no_connect(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("sqlite3.connect must not be reached for a production path")

    monkeypatch.setattr(sqlite3, "connect", _no_connect)
    with pytest.raises(db.ProductionPathRefused) as caught:
        db.open_rw(PRODUCTION_DB, allow_roots=[PRODUCTION_DIR])
    assert caught.value.code == db.ERROR_PRODUCTION_PATH_REFUSED
    assert "finance" in str(caught.value)
