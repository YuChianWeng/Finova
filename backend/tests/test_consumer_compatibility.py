"""Pinned consumer SQL and CLI controls run only on invented fixture data."""
from pathlib import Path
import hashlib
import json
import sqlite3
import subprocess
import sys
import shutil

import pytest

from finance_core import migrate
from ledger_api.integrity import audit
from tests.fixtures import make_fixture_db
from backend.tests.test_legacy_bridge import templates

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT/'backend/consumer-fixtures'
CAPTURE = json.loads((FIXTURES/'read-queries.json').read_text())


def read_queries(path):
    c = sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
    c.execute('PRAGMA query_only=ON')
    try:
        return {item['name']:[tuple(r) for r in c.execute(item['sql'],item['params'])]
                for item in CAPTURE['queries']}
    finally: c.close()


def test_actual_consumer_selects_preserve_results_across_structural_migration(tmp_path):
    path = tmp_path/'consumer.db'
    make_fixture_db.build(path)
    before = read_queries(path)
    assert len(before)==11
    assert before['query_transactions_unfiltered'] and before['getMonthlyTotals'][0][1]>0
    assert migrate.migrate_database(path)['status']=='migrated'
    assert read_queries(path)==before


def test_legacy_cli_is_pinned_to_the_reviewed_source():
    expected = CAPTURE['source_sha256']['legacy-cli/finance_add.py']
    assert hashlib.sha256((FIXTURES/'legacy_finance_add.py').read_bytes()).hexdigest()==expected


def test_legacy_cli_control_proves_why_v2_writes_need_an_adapter(tmp_path):
    # This is deliberately the unmodified old writer, not the candidate bridge.
    # A successful exit alone must never count as v2 compatibility.
    path = tmp_path/'legacy-cli.db'
    make_fixture_db.build(path)
    assert migrate.migrate_database(path)['status']=='migrated'
    cmd=[sys.executable,'-B',str(FIXTURES/'legacy_finance_add.py'),
         '--db',str(path),'--item','合成 CLI 測試','--amount','12.30',
         '--account','TestWallet','--category','food','--type','expense',
         '--timestamp','2026-11-01T12:00:00+08:00',
         '--idempotency-key','synthetic-cli-control','--json']
    result=subprocess.run(cmd,check=True,capture_output=True,text=True,timeout=15)
    assert json.loads(result.stdout)['status']=='created'
    with sqlite3.connect(path) as c:
        row=c.execute("SELECT id,amount_minor,signed_amount_minor,raw_event_id FROM transactions WHERE idempotency_key='synthetic-cli-control'").fetchone()
        assert row[1] is None and row[2] is None and row[3] is not None
        assert c.execute('SELECT COUNT(*) FROM transaction_history WHERE transaction_id=?',(row[0],)).fetchone()[0]==0


@pytest.mark.parametrize('kind,category,extra',[
    ('expense','food',[]),('income','income',[]),('transfer','other',[]),
    ('credit_card_payment','other',[]),('investment_settlement','investment',['--side','sell']),
    ('adjustment','other',[]),('loan_interest_payment','loan_interest',[]),
    ('loan_principal_repayment','loan_principal',[])])
def test_legacy_compatibility_window_keeps_each_cli_type_readable(tmp_path,templates,kind,category,extra):
    path=tmp_path/'legacy-compatible.db'
    shutil.copyfile(templates['empty'],path)
    with sqlite3.connect(path) as c:
        for key in ('investment','loan_principal'):
            c.execute("INSERT INTO categories(category_key,display_name,kind,created_at,updated_at) VALUES(?,?,'system','2026-11-01T00:00:00+08:00','2026-11-01T00:00:00+08:00')",(key,key))
    cmd=[sys.executable,'-B',str(FIXTURES/'legacy_finance_add.py'),'--db',str(path),
         '--item','合成相容期間測試','--amount','12.30','--account','Wallet','--category',category,
         '--type',kind,'--timestamp','2026-11-01T12:00:00+08:00','--idempotency-key','synthetic-window','--json',*extra]
    result=subprocess.run(cmd,check=True,capture_output=True,text=True,timeout=15)
    assert json.loads(result.stdout)['status']=='created'
    with sqlite3.connect(path) as c:
        assert audit(c).ok
