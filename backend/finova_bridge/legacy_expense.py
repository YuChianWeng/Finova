"""Replay the unchanged v1 browser queue through the shared v2 writer.

This module owns neither a database path nor HTTP authentication. The transport
supplies an already validated connection, a write gate and an authorization
context. Only the shared core inserts new rows. Both key namespaces, audit and
trash are checked under its BEGIN IMMEDIATE, with no check/insert gap.
"""
from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import datetime
from decimal import Decimal
import json
import sqlite3
from typing import Any, Callable, Mapping

from finance_core import write
from finance_core.errors import IDEMPOTENCY_CONFLICT, WriteError
from finova_v1 import store as legacy
from finova_v1.errors import ApiError


def _conflict() -> WriteError:
    return WriteError(IDEMPOTENCY_CONFLICT, '原識別鍵的交易或稽核不符；請保留草稿核對')


def _rows(connection, sql, params=()):
    cursor = connection.execute(sql, params)
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def _same_json(raw, expected):
    # Canonical encoding also distinguishes true/1 and refuses stored floats.
    try:
        actual = legacy.strict_json(raw)
        canonical = lambda value: json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
        return canonical(actual) == canonical(expected)
    except (ValueError, TypeError, ArithmeticError, RecursionError):
        return False


def _record(expense, key, kind='expense', tag_ids=(), project=None):
    # Match the fixed-scale spelling that the owner writer sends to the core.
    amount = expense.amount
    return {'idempotency_key':key, 'timestamp':expense.timestamp,
            'date':expense.timestamp[:10], 'time':expense.timestamp[11:19],
            'transaction_type':kind, 'account_key':expense.account,
            'amount':amount, 'signed_amount':('-' if kind=='expense' else '')+amount,
            'amount_minor':expense.minor, 'signed_amount_minor':expense.minor*(-1 if kind=='expense' else 1),
            'currency':getattr(expense,'currency','TWD'), 'category_key':expense.category, 'merchant':expense.merchant,
            'note':expense.note or None, 'project_id':project, 'tag_ids':list(tag_ids),
            'transfer_group_id':None, 'transfer_leg':None, 'version':1}


def _check_v2_columns(connection, row, expense, kind='expense', tag_ids=(), project=None):
    expected = {'amount_minor':expense.minor, 'signed_amount_minor':expense.minor*(-1 if kind=='expense' else 1),
                'version':1, 'project_id':project, 'transfer_group_id':None,
                'transfer_leg':None, 'recurring_rule_id':None, 'fee_of_transaction_id':None}
    if any(row[k] != value for k,value in expected.items()):
        raise _conflict()
    actual=tuple(r[0] for r in connection.execute('SELECT tag_id FROM transaction_tags WHERE transaction_id=? ORDER BY tag_id',(row['id'],)))
    if actual!=tuple(sorted(tag_ids)): raise _conflict()


def _legacy_duplicate(connection, row, expense):
    # Reuse the actual v1 row/audit contract, including its original source,
    # timestamp rules and canonical category label. Never rewrite old bytes.
    factory = connection.row_factory
    try:
        connection.row_factory = sqlite3.Row
        view = legacy.verify_existing(connection, expense)
    except ApiError:
        raise _conflict() from None
    finally:
        connection.row_factory = factory
    if view is None or connection.execute(
            'SELECT 1 FROM transaction_history WHERE transaction_id=? LIMIT 1', (row['id'],)).fetchone():
        raise _conflict()


def _native_duplicate(connection, row, raw, expense, key, kind='expense', tag_ids=(), project=None):
    expected = {'idempotency_key':key, 'timestamp':expense.timestamp,
                'date':expense.timestamp[:10], 'time':expense.timestamp[11:19],
                'transaction_type':kind, 'account_key':expense.account,
                'currency':getattr(expense,'currency','TWD'), 'category_key':expense.category,
                'merchant':expense.merchant, 'note':expense.note or None,
                'source':'web', 'client':'wealth-dashboard', 'status':'confirmed',
                'data_quality':'user_entered', 'legacy_md_path':None}
    if any(row[k] != value for k,value in expected.items()):
        raise _conflict()
    try:
        exponent=getattr(expense,'exponent',2)
        amount=Decimal(str(row['amount'])).scaleb(exponent)
        signed=Decimal(str(row['signed_amount'])).scaleb(exponent)
        if amount!=expense.minor or signed!=expense.minor*(-1 if kind=='expense' else 1):
            raise _conflict()
        stamp = row['created_at']
        if legacy.iso_datetime(stamp).astimezone(legacy.TAIPEI).replace(microsecond=0).isoformat() != stamp:
            raise _conflict()
        payload = legacy.strict_json(raw['payload_json'])
    except (ValueError, TypeError, OverflowError, ArithmeticError, RecursionError):
        raise _conflict() from None
    if type(payload) is not dict:
        raise _conflict()
    for field,limit in (('actor',200), ('request_id',128)):
        if not legacy.visible_text(payload.get(field),limit) or not payload[field].strip():
            raise _conflict()
    record = _record(expense,key,kind,tag_ids,project)
    expected_payload = {'operation':'create_transaction','request_id':payload['request_id'],
                        'source':'web','client':'wealth-dashboard','actor':payload['actor'],
                        'request':record}
    expected_raw = {'idempotency_key':key,'source':'web','event_type':legacy.EVENT,
                    'status':'ok','error':None,'received_at':stamp,'created_at':stamp}
    if (row['updated_at'] != stamp or any(raw[k] != value for k,value in expected_raw.items())
            or not _same_json(raw['payload_json'],expected_payload)):
        raise _conflict()
    history = _rows(connection,'SELECT * FROM transaction_history WHERE transaction_id=? LIMIT 2', (row['id'],))
    expected_history = {'action':'create','actor':payload['actor'],'request_id':payload['request_id'],
                        'before_json':None,'changed_fields':None,'created_at':stamp}
    if (len(history) != 1 or any(history[0][k] != value for k,value in expected_history.items())
            or not _same_json(history[0]['after_json'],record)):
        raise _conflict()


