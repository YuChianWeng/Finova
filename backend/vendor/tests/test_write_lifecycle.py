"""P2-C1c: ``update`` / ``delete`` / ``restore`` / ``bulk`` and their evidence.

Contract: ``projects/finance-redesign/TECH-SPEC-APPENDIX-C-P2-SANDBOX.md``
§7.3.3-§7.3.7, §9.3 and §7.6, together with ``TECH-SPEC.md`` §5.1/§5.3.

Every case runs against a synthetic, migrated copy of the fixture database
under ``private-data/`` (``pytest.ini`` sets ``--basetemp=private-data/pytest-work``);
the production ledger is never opened.  The rollback cases use real SQLite
triggers instead of monkeypatched helpers, so what is proven is the actual
transaction boundary rather than the test's own bookkeeping.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from finance_core import db, write
from finance_core.errors import (
    AMOUNT_PRECISION,
    CARD_PAYMENT_TARGET_NOT_CARD,
    CATEGORY_KIND_MISMATCH,
    INVARIANT_VIOLATION,
    NOT_FOUND,
    RESTORE_CONFLICT,
    TRANSFER_SAME_ACCOUNT,
    UNKNOWN_ACCOUNT,
    VALIDATION_ERROR,
    VERSION_CONFLICT,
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
#: A later request clock: restore must move ``updated_at`` forward.
LATER = datetime(2026, 11, 13, 18, 5, 0, 999999, tzinfo=TAIPEI)
LATER_STAMP = "2026-11-13T18:05:00+08:00"

KEY = "web:3f6c1e0a-2b7d-4a8e-9b51-7c2f0d9e4a11"
TRANSFER_KEY = "web:8a1d2c3b-4e5f-4a6b-8c9d-0e1f2a3b4c5d"

ORIGIN = {
    "source": "web",
    "client": "wealth-dashboard",
    "actor": "web:fixture@example.test",
    "request_id": "req-c1c",
}

TABLES = (
    "transactions",
    "transactions_trash",
    "raw_events",
    "transaction_history",
    "transaction_tags",
)


# ---------------------------------------------------------------------------
# sandbox
# ---------------------------------------------------------------------------
@pytest.fixture()
def sandbox(tmp_path: Path) -> Path:
    resolved = Path(os.path.realpath(tmp_path))
    assert PRIVATE_DATA in resolved.parents, (
        f"this suite must run under {PRIVATE_DATA} (pytest.ini --basetemp),"
        f" got {resolved}"
    )
    assert PRODUCTION_DIR not in str(resolved), f"refusing a production path: {resolved}"
    return resolved


@pytest.fixture()
def work(sandbox: Path) -> Path:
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
# payloads and reads
# ---------------------------------------------------------------------------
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
        "origin": dict(ORIGIN),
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
        "origin": dict(ORIGIN),
    }
    payload.update(overrides)
    return payload


def _seed_tags(connection, *tag_ids: str) -> None:
    for index, tag_id in enumerate(tag_ids):
        connection.execute(
            "INSERT INTO tags (tag_id, name, sort_order, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (tag_id, f"標籤{index}", index, STAMP, STAMP),
        )
    connection.commit()


def _create(connection, **overrides) -> int:
    return write.create_transaction(connection, _transaction(**overrides), now=NOW).ids[0]


def _create_transfer(connection, **overrides) -> tuple[int, int]:
    result = write.create_transfer(connection, _transfer(**overrides), now=NOW)
    assert len(result.ids) == 2
    return result.ids[0], result.ids[1]


def _scalar(connection, sql: str, params: tuple = ()) -> int:
    return int(connection.execute(sql, params).fetchone()[0])


def _counts(connection) -> dict[str, int]:
    return {table: _scalar(connection, f"SELECT COUNT(*) FROM {table}") for table in TABLES}


def _row_or_none(connection, transaction_id: int) -> dict | None:
    row = connection.execute(
        f"SELECT {', '.join(write.TRANSACTION_COLUMNS)} FROM transactions WHERE id = ?",
        (transaction_id,),
    ).fetchone()
    if row is None:
        return None
    return dict(zip(write.TRANSACTION_COLUMNS, row))


def _row(connection, transaction_id: int) -> dict:
    row = _row_or_none(connection, transaction_id)
    assert row is not None, f"transaction {transaction_id} not found"
    return row


def _history(connection, transaction_id: int) -> list[dict]:
    columns = ("action", "actor", "request_id", "before_json", "after_json", "changed_fields", "created_at")
    rows = connection.execute(
        f"SELECT {', '.join(columns)} FROM transaction_history"
        " WHERE transaction_id = ? ORDER BY id",
        (transaction_id,),
    ).fetchall()
    return [dict(zip(columns, row)) for row in rows]


def _trash(connection, transaction_id: int) -> dict | None:
    row = connection.execute(
        f"SELECT {', '.join(write.TRASH_COLUMNS)} FROM transactions_trash WHERE id = ?",
        (transaction_id,),
    ).fetchone()
    if row is None:
        return None
    return dict(zip(write.TRASH_COLUMNS, row))


def _tags(connection, transaction_id: int) -> list[str]:
    return [
        str(row[0])
        for row in connection.execute(
            "SELECT tag_id FROM transaction_tags WHERE transaction_id = ? ORDER BY tag_id",
            (transaction_id,),
        )
    ]


def _raw_events(connection, event_type: str) -> list[dict]:
    rows = connection.execute(
        "SELECT event_type, source, idempotency_key, payload_json, status, received_at"
        " FROM raw_events WHERE event_type = ? ORDER BY id",
        (event_type,),
    ).fetchall()
    return [
        {
            "event_type": row[0],
            "source": row[1],
            "idempotency_key": row[2],
            "payload": json.loads(row[3]),
            "status": row[4],
            "received_at": row[5],
        }
        for row in rows
    ]


# ---------------------------------------------------------------------------
# schema parity: the explicit column list is the table's column list
# ---------------------------------------------------------------------------
def test_transaction_columns_match_the_migrated_schema(db_path: Path):
    with _open(db_path) as connection:
        actual = tuple(
            str(row[1])
            for row in connection.execute("PRAGMA table_info(transactions)")
        )
    assert write.TRANSACTION_COLUMNS == actual


# ---------------------------------------------------------------------------
# update_transaction: version, stamps, history
# ---------------------------------------------------------------------------
def test_update_bumps_version_and_updated_at_and_writes_one_history_row(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection, tag_ids=[])
        history_before = len(_history(connection, tx_id))
        raw_before = _counts(connection)["raw_events"]

        result = write.update_transaction(
            connection,
            tx_id,
            {"expected_version": 1, "patch": {"note": "改備註"}},
            now=NOW,
            origin=ORIGIN,
        )

        assert result.ids == (tx_id,)
        assert result.version == 2
        assert "note" in result.changed_fields
        assert "version" in result.changed_fields

        row = _row(connection, tx_id)
        assert row["version"] == 2
        assert row["note"] == "改備註"
        # §9.3: even a note-only change bumps updated_at.
        assert row["updated_at"] == STAMP
        assert row["created_at"] == STAMP
        # The amount was not part of the patch and is byte-identical.
        assert row["amount_minor"] == 12000
        assert row["signed_amount_minor"] == -12000

        history = _history(connection, tx_id)
        assert len(history) == history_before + 1
        update_row = history[-1]
        assert update_row["action"] == "update"
        assert update_row["actor"] == "web:fixture@example.test"
        assert update_row["request_id"] == "req-c1c"
        assert update_row["created_at"] == STAMP
        before = json.loads(update_row["before_json"])
        after = json.loads(update_row["after_json"])
        assert before["note"] is None and after["note"] == "改備註"
        assert before["version"] == 1 and after["version"] == 2
        assert sorted(json.loads(update_row["changed_fields"])) == ["note", "version"]

        events = _raw_events(connection, "finance_transaction_update")
        assert len(events) == 1
        assert events[0]["source"] == "web"
        assert events[0]["status"] == "ok"
        assert events[0]["payload"]["operation"] == "update_transaction"
        assert events[0]["payload"]["expected_version"] == 1
        assert isinstance(events[0]["payload"]["patch"]["note"], str)
        assert _counts(connection)["raw_events"] == raw_before + 1


def test_update_rewrites_the_amount_as_exact_minor(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)

        write.update_transaction(
            connection,
            tx_id,
            {"expected_version": 1, "patch": {"amount": "351342.41"}},
            now=NOW,
        )

        row = _row(connection, tx_id)
        assert row["amount_minor"] == 35134241
        assert row["signed_amount_minor"] == -35134241
        assert Decimal(str(row["amount"])) == Decimal("351342.41")
        assert Decimal(str(row["signed_amount"])) == Decimal("-351342.41")


def test_update_can_switch_expense_to_income_and_flips_the_sign(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)

        write.update_transaction(
            connection,
            tx_id,
            {"expected_version": 1, "patch": {"type": "income", "category_key": "income"}},
            now=NOW,
        )

        row = _row(connection, tx_id)
        assert row["transaction_type"] == "income"
        assert row["category_key"] == "income"
        assert row["amount_minor"] == 12000
        assert row["signed_amount_minor"] == 12000


def test_update_refuses_to_turn_a_row_into_a_transfer(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.update_transaction(
                connection,
                tx_id,
                {"expected_version": 1, "patch": {"type": "transfer"}},
                now=NOW,
            )

        assert caught.value.code == VALIDATION_ERROR
        assert set(caught.value.details or {}) == {"type"}
        assert _counts(connection) == before
        assert connection.in_transaction is False


def test_update_replaces_tags_and_records_the_change(db_path: Path):
    with _open(db_path) as connection:
        _seed_tags(connection, "tag_food", "tag_work")
        tx_id = _create(connection, tag_ids=["tag_food"])

        write.update_transaction(
            connection,
            tx_id,
            {"expected_version": 1, "patch": {"tag_ids": ["tag_work"]}},
            now=NOW,
        )

        assert _tags(connection, tx_id) == ["tag_work"]
        changed = json.loads(_history(connection, tx_id)[-1]["changed_fields"])
        assert "tag_ids" in changed


@pytest.mark.parametrize("patch", [{"created_at": STAMP}, {"version": 2}, {"idempotency_key": "x"}])
def test_update_refuses_server_decided_patch_fields(db_path: Path, patch):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.update_transaction(connection, tx_id, {"expected_version": 1, "patch": patch}, now=NOW)

        assert caught.value.code == VALIDATION_ERROR
        assert set(caught.value.details or {}) == set(patch)
        assert _counts(connection) == before
        assert connection.in_transaction is False


@pytest.mark.parametrize(
    "patch",
    [
        {"note": "ok", "raw_event_id": 1},
        {"note": "ok", "occurred_at": "2026-11-03T12:30:00+08:00", "source": "web"},
        {"fee": {"amount": "10"}},
        {},
    ],
)
def test_update_refuses_unsupported_or_empty_patches(db_path: Path, patch):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.update_transaction(connection, tx_id, {"expected_version": 1, "patch": patch}, now=NOW)

        assert caught.value.code == VALIDATION_ERROR
        assert _counts(connection) == before


def test_update_refuses_an_unknown_account_without_writing(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.update_transaction(
                connection, tx_id, {"expected_version": 1, "patch": {"account_key": "NoSuch"}}, now=NOW
            )

        assert caught.value.code == UNKNOWN_ACCOUNT
        assert _counts(connection) == before
        assert connection.in_transaction is False


def test_update_refuses_a_category_of_the_wrong_kind(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        with pytest.raises(WriteError) as caught:
            write.update_transaction(
                connection, tx_id, {"expected_version": 1, "patch": {"category_key": "income"}}, now=NOW
            )
        assert caught.value.code == CATEGORY_KIND_MISMATCH
        assert caught.value.api_code == CATEGORY_KIND_MISMATCH


# ---------------------------------------------------------------------------
# optimistic lock (§7.3.3)
# ---------------------------------------------------------------------------
def test_version_conflict_returns_the_latest_row_not_the_request(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        write.update_transaction(
            connection, tx_id, {"expected_version": 1, "patch": {"note": "第一次"}}, now=NOW
        )
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.update_transaction(
                connection,
                tx_id,
                {"expected_version": 1, "patch": {"amount": "999", "note": "請求值"}},
                now=NOW,
            )

        error = caught.value
        assert error.code == VERSION_CONFLICT
        assert error.api_code == VERSION_CONFLICT
        # The latest stored row, never the values the caller asked for.
        assert error.current is not None
        assert error.current["id"] == tx_id
        assert error.current["version"] == 2
        assert error.current["note"] == "第一次"
        assert error.current["amount"] == "120.0"
        assert error.current["amount_minor"] == 12000
        assert error.current["updated_at"] == STAMP
        assert error.current["tag_ids"] == []

        assert _counts(connection) == before
        row = _row(connection, tx_id)
        assert (row["version"], row["note"], row["amount_minor"]) == (2, "第一次", 12000)
        # A refused PATCH never opens a write transaction.
        assert connection.in_transaction is False


@pytest.mark.parametrize("value", [None, 0, -1, "1", 1.0, True])
def test_expected_version_must_be_a_positive_integer(db_path: Path, value):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.update_transaction(connection, tx_id, {"expected_version": value, "patch": {"note": "x"}}, now=NOW)

        assert caught.value.code == VALIDATION_ERROR
        assert set(caught.value.details or {}) == {"expected_version"}
        assert _counts(connection) == before


def test_update_of_a_missing_transaction_is_not_found(db_path: Path):
    with _open(db_path) as connection:
        with pytest.raises(WriteError) as caught:
            write.update_transaction(connection, 999999, {"expected_version": 1, "patch": {"note": "x"}}, now=NOW)
        assert caught.value.code == NOT_FOUND
        assert caught.value.api_code == NOT_FOUND
        assert connection.in_transaction is False


# ---------------------------------------------------------------------------
# transfers: both legs or nothing (§7.3.6)
# ---------------------------------------------------------------------------
def test_transfer_update_moves_both_legs_and_both_versions(db_path: Path):
    with _open(db_path) as connection:
        out_id, in_id = _create_transfer(connection)

        result = write.update_transaction(
            connection,
            out_id,
            {"expected_version": 1, "patch": {"amount_out": "600"}},
            now=NOW,
            origin=ORIGIN,
        )

        assert result.ids == (out_id, in_id)
        assert result.version == 2
        out_row, in_row = _row(connection, out_id), _row(connection, in_id)
        assert out_row["version"] == in_row["version"] == 2
        assert out_row["updated_at"] == in_row["updated_at"] == STAMP
        assert out_row["amount_minor"] == in_row["amount_minor"] == 60000
        assert out_row["signed_amount_minor"] == -60000
        assert in_row["signed_amount_minor"] == 60000
        # One history row per leg, both action=update.
        assert [item["action"] for item in _history(connection, out_id)][-1] == "update"
        assert [item["action"] for item in _history(connection, in_id)][-1] == "update"

        # The note-only path keeps both amounts untouched.
        write.update_transaction(
            connection, in_id, {"expected_version": 2, "patch": {"note": "兩腿備註"}}, now=NOW
        )
        out_row, in_row = _row(connection, out_id), _row(connection, in_id)
        assert out_row["note"] == in_row["note"] == "兩腿備註"
        assert out_row["version"] == in_row["version"] == 3
        assert out_row["amount_minor"] == 60000


def test_transfer_update_requires_both_legs_at_the_expected_version(db_path: Path):
    with _open(db_path) as connection:
        out_id, in_id = _create_transfer(connection)
        # Move the in leg to version 2 behind the client's back.
        connection.execute("UPDATE transactions SET version = 2 WHERE id = ?", (in_id,))
        connection.commit()
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.update_transaction(
                connection, out_id, {"expected_version": 1, "patch": {"note": "x"}}, now=NOW
            )

        assert caught.value.code == VERSION_CONFLICT
        assert caught.value.current["id"] == out_id
        assert _counts(connection) == before
        assert _row(connection, out_id)["note"] == "測試轉帳"


def test_transfer_update_refuses_a_single_leg_group(db_path: Path):
    with _open(db_path) as connection:
        out_id, in_id = _create_transfer(connection)
        connection.execute("DELETE FROM transactions WHERE id = ?", (in_id,))
        connection.commit()
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.update_transaction(
                connection, out_id, {"expected_version": 1, "patch": {"note": "只改一腿"}}, now=NOW
            )

        assert caught.value.code == VALIDATION_ERROR
        assert "兩腿" in str(caught.value)
        assert _counts(connection) == before
        assert _row(connection, out_id)["note"] == "測試轉帳"


def test_transfer_update_refuses_a_row_shaped_patch(db_path: Path):
    with _open(db_path) as connection:
        out_id, _ = _create_transfer(connection)
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.update_transaction(
                connection,
                out_id,
                {"expected_version": 1, "patch": {"account_key": "TestOther"}},
                now=NOW,
            )

        assert caught.value.code == VALIDATION_ERROR
        assert "account_key" in (caught.value.details or {})
        assert _counts(connection) == before


def test_transfer_update_refuses_the_same_account_on_both_legs(db_path: Path):
    with _open(db_path) as connection:
        out_id, _ = _create_transfer(connection)
        with pytest.raises(WriteError) as caught:
            write.update_transaction(
                connection,
                out_id,
                {"expected_version": 1, "patch": {"to_account_key": "TestBankA"}},
                now=NOW,
            )
        assert caught.value.code == TRANSFER_SAME_ACCOUNT


def test_credit_card_payment_update_keeps_the_card_target(db_path: Path):
    with _open(db_path) as connection:
        out_id, _ = _create_transfer(
            connection, idempotency_key=TRANSFER_KEY + "-card", type="credit_card_payment", to_account_key="TestCard"
        )
        with pytest.raises(WriteError) as caught:
            write.update_transaction(
                connection,
                out_id,
                {"expected_version": 1, "patch": {"to_account_key": "TestOther"}},
                now=NOW,
            )
        assert caught.value.code == CARD_PAYMENT_TARGET_NOT_CARD


# ---------------------------------------------------------------------------
# delete_transaction → trash (§7.3.4, §9.3)
# ---------------------------------------------------------------------------
def test_delete_serializes_the_whole_row_into_trash(db_path: Path):
    with _open(db_path) as connection:
        _seed_tags(connection, "tag_food")
        tx_id = _create(connection, tag_ids=["tag_food"])
        row_before = _row(connection, tx_id)

        result = write.delete_transaction(
            connection, tx_id, expected_version=1, reason="記錯了", now=NOW, origin=ORIGIN
        )

        assert result.ids == (tx_id,)
        assert result.deleted_at == STAMP
        assert result.purge_after == "2026-12-12T09:30:15+08:00"

        trash = _trash(connection, tx_id)
        assert trash is not None
        assert trash["id"] == tx_id
        assert trash["idempotency_key"] == KEY
        assert trash["date"] == "2026-11-03"
        assert trash["account_key"] == "TestWallet"
        assert trash["deleted_at"] == STAMP
        assert trash["deleted_by"] == "web:fixture@example.test"
        assert trash["delete_reason"] == "記錯了"
        assert trash["purge_after"] == "2026-12-12T09:30:15+08:00"

        record = json.loads(trash["row_json"])
        # §7.3.4: the whole row, tags included, under its original id.
        assert record["id"] == tx_id
        assert record["amount"] == "120.0"
        assert record["amount_minor"] == 12000
        assert record["tag_ids"] == ["tag_food"]
        assert record["idempotency_key"] == KEY
        assert record["version"] == 1
        # §9.3: the trash copy carries the deletion's now() in updated_at.
        assert record["updated_at"] == STAMP
        assert record["created_at"] == row_before["created_at"]

        assert _row_or_none(connection, tx_id) is None
        assert _tags(connection, tx_id) == []

        history = _history(connection, tx_id)
        assert history[-1]["action"] == "delete"
        assert json.loads(history[-1]["after_json"])["updated_at"] == STAMP

        events = _raw_events(connection, "finance_transaction_delete")
        assert len(events) == 1
        assert events[0]["payload"]["purge_after"] == "2026-12-12T09:30:15+08:00"
        assert events[0]["payload"]["deleted"][0]["trash"]["id"] == tx_id


def test_purge_after_is_exactly_thirty_days_after_deleted_at(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        result = write.delete_transaction(connection, tx_id, expected_version=1, now=NOW)
        deleted_at = datetime.fromisoformat(result.deleted_at)
        purge_after = datetime.fromisoformat(result.purge_after)
        assert purge_after - deleted_at == timedelta(days=30)
        assert write.TRASH_RETENTION_DAYS == 30

        # A second fixed clock keeps the arithmetic independent of the system time.
        other = _create(connection, idempotency_key=KEY + "-b")
        later = write.delete_transaction(connection, other, expected_version=1, now=LATER)
        assert datetime.fromisoformat(later.purge_after) - datetime.fromisoformat(
            later.deleted_at
        ) == timedelta(days=30)
        assert later.purge_after == "2026-12-13T18:05:00+08:00"


def test_delete_removes_only_the_target_row(db_path: Path):
    with _open(db_path) as connection:
        first = _create(connection)
        second = _create(connection, idempotency_key=KEY + "-b")
        before = _counts(connection)

        write.delete_transaction(connection, first, expected_version=1, now=NOW)

        after = _counts(connection)
        assert after["transactions"] == before["transactions"] - 1
        assert after["transactions_trash"] == before["transactions_trash"] + 1
        assert after["transaction_history"] == before["transaction_history"] + 1
        assert after["raw_events"] == before["raw_events"] + 1
        assert _row_or_none(connection, second) is not None


def test_delete_version_conflict_writes_nothing(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        write.update_transaction(connection, tx_id, {"expected_version": 1, "patch": {"note": "改"}}, now=NOW)
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.delete_transaction(connection, tx_id, expected_version=1, now=NOW)

        assert caught.value.code == VERSION_CONFLICT
        assert caught.value.current["version"] == 2
        assert caught.value.current["note"] == "改"
        assert _counts(connection) == before
        assert _trash(connection, tx_id) is None
        assert connection.in_transaction is False


def test_delete_of_a_transfer_takes_both_legs(db_path: Path):
    with _open(db_path) as connection:
        out_id, in_id = _create_transfer(connection)

        result = write.delete_transaction(connection, in_id, expected_version=1, now=NOW)

        assert set(result.ids) == {out_id, in_id}
        assert _row_or_none(connection, out_id) is None
        assert _row_or_none(connection, in_id) is None
        assert _trash(connection, out_id) is not None
        assert _trash(connection, in_id) is not None
        # Both legs share one purge deadline and one group id.
        assert _trash(connection, out_id)["purge_after"] == _trash(connection, in_id)["purge_after"]
        assert _trash(connection, out_id)["transfer_group_id"] == TRANSFER_KEY


def test_delete_refuses_a_half_transfer_group(db_path: Path):
    with _open(db_path) as connection:
        out_id, in_id = _create_transfer(connection)
        connection.execute("DELETE FROM transactions WHERE id = ?", (in_id,))
        connection.commit()
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.delete_transaction(connection, out_id, expected_version=1, now=NOW)

        assert caught.value.code == VALIDATION_ERROR
        assert "兩腿" in str(caught.value)
        assert _counts(connection) == before
        assert _trash(connection, out_id) is None


def test_delete_of_a_missing_transaction_is_not_found(db_path: Path):
    with _open(db_path) as connection:
        with pytest.raises(WriteError) as caught:
            write.delete_transaction(connection, 999999, expected_version=1, now=NOW)
        assert caught.value.code == NOT_FOUND


@pytest.mark.parametrize("value", [None, 0, "1", True])
def test_delete_requires_a_positive_expected_version(db_path: Path, value):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        with pytest.raises(WriteError) as caught:
            write.delete_transaction(connection, tx_id, expected_version=value, now=NOW)
        assert caught.value.code == VALIDATION_ERROR
        assert set(caught.value.details or {}) == {"expected_version"}


def test_delete_without_expected_version_is_a_type_error(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        with pytest.raises(TypeError):
            write.delete_transaction(connection, tx_id, now=NOW)  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# restore_transaction (§7.3.4, §9.3)
# ---------------------------------------------------------------------------
def test_restore_puts_the_original_id_back_with_version_plus_one(db_path: Path):
    with _open(db_path) as connection:
        _seed_tags(connection, "tag_food")
        tx_id = _create(connection, amount="0.07", tag_ids=["tag_food"])
        row_before = _row(connection, tx_id)
        write.delete_transaction(connection, tx_id, expected_version=1, now=NOW)

        result = write.restore_transaction(connection, tx_id, now=LATER, origin=ORIGIN)

        assert result.ids == (tx_id,)
        assert result.version == 2
        row = _row(connection, tx_id)
        assert row["id"] == tx_id
        assert row["version"] == 2
        assert row["updated_at"] == LATER_STAMP
        # created_at is the first-write stamp and never moves.
        assert row["created_at"] == row_before["created_at"]
        # The stored REAL round-trips through row_json without a loss.
        assert row["amount_minor"] == 7
        assert row["signed_amount_minor"] == -7
        assert Decimal(str(row["amount"])) == Decimal("0.07")
        assert _tags(connection, tx_id) == ["tag_food"]
        assert _trash(connection, tx_id) is None

        history = _history(connection, tx_id)
        assert [item["action"] for item in history] == ["create", "delete", "restore"]
        assert history[-1]["created_at"] == LATER_STAMP
        assert json.loads(history[-1]["before_json"])["version"] == 1
        assert json.loads(history[-1]["after_json"])["version"] == 2

        events = _raw_events(connection, "finance_transaction_restore")
        assert len(events) == 1
        assert events[0]["payload"]["restored"][0]["version"] == 2


def test_a_stale_version_cannot_overwrite_a_restored_row(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        write.update_transaction(connection, tx_id, {"expected_version": 1, "patch": {"note": "v2"}}, now=NOW)
        write.delete_transaction(connection, tx_id, expected_version=2, now=NOW)
        restored = write.restore_transaction(connection, tx_id, now=LATER)
        assert restored.version == 3
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.update_transaction(
                connection, tx_id, {"expected_version": 2, "patch": {"note": "舊客戶端"}}, now=LATER
            )

        assert caught.value.code == VERSION_CONFLICT
        assert caught.value.current["version"] == 3
        assert caught.value.current["note"] == "v2"
        assert _counts(connection) == before
        assert _row(connection, tx_id)["note"] == "v2"


def test_restore_conflict_when_the_id_is_occupied(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        write.delete_transaction(connection, tx_id, expected_version=1, now=NOW)
        trash_before = _trash(connection, tx_id)
        # A new row takes the original id (raw SQL: only the schema can do this).
        connection.execute(
            "INSERT INTO transactions (id, idempotency_key, timestamp, date, time,"
            " transaction_type, account_key, amount, signed_amount, currency, category_key,"
            " source, status, data_quality, created_at, updated_at, amount_minor,"
            " signed_amount_minor, version)"
            " VALUES (?, 'manual-occupant', '2026-11-11T10:00:00+08:00', '2026-11-11',"
            " '10:00:00', 'expense', 'TestWallet', 55, -55, 'TWD', 'food', 'web',"
            " 'confirmed', 'user_entered', ?, ?, 5500, -5500, 1)",
            (tx_id, STAMP, STAMP),
        )
        connection.commit()
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.restore_transaction(connection, tx_id, now=LATER)

        assert caught.value.code == RESTORE_CONFLICT
        assert caught.value.api_code == RESTORE_CONFLICT
        assert caught.value.current is not None
        assert caught.value.current["id"] == tx_id
        assert caught.value.current["idempotency_key"] == "manual-occupant"
        # The occupant is untouched and the trash row is still restorable.
        assert _row(connection, tx_id)["idempotency_key"] == "manual-occupant"
        assert _row(connection, tx_id)["amount_minor"] == 5500
        assert _trash(connection, tx_id) == trash_before
        assert _counts(connection) == before


def test_restore_conflict_when_the_key_is_occupied(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        write.delete_transaction(connection, tx_id, expected_version=1, now=NOW)
        occupant = _create(connection)  # same idempotency_key, new id
        assert occupant != tx_id
        occupant_before = _row(connection, occupant)
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.restore_transaction(connection, tx_id, now=LATER)

        assert caught.value.code == RESTORE_CONFLICT
        assert caught.value.current["id"] == occupant
        assert _row(connection, occupant) == occupant_before
        assert _trash(connection, tx_id) is not None
        assert _counts(connection) == before


def test_restore_of_a_missing_trash_row_is_not_found(db_path: Path):
    with _open(db_path) as connection:
        with pytest.raises(WriteError) as caught:
            write.restore_transaction(connection, 999999, now=NOW)
        assert caught.value.code == NOT_FOUND


def test_restore_is_not_repeatable_after_it_succeeds(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        write.delete_transaction(connection, tx_id, expected_version=1, now=NOW)
        write.restore_transaction(connection, tx_id, now=LATER)
        with pytest.raises(WriteError) as caught:
            write.restore_transaction(connection, tx_id, now=LATER)
        assert caught.value.code == NOT_FOUND


def test_restore_of_a_transfer_restores_both_legs(db_path: Path):
    with _open(db_path) as connection:
        out_id, in_id = _create_transfer(connection)
        write.delete_transaction(connection, out_id, expected_version=1, now=NOW)

        result = write.restore_transaction(connection, in_id, now=LATER)

        assert set(result.ids) == {out_id, in_id}
        assert result.version == 2
        assert _row(connection, out_id)["version"] == 2
        assert _row(connection, in_id)["version"] == 2
        assert _row(connection, out_id)["signed_amount_minor"] == -50000
        assert _row(connection, in_id)["signed_amount_minor"] == 50000
        assert _trash(connection, out_id) is None
        assert _trash(connection, in_id) is None


def test_restore_conflict_on_one_leg_leaves_both_legs_in_the_trash(db_path: Path):
    with _open(db_path) as connection:
        out_id, in_id = _create_transfer(connection)
        write.delete_transaction(connection, out_id, expected_version=1, now=NOW)
        # Occupy the in leg's key without touching the out leg.
        _create(connection, idempotency_key=TRANSFER_KEY + "#in")
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.restore_transaction(connection, out_id, now=LATER)

        assert caught.value.code == RESTORE_CONFLICT
        assert _trash(connection, out_id) is not None
        assert _trash(connection, in_id) is not None
        assert _row_or_none(connection, out_id) is None
        assert _counts(connection) == before


# ---------------------------------------------------------------------------
# bulk_update / bulk_delete (§7.3.7)
# ---------------------------------------------------------------------------
def test_bulk_update_applies_every_allowed_field(db_path: Path):
    with _open(db_path) as connection:
        _seed_tags(connection, "tag_food", "tag_work")
        first = _create(connection, tag_ids=["tag_food"])
        second = _create(connection, idempotency_key=KEY + "-b", tag_ids=["tag_food"])
        connection.execute(
            "INSERT INTO projects (project_id, name, start_date, end_date, status,"
            " count_in_monthly_budget, created_at, updated_at)"
            " VALUES ('proj-1','測試專案','2026-01-01','2026-12-31','active',1,?,?)",
            (STAMP, STAMP),
        )
        connection.commit()

        result = write.bulk_update(
            connection,
            [first, second],
            {
                "category_key": "transport",
                "account_key": "TestBankA",
                "tag_ids_add": ["tag_work"],
                "tag_ids_remove": ["tag_food"],
                "project_id": "proj-1",
            },
            now=NOW,
            origin=ORIGIN,
        )

        assert result.action == "update"
        assert result.affected == 2
        assert set(result.ids) == {first, second}
        for tx_id in (first, second):
            row = _row(connection, tx_id)
            assert row["category_key"] == "transport"
            assert row["account_key"] == "TestBankA"
            assert row["project_id"] == "proj-1"
            assert row["version"] == 2
            assert row["updated_at"] == STAMP
            assert _tags(connection, tx_id) == ["tag_work"]
            assert _history(connection, tx_id)[-1]["action"] == "update"
        assert len(_raw_events(connection, "finance_transaction_update")) == 1


@pytest.mark.parametrize(
    "patch",
    [
        {"amount": "1"},
        {"note": "x"},
        {"occurred_at": "2026-11-03T12:30:00+08:00"},
        {"category_key": "food", "type": "income"},
        {},
    ],
)
def test_bulk_update_rejects_anything_outside_the_allowed_fields(db_path: Path, patch):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.bulk_update(connection, [tx_id], patch, now=NOW)

        assert caught.value.code == VALIDATION_ERROR
        for key in set(patch) - {"category_key"}:
            assert key in (caught.value.details or {})
        assert _counts(connection) == before
        assert connection.in_transaction is False


def test_bulk_update_refuses_more_than_500_ids(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        before = _counts(connection)
        ids = list(range(10_000, 10_501))  # 501 distinct, none of them exist

        with pytest.raises(WriteError) as caught:
            write.bulk_update(connection, ids, {"category_key": "food"}, now=NOW)

        assert caught.value.code == VALIDATION_ERROR
        assert set(caught.value.details or {}) == {"ids"}
        assert _counts(connection) == before
        # Exactly 500 ids passes the limit check (and then fails on NOT_FOUND).
        with pytest.raises(WriteError) as caught:
            write.bulk_update(connection, ids[:500], {"category_key": "food"}, now=NOW)
        assert caught.value.code == NOT_FOUND
        assert write.BULK_LIMIT == 500


def test_bulk_update_refuses_a_missing_id_before_writing(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.bulk_update(connection, [tx_id, 999999], {"category_key": "transport"}, now=NOW)

        assert caught.value.code == NOT_FOUND
        assert caught.value.details == {"ids": ["999999"]}
        assert _counts(connection) == before
        assert _row(connection, tx_id)["category_key"] == "food"


def test_bulk_update_rolls_back_every_row_when_one_row_fails(db_path: Path):
    with _open(db_path) as connection:
        first = _create(connection)
        second = _create(connection, idempotency_key=KEY + "-b")
        third = _create(connection, idempotency_key=KEY + "-c")
        before = _counts(connection)
        versions_before = {
            tx_id: _row(connection, tx_id)["version"] for tx_id in (first, second, third)
        }
        _seed_tags(connection, "tag_work")
        # SQLite forbids bound parameters inside a trigger body; the id is an
        # int chosen by this test, so a literal is safe here.
        connection.execute(
            "CREATE TRIGGER synthetic_bulk_update_failure"
            " BEFORE UPDATE ON transactions"
            f" WHEN NEW.id = {int(second)}"
            " BEGIN SELECT RAISE(ABORT, 'synthetic bulk failure'); END"
        )
        connection.commit()
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.bulk_update(
                connection,
                [first, second, third],
                {"category_key": "transport", "tag_ids_add": ["tag_work"]},
                now=NOW,
            )

        assert caught.value.code == VALIDATION_ERROR  # sqlite3.IntegrityError, mapped
        assert _counts(connection) == before
        for tx_id in (first, second, third):
            row = _row(connection, tx_id)
            assert row["category_key"] == "food"
            assert row["version"] == versions_before[tx_id]
            assert _tags(connection, tx_id) == []
        assert connection.in_transaction is False


def test_bulk_update_refuses_a_transfer_leg(db_path: Path):
    with _open(db_path) as connection:
        out_id, _ = _create_transfer(connection)
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.bulk_update(connection, [out_id], {"category_key": "food"}, now=NOW)

        assert caught.value.code == VALIDATION_ERROR
        assert _counts(connection) == before


def test_bulk_delete_trashes_every_row_in_one_transaction(db_path: Path):
    with _open(db_path) as connection:
        first = _create(connection)
        second = _create(connection, idempotency_key=KEY + "-b")
        keep = _create(connection, idempotency_key=KEY + "-keep")

        result = write.bulk_delete(connection, [first, second], reason="批次", now=NOW, origin=ORIGIN)

        assert result.action == "delete"
        assert result.affected == 2
        assert set(result.ids) == {first, second}
        assert _row_or_none(connection, first) is None
        assert _row_or_none(connection, second) is None
        assert _row_or_none(connection, keep) is not None
        assert _trash(connection, first)["delete_reason"] == "批次"
        assert _trash(connection, second)["deleted_by"] == "web:fixture@example.test"
        assert len(_raw_events(connection, "finance_transaction_delete")) == 1


def test_bulk_delete_rolls_back_every_row_when_one_row_fails(db_path: Path):
    with _open(db_path) as connection:
        first = _create(connection)
        second = _create(connection, idempotency_key=KEY + "-b")
        third = _create(connection, idempotency_key=KEY + "-c")
        connection.execute(
            "CREATE TRIGGER synthetic_bulk_delete_failure"
            " BEFORE DELETE ON transactions"
            f" WHEN OLD.id = {int(second)}"
            " BEGIN SELECT RAISE(ABORT, 'synthetic bulk delete failure'); END"
        )
        connection.commit()
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.bulk_delete(connection, [first, second, third], now=NOW)

        assert caught.value.code == VALIDATION_ERROR
        assert _counts(connection) == before
        for tx_id in (first, second, third):
            assert _row_or_none(connection, tx_id) is not None
            assert _trash(connection, tx_id) is None
        assert connection.in_transaction is False


def test_bulk_delete_takes_a_whole_transfer_group(db_path: Path):
    with _open(db_path) as connection:
        out_id, in_id = _create_transfer(connection)
        single = _create(connection)

        result = write.bulk_delete(connection, [out_id, single], now=NOW)

        assert set(result.ids) == {out_id, in_id, single}
        assert result.affected == 3
        assert _row_or_none(connection, out_id) is None
        assert _row_or_none(connection, in_id) is None
        assert _trash(connection, out_id) is not None
        assert _trash(connection, in_id) is not None


def test_bulk_delete_refuses_an_empty_or_missing_list(db_path: Path):
    with _open(db_path) as connection:
        with pytest.raises(WriteError) as caught:
            write.bulk_delete(connection, [], now=NOW)
        assert caught.value.code == VALIDATION_ERROR
        assert set(caught.value.details or {}) == {"ids"}

        with pytest.raises(WriteError) as caught:
            write.bulk_delete(connection, [999999], now=NOW)
        assert caught.value.code == NOT_FOUND


# ---------------------------------------------------------------------------
# invariants (§8.3): a write never lands on an unsupported database
# ---------------------------------------------------------------------------
def test_update_refuses_an_already_unsupported_database(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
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
        before = _counts(connection)

        with pytest.raises(WriteError) as caught:
            write.update_transaction(connection, tx_id, {"expected_version": 1, "patch": {"note": "x"}}, now=NOW)

        assert caught.value.code == INVARIANT_VIOLATION
        assert caught.value.api_code == VALIDATION_ERROR
        assert "I2" in (caught.value.details or {}).get("rule", [])
        assert (caught.value.details or {}).get("ids") == [str(tx_id)]
        assert _counts(connection) == before
        assert _row(connection, tx_id)["note"] is None


def test_delete_and_restore_refuse_an_already_unsupported_database(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        write.delete_transaction(connection, tx_id, expected_version=1, now=NOW)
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

        with pytest.raises(WriteError) as caught:
            write.restore_transaction(connection, tx_id, now=LATER)
        assert caught.value.code == INVARIANT_VIOLATION
        assert _row_or_none(connection, tx_id) is None
        assert _trash(connection, tx_id) is not None


# ---------------------------------------------------------------------------
# amounts and precision on the update path
# ---------------------------------------------------------------------------
def test_update_refuses_an_inexact_amount(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        before = _counts(connection)
        with pytest.raises(WriteError) as caught:
            write.update_transaction(
                connection, tx_id, {"expected_version": 1, "patch": {"amount": "120.005"}}, now=NOW
            )
        assert caught.value.code == AMOUNT_PRECISION
        assert _counts(connection) == before


def test_update_refuses_a_float_amount(db_path: Path):
    with _open(db_path) as connection:
        tx_id = _create(connection)
        with pytest.raises(WriteError) as caught:
            write.update_transaction(
                connection, tx_id, {"expected_version": 1, "patch": {"amount": 120.0}}, now=NOW
            )
        assert caught.value.code == VALIDATION_ERROR
        assert set(caught.value.details or {}) == {"amount"}


# ---------------------------------------------------------------------------
# the production boundary
# ---------------------------------------------------------------------------
def test_lifecycle_database_lives_outside_production(db_path: Path):
    resolved = Path(os.path.realpath(db_path))
    assert PRIVATE_DATA in resolved.parents
    assert not str(resolved).startswith(str(Path(os.path.realpath(PRODUCTION_DIR))) + os.sep)


def test_open_rw_still_refuses_production_even_when_allow_listed(monkeypatch):
    def _no_connect(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("sqlite3.connect must not be reached for a production path")

    monkeypatch.setattr(sqlite3, "connect", _no_connect)
    with pytest.raises(db.ProductionPathRefused) as caught:
        db.open_rw(PRODUCTION_DB, allow_roots=[PRODUCTION_DIR])
    assert caught.value.code == db.ERROR_PRODUCTION_PATH_REFUSED
