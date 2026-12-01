"""Build a synthetic v1 database for tests.

Everything here is fictional: account keys, names, merchants, notes and
amounts are made up.  No production value, merchant or account is used.

Usage:
    python tests/fixtures/make_fixture_db.py /path/to/fixture.db

The result covers every table of TECH-SPEC 附錄 A, all eight v1 transaction
types, both TWD and USDT, ``investment_settlement``, ``loan_*`` types, loan
payments, balance snapshots, raw events and account/category aliases.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:  # pragma: no cover - import convenience
    sys.path.insert(0, str(REPO_ROOT))

from finance_core import db, schema_v1  # noqa: E402

TZ = "+08:00"

ACCOUNTS = [
    # key, display, currency, account_type, is_debt, bucket
    ("TestWallet", "測試錢包", "TWD", "cash", 0, "living"),
    ("TestBankA", "測試銀行甲", "TWD", "cash", 0, "living"),
    ("TestCard", "測試信用卡", "TWD", "credit_card", 1, "living"),
    ("TestBroker", "測試證券戶", "TWD", "investment", 0, "investment"),
    ("TestCrypto", "測試加密錢包", "USDT", "investment", 0, "investment"),
    ("TestLoanPayable", "測試保單借款", "TWD", "payable", 1, "liability"),
    ("TestReceivable", "測試代墊", "TWD", "receivable", 0, "living"),
    ("TestOther", "測試其他帳戶", "TWD", "other", 0, "unknown"),
    ("TestDebtOther", "測試其他負債", "TWD", "debt", 1, "living"),
]

CATEGORIES = [
    ("food", "測試餐飲"),
    ("transport", "測試交通"),
    ("income", "測試收入"),
    ("investment", "測試投資"),
    ("loan_principal", "測試還本"),
    ("loan_interest", "測試利息"),
    ("subscription", "測試訂閱"),
    ("other", "測試其他"),
]

CATEGORY_ALIASES = [
    ("測試吃飯", "food"),
    ("測試捷運", "transport"),
    ("測試薪水", "income"),
]

ACCOUNT_ALIASES = [
    ("測試錢包暱稱", "TestWallet"),
    ("測試銀行暱稱", "TestBankA"),
]

RAW_EVENTS = [
    ("2023-05-01T08:00:00" + TZ, "fixture", "intake", "fixture-raw-1", '{"synthetic":true}', "ok"),
    ("2023-06-01T08:00:00" + TZ, "fixture", "intake", "fixture-raw-2", '{"synthetic":true}', "ok"),
    ("2023-07-01T08:00:00" + TZ, "fixture", "intake", None, '{"synthetic":true}', "error"),
]

# idempotency_key, timestamp, type, account, amount, signed, currency, category, merchant, note
TRANSACTIONS = [
    ("fixture-exp-1", "2023-05-03T08:00:00" + TZ, "expense", "TestWallet", 111.11, -111.11, "TWD", "food", "測試早餐店", "合成備註 A"),
    ("fixture-exp-2", "2023-05-04T12:30:00" + TZ, "expense", "TestCard", 222.22, -222.22, "TWD", "transport", "測試交通行", None),
    ("fixture-inc-1", "2023-05-05T09:00:00" + TZ, "income", "TestBankA", 4444.44, 4444.44, "TWD", "income", "測試公司", "合成薪資"),
    ("fixture-trf-out", "2023-05-06T10:00:00" + TZ, "transfer", "TestBankA", 500.00, -500.00, "TWD", None, None, "測試轉出"),
    ("fixture-trf-in", "2023-05-06T10:00:00" + TZ, "transfer", "TestWallet", 500.00, 500.00, "TWD", None, None, "測試轉入"),
    ("fixture-ccp-card", "2023-05-07T11:00:00" + TZ, "credit_card_payment", "TestCard", 222.22, 222.22, "TWD", None, None, "測試卡費入"),
    ("fixture-ccp-bank", "2023-05-07T11:00:00" + TZ, "credit_card_payment", "TestBankA", 222.22, -222.22, "TWD", None, None, "測試卡費出"),
    ("fixture-inv-1", "2023-05-08T14:00:00" + TZ, "investment_settlement", "TestBroker", 1234.56, 1234.56, "TWD", "investment", "測試券商", "合成投資結算"),
    ("fixture-adj-1", "2023-05-09T15:00:00" + TZ, "adjustment", "TestWallet", 3.00, -3.00, "TWD", "other", None, "測試調整"),
    ("fixture-lip-1", "2023-05-10T16:00:00" + TZ, "loan_interest_payment", "TestBankA", 88.88, -88.88, "TWD", "loan_interest", "測試貸款方", "合成利息"),
    ("fixture-lpr-1", "2023-05-10T16:05:00" + TZ, "loan_principal_repayment", "TestBankA", 999.99, -999.99, "TWD", "loan_principal", "測試貸款方", "合成還本"),
    ("fixture-usdt-1", "2023-05-11T17:00:00" + TZ, "expense", "TestCrypto", 12.345678, -12.345678, "USDT", "other", "測試鏈上商店", None),
    ("fixture-usdt-2", "2023-06-11T17:00:00" + TZ, "income", "TestCrypto", 0.000001, 0.000001, "USDT", "income", "測試鏈上收入", "合成最小單位"),
    ("fixture-exp-3", "2023-06-02T08:00:00" + TZ, "expense", "TestBankA", 123.455, -123.455, "TWD", "subscription", "測試訂閱服務", "半偶數邊界"),
    ("fixture-exp-4", "2023-06-03T08:00:00" + TZ, "expense", "TestReceivable", 0.10, -0.10, "TWD", "food", None, None),
    ("fixture-inc-2", "2023-07-01T09:00:00" + TZ, "income", "TestOther", 0.20, 0.20, "TWD", "income", "測試其他收入", None),
    ("fixture-exp-5", "2023-07-02T09:00:00" + TZ, "expense", "TestOther", 0.30, -0.30, "TWD", "other", "測試小額", "合成浮點"),
    ("fixture-exp-6", "2023-07-03T09:00:00" + TZ, "expense", "TestLoanPayable", 2500.00, -2500.00, "TWD", "other", "測試借款方", "合成負債支出"),
]

BALANCE_SNAPSHOTS = [
    ("2023-05-31", "2023-05-31T23:59:00" + TZ, "TestWallet", 388.89, "TWD", "fixture"),
    ("2023-05-31", "2023-05-31T23:59:00" + TZ, "TestBankA", 2633.35, "TWD", "fixture"),
    ("2023-06-30", "2023-06-30T23:59:00" + TZ, "TestCrypto", 12.345679, "USDT", "fixture"),
]

LOANS = [
    ("fixture-loan-1", "測試保單借款", "測試貸款方", "TestLoanPayable", 200000.0, 199000.01, 2.5),
]

LOAN_PAYMENTS = [
    # loan_key, transaction idempotency key, payment_date, account, total, interest, principal, remaining
    ("fixture-loan-1", "fixture-lpr-1", "2023-05-10", "TestBankA", 999.99, 88.88, 911.11, 198088.90),
]

META = [
    ("schema_version", "1"),
    ("source_accounts_md", "/synthetic/Accounts.md"),
    (
        "category_aliases_json",
        '{"\\u6e2c\\u8a66\\u5403\\u98ef": "food", "\\u6e2c\\u8a66\\u6377\\u904b": "transport"}',
    ),
]


def build(path: str | Path) -> dict[str, int]:
    """Create a fresh v1 fixture at *path* and return row counts."""

    target = Path(path)
    if target.exists():
        target.unlink()
    connection = db.open_new_file(target)
    try:
        schema_v1.create_v1_schema(connection)
        connection.execute("BEGIN")
        for key, display, currency, account_type, is_debt, bucket in ACCOUNTS:
            connection.execute(
                "INSERT INTO accounts (account_key, display_name, currency, account_type,"
                " is_debt, bucket, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (key, display, currency, account_type, is_debt, bucket,
                 "2023-01-01T00:00:00+08:00", "2023-01-01T00:00:00+08:00"),
            )
        for alias, account_key in ACCOUNT_ALIASES:
            connection.execute(
                "INSERT INTO account_aliases (alias, account_key, created_at) VALUES (?,?,?)",
                (alias, account_key, "2023-01-01T00:00:00+08:00"),
            )
        for key, display in CATEGORIES:
            connection.execute(
                "INSERT INTO categories (category_key, display_name, is_active, created_at, updated_at)"
                " VALUES (?,?,1,?,?)",
                (key, display, "2023-01-01T00:00:00+08:00", "2023-01-01T00:00:00+08:00"),
            )
        for received_at, source, event_type, idem, payload, status in RAW_EVENTS:
            connection.execute(
                "INSERT INTO raw_events (received_at, source, event_type, idempotency_key,"
                " payload_json, status, created_at) VALUES (?,?,?,?,?,?,?)",
                (received_at, source, event_type, idem, payload, status, received_at),
            )
        raw_ids = [row[0] for row in connection.execute("SELECT id FROM raw_events ORDER BY id")]
        for index, (idem, timestamp, tx_type, account, amount, signed, currency,
                    category, merchant, note) in enumerate(TRANSACTIONS):
            connection.execute(
                "INSERT INTO transactions (idempotency_key, timestamp, date, time,"
                " transaction_type, account_key, amount, signed_amount, currency,"
                " category_key, merchant, note, source, created_at, updated_at, raw_event_id)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    idem,
                    timestamp,
                    timestamp[:10],
                    timestamp[11:19],
                    tx_type,
                    account,
                    amount,
                    signed,
                    currency,
                    category,
                    merchant,
                    note,
                    "fixture",
                    timestamp,
                    timestamp,
                    raw_ids[index % len(raw_ids)],
                ),
            )
        for snapshot_date, snapshot_time, account, balance, currency, source in BALANCE_SNAPSHOTS:
            connection.execute(
                "INSERT INTO balance_snapshots (snapshot_date, snapshot_time, account_key,"
                " balance, currency, source, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (snapshot_date, snapshot_time, account, balance, currency, source,
                 snapshot_time, snapshot_time),
            )
        for loan_key, display, lender, account, original, current, rate in LOANS:
            connection.execute(
                "INSERT INTO loans (loan_key, display_name, lender, linked_account_key,"
                " principal_original, principal_current, annual_interest_rate, currency,"
                " status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,'TWD','active',?,?)",
                (loan_key, display, lender, account, original, current, rate,
                 "2023-01-01T00:00:00+08:00", "2023-01-01T00:00:00+08:00"),
            )
        for loan_key, tx_idem, payment_date, account, total, interest, principal, remaining in LOAN_PAYMENTS:
            tx_id = connection.execute(
                "SELECT id FROM transactions WHERE idempotency_key=?", (tx_idem,)
            ).fetchone()[0]
            connection.execute(
                "INSERT INTO loan_payments (loan_key, transaction_id, payment_date,"
                " payment_account_key, total_payment, interest_component, principal_component,"
                " principal_remaining_after, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (loan_key, tx_id, payment_date, account, total, interest, principal, remaining,
                 payment_date + "T00:00:00+08:00", payment_date + "T00:00:00+08:00"),
            )
        for key, value in META:
            connection.execute(
                "INSERT INTO meta (key, value, updated_at) VALUES (?,?,?)",
                (key, value, "2023-01-01T00:00:00+08:00"),
            )
        connection.commit()
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if integrity != "ok" or violations:
            raise RuntimeError(f"fixture is not clean: integrity={integrity} fk={violations}")
        counts = {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in list(schema_v1.V1_CREATE_ORDER)
        }
    finally:
        connection.close()
    return counts


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: make_fixture_db.py PATH", file=sys.stderr)
        return 2
    counts = build(argv[1])
    print(f"fixture written: {argv[1]} rows={counts}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv))