def _replay(connection, expense, key, kind='expense', tag_ids=(), project=None):
    if not connection.in_transaction:
        raise RuntimeError('replay proof requires the core write transaction')
    keys = (key,expense.key)
    rows = _rows(connection,'SELECT * FROM transactions WHERE idempotency_key IN (?,?) LIMIT 3',keys)
    raw = _rows(connection,'SELECT * FROM raw_events WHERE idempotency_key IN (?,?) LIMIT 3',keys)
    if connection.execute('SELECT 1 FROM transactions_trash WHERE idempotency_key IN (?,?) LIMIT 1',keys).fetchone():
        raise _conflict()  # A delayed create must never restore a deleted row.
    if not rows and not raw:
        return None
    if (len(rows) != 1 or len(raw) != 1 or rows[0]['idempotency_key'] != raw[0]['idempotency_key']
            or rows[0]['raw_event_id'] != raw[0]['id']):
        raise _conflict()
    row = rows[0]
    if (not 1 <= row['id'] <= legacy.SAFE_ID_MAX or connection.execute(
            'SELECT 1 FROM transactions WHERE raw_event_id=? AND id<>? LIMIT 1',
            (raw[0]['id'],row['id'])).fetchone()):
        raise _conflict()
    _check_v2_columns(connection,row,expense,kind,tag_ids,project)
    if row['idempotency_key'] == expense.key:
        if kind != 'expense' or tag_ids or project is not None or getattr(expense,'currency','TWD')!='TWD':
            raise _conflict()
        _legacy_duplicate(connection,row,expense)
    else:
        _native_duplicate(connection,row,raw[0],expense,key,kind,tag_ids,project)
    return write.CreateResult(status=write.STATUS_DUPLICATE,ids=(row['id'],),version=1,
                              raw_event_id=raw[0]['id'])


def create_expense(connection: sqlite3.Connection, payload: Mapping[str, Any], *,
                   request_id: str, now: datetime,
                   check_enabled: Callable[[], None],
                   authorized: Callable[[], AbstractContextManager]) -> write.CreateResult:
    """Handle the frozen v1 queue contract on a v2 connection.

    The caller must obtain this connection through the confined v2 DB opener.
    There are deliberately no default authorization/gate callbacks. This is
    the existing cash-expense capability, not permission to expand accounts.
    """
    check_enabled()
    if connection.in_transaction:
        raise RuntimeError('adapter requires a connection without an open transaction')
    if not legacy.visible_text(request_id,128) or not request_id.strip():
        raise ValueError('server request id required')
    try:
        expense = legacy.expense_from(payload)
    except ApiError as error:
        raise WriteError(error.code,error.message) from None
    key = expense.key.removeprefix('finova:')

    def guard(conn):
        check_enabled()
        if conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] != '2':
            raise RuntimeError('adapter requires a migrated v2 schema')
        prior = _replay(conn,expense,key)
        if prior is None:
            accounts,categories = legacy.catalog_choices(conn)
            if expense.account not in accounts:
                raise WriteError('UNKNOWN_ACCOUNT','帳戶不屬於目前可記帳的現金帳戶')
            if expense.category not in categories:
                raise WriteError('UNKNOWN_CATEGORY','分類不屬於目前可記帳的一般支出分類')
        return prior

    data = {'idempotency_key':key,'type':'expense','amount':expense.amount,'currency':'TWD',
            'account_key':expense.account,'category_key':expense.category,'occurred_at':expense.timestamp,
            'merchant':expense.merchant,'note':expense.note or None,'tag_ids':[],'project_id':None,
            'origin':{'source':'web','client':'wealth-dashboard','actor':'web:owner','request_id':request_id}}
    with authorized():
        check_enabled()
        return write.create_transaction(connection,data,now=now,replay_guard=guard,
                                        before_commit=check_enabled)
