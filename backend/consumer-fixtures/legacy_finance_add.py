#!/usr/bin/env python3
"""Stable CLI entry point for Hermes finance transaction intake.

Examples:
  finance_add.py "記帳 隱形眼鏡939錢包"
  finance_add.py "洗衣費$60" --account 錢包
  finance_add.py --item 隱形眼鏡 --amount 939 --account 錢包 --category 醫療
  finance_add.py "午餐120信用卡" --dry-run
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_DB = Path("/home/ubuntu/data/finance/finance.db")
TAIPEI = timezone(timedelta(hours=8))

CATEGORY_ALIASES = {
    "娛樂": "entertainment",
    "entertainment": "entertainment",
    "餐飲": "food",
    "飲食": "food",
    "吃飯": "food",
    "食物": "food",
    "food": "food",
    "收入": "income",
    "income": "income",
    "投資": "investment",
    "investment": "investment",
    "貸款利息": "loan_interest",
    "利息": "loan_interest",
    "loan_interest": "loan_interest",
    "貸款本金": "loan_principal",
    "本金": "loan_principal",
    "loan_principal": "loan_principal",
    "醫療": "medical",
    "醫藥": "medical",
    "medical": "medical",
    "其他": "other",
    "other": "other",
    "學校": "school",
    "school": "school",
    "購物": "shopping",
    "shopping": "shopping",
    "訂閱": "subscription",
    "subscription": "subscription",
    "交通": "transport",
    "transport": "transport",
}

CATEGORY_KEYWORDS: list[tuple[str, str]] = [
    (r"早餐|午餐|晚餐|宵夜|飲料|咖啡|便當|麵|飯|餐|吃|food", "food"),
    (r"捷運|公車|高鐵|火車|計程車|uber|停車|加油|交通", "transport"),
    (r"藥|診所|醫院|看診|牙醫|眼科|隱形眼鏡|保健|醫療", "medical"),
    (r"netflix|spotify|openai|訂閱|icloud|youtube|軟體", "subscription"),
    (r"遊戲|電影|唱歌|娛樂|聚會", "entertainment"),
    (r"學費|教材|課程|學校|影印", "school"),
    (r"衣服|鞋|褲|日用品|3c|購物|蝦皮|momo|pchome", "shopping"),
    (r"股票|證券|交割|投資", "investment"),
    (r"薪水|薪資|退款|收入", "income"),
]

@dataclass
class ParsedTransaction:
    transaction_type: str
    account_key: str
    account_label: str
    amount: float
    currency: str
    category_key: str
    category_label: str
    merchant: str | None
    note: str | None
    timestamp: str
    idempotency_key: str
    client: str
    source: str
    side: str | None = None


def connect(db: Path, *, read_only: bool = False) -> sqlite3.Connection:
    """Open the ledger.

    A dry run must not touch the file at all: a read-write connection to a WAL
    database checkpoints and removes the -wal on close, which rewrites the main
    file's mtime even though no row changed. Dry runs therefore use mode=ro.
    """
    if read_only:
        con = sqlite3.connect(f"file:{Path(db).expanduser().resolve()}?mode=ro", uri=True)
    else:
        con = sqlite3.connect(db)
    con.execute("PRAGMA foreign_keys = ON")
    return con


def load_aliases(cur: sqlite3.Cursor) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for alias, key in cur.execute("select alias, account_key from account_aliases"):
        aliases[alias] = key
    for key, display in cur.execute("select account_key, display_name from accounts where is_active=1"):
        aliases[key] = key
        aliases[display] = key
    return aliases


def resolve_account(cur: sqlite3.Cursor, account: str | None, phrase: str) -> tuple[str, str, str]:
    aliases = load_aliases(cur)
    if account:
        key = aliases.get(account) or aliases.get(account.strip())
        if not key:
            raise ValueError(f"unknown account: {account}")
        display = cur.execute("select display_name from accounts where account_key=?", (key,)).fetchone()[0]
        return key, account, phrase

    # Longest alias first so 'Cube 信用卡' wins over '信用卡'.
    for alias in sorted(aliases, key=len, reverse=True):
        if alias and alias in phrase:
            key = aliases[alias]
            display = cur.execute("select display_name from accounts where account_key=?", (key,)).fetchone()[0]
            cleaned = phrase.replace(alias, " ", 1)
            return key, alias, cleaned

    key = "Wallet_TWD"
    display = cur.execute("select display_name from accounts where account_key=?", (key,)).fetchone()[0]
    return key, display, phrase


def normalize_category(cur: sqlite3.Cursor, category: str | None, item: str) -> tuple[str, str]:
    key: str | None = None
    if category:
        key = CATEGORY_ALIASES.get(category.strip(), category.strip())
    if not key:
        lowered = item.lower()
        for pattern, guessed in CATEGORY_KEYWORDS:
            if re.search(pattern, lowered, flags=re.IGNORECASE):
                key = guessed
                break
    key = key or "other"
    row = cur.execute("select display_name from categories where category_key=? and is_active=1", (key,)).fetchone()
    if not row:
        raise ValueError(f"unknown category: {category or key}")
    return key, row[0]


def extract_amount(text: str) -> tuple[float, str]:
    # Prefer numbers after $/NT$/NTD; otherwise first number.
    m = re.search(r"(?:NT\$|NTD|TWD|\$)\s*([0-9]+(?:\.[0-9]+)?)", text, re.IGNORECASE)
    if not m:
        m = re.search(r"([0-9]+(?:\.[0-9]+)?)", text)
    if not m:
        raise ValueError("amount not found; use e.g. 記帳 隱形眼鏡939錢包")
    amount = float(m.group(1))
    cleaned = text[: m.start()] + " " + text[m.end() :]
    return amount, cleaned


def clean_item(text: str) -> str:
    text = re.sub(r"\b(記帳|支出|花費|消費|expense|add)\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[$,，：:]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def make_idempotency_key(cur: sqlite3.Cursor, provided: str | None) -> str:
    if provided:
        return provided
    while True:
        key = str(random.randint(100000000, 999999999))
        if cur.execute("select 1 from transactions where idempotency_key=?", (key,)).fetchone() is None:
            return key


def parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Add a finance transaction to SQLite safely.")
    ap.add_argument("phrase", nargs="*", help="Natural phrase, e.g. 記帳 隱形眼鏡939錢包")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--item")
    ap.add_argument("--amount", type=float)
    ap.add_argument("--account")
    ap.add_argument("--category")
    ap.add_argument("--note")
    ap.add_argument("--merchant", help="Defaults to parsed item text")
    ap.add_argument("--type", default="expense", choices=["expense", "income", "transfer", "credit_card_payment", "investment_settlement", "adjustment", "loan_interest_payment", "loan_principal_repayment"])
    ap.add_argument("--side", choices=["buy", "sell"], help="Required for investment_settlement: buy→negative cashflow, sell→positive cashflow")
    ap.add_argument("--currency", default="TWD")
    ap.add_argument("--timestamp", help="ISO timestamp; defaults to Asia/Taipei now")
    ap.add_argument("--idempotency-key")
    ap.add_argument("--client", default="telegram-hermes")
    ap.add_argument("--source", default="telegram-hermes")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true", help="Print machine-readable JSON only")
    return ap.parse_args(argv)


def build_transaction(args: argparse.Namespace, cur: sqlite3.Cursor) -> ParsedTransaction:
    phrase = " ".join(args.phrase).strip()
    amount = args.amount
    residual = phrase
    if amount is None:
        amount, residual = extract_amount(phrase)
    account_key, account_label, residual = resolve_account(cur, args.account, residual)
    item = args.item or clean_item(residual)
    if not item:
        item = args.merchant or args.note or "未命名支出"
    category_key, category_label = normalize_category(cur, args.category, item)
    ts = args.timestamp or datetime.now(TAIPEI).replace(microsecond=0).isoformat()
    idem = make_idempotency_key(cur, args.idempotency_key)
    merchant = args.merchant if args.merchant is not None else item
    signed_amount = amount if args.type == "income" else -amount
    # investment_settlement: sell = positive cashflow into settlement account
    if args.type == "investment_settlement" and args.side == "sell":
        signed_amount = amount
    return ParsedTransaction(
        transaction_type=args.type,
        account_key=account_key,
        account_label=account_label,
        amount=amount,
        currency=args.currency,
        category_key=category_key,
        category_label=category_label,
        merchant=merchant or None,
        note=args.note,
        timestamp=ts,
        idempotency_key=idem,
        client=args.client,
        source=args.source,
        side=args.side,
    )


def insert_transaction(con: sqlite3.Connection, tx: ParsedTransaction) -> dict[str, Any]:
    cur = con.cursor()
    # Duplicate check is explicit, so callers get deterministic JSON instead of a UNIQUE exception.
    existing = cur.execute("select id from transactions where idempotency_key=?", (tx.idempotency_key,)).fetchone()
    if existing:
        return {"ok": True, "status": "duplicate", "transaction_id": existing[0], "idempotency_key": tx.idempotency_key}

    dt = datetime.fromisoformat(tx.timestamp)
    date = dt.date().isoformat()
    time_s = dt.strftime("%H:%M:%S")
    signed_amount = tx.amount if tx.transaction_type == "income" else -tx.amount
    # investment_settlement: sell = positive cashflow into settlement account
    if tx.transaction_type == "investment_settlement" and tx.side == "sell":
        signed_amount = tx.amount
    payload = {
        "account": tx.account_label,
        "amount": str(int(tx.amount) if tx.amount.is_integer() else tx.amount),
        "category": tx.category_label,
        "client": tx.client,
        "currency": tx.currency,
        "event_type": "finance_transaction",
        "idempotency_key": tx.idempotency_key,
        "merchant": tx.merchant or "",
        "note": tx.note or "",
        "timestamp": tx.timestamp,
        "transaction_type": tx.transaction_type,
    }
    now = tx.timestamp
    try:
        cur.execute("BEGIN")
        cur.execute(
            """insert into raw_events(received_at, source, event_type, idempotency_key, payload_json, status, error, created_at)
               values(?,?,?,?,?,?,?,?)""",
            (tx.timestamp, tx.source, "finance_transaction", tx.idempotency_key, json.dumps(payload, ensure_ascii=False, sort_keys=True), "created", None, now),
        )
        raw_id = cur.lastrowid
        cur.execute(
            """insert into transactions(idempotency_key, timestamp, date, time, transaction_type, account_key, amount, signed_amount, currency, category_key, merchant, note, client, source, status, data_quality, raw_event_id, legacy_md_path, created_at, updated_at)
               values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (tx.idempotency_key, tx.timestamp, date, time_s, tx.transaction_type, tx.account_key, tx.amount, signed_amount, tx.currency, tx.category_key, tx.merchant, tx.note, tx.client, tx.source, "confirmed", "user_entered", raw_id, None, now, now),
        )
        transaction_id = cur.lastrowid
        con.commit()
    except Exception:
        con.rollback()
        raise
    return {"ok": True, "status": "created", "transaction_id": transaction_id, "raw_event_id": raw_id, "idempotency_key": tx.idempotency_key}


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    db = Path(args.db)
    try:
        con = connect(db, read_only=args.dry_run)
        cur = con.cursor()
        tx = build_transaction(args, cur)
        preview_signed = tx.amount if tx.transaction_type == "income" else -tx.amount
        if tx.transaction_type == "investment_settlement" and tx.side == "sell":
            preview_signed = tx.amount
        preview = {
            "transaction_type": tx.transaction_type,
            "account_key": tx.account_key,
            "account_label": tx.account_label,
            "amount": tx.amount,
            "signed_amount": preview_signed,
            "currency": tx.currency,
            "category_key": tx.category_key,
            "category_label": tx.category_label,
            "merchant": tx.merchant,
            "note": tx.note,
            "timestamp": tx.timestamp,
            "idempotency_key": tx.idempotency_key,
            "source": tx.source,
        }
        if args.dry_run:
            result = {"ok": True, "status": "dry_run", "preview": preview}
        else:
            result = insert_transaction(con, tx)
            result["transaction"] = preview
        con.close()
    except Exception as exc:
        result = {"ok": False, "status": "error", "error": str(exc)}
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 1

    if args.json or args.dry_run:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        tx = result["transaction"]
        print(f"{result['status']}: #{result.get('transaction_id')} {tx['merchant']} ${tx['amount']:g} {tx['account_key']} {tx['category_key']} @ {tx['timestamp']}")
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
