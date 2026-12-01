"""Real v1 writer -> real migration -> v2 replay, synthetic SQLite only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path
import json
import shutil
import sqlite3
import threading

import pytest

from finance_core import db, migrate, write
from finance_core.errors import WriteError
from finova_bridge.legacy_expense import create_expense
from finova_v1.errors import ApiError
from finova_v1.store import Store, TAIPEI

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026,11,30,12,0,tzinfo=TAIPEI)
KEY = 'web:12345678-1234-1234-1234-123456789abc'
TABLES = ('transactions','raw_events','transaction_history','transaction_tags','transactions_trash')


def payload(**changes):
    result = {'idempotency_key':KEY,'type':'expense','amount':'73.20','currency':'TWD',
              'account_key':'Wallet','category_key':'food','merchant':' 合成午餐 ',
              'note':' 合成備註 ','occurred_at':'2026-11-01T03:04:05.123Z',
              'tag_ids':[],'project_id':None}
    result.update(changes)
    return result


def frozen(connection):
    return {table:[tuple(r) for r in connection.execute('SELECT * FROM '+table+' ORDER BY 1')]
            for table in TABLES}


def request(connection, body=None, **options):
    kwargs = {'request_id':'request-synthetic','now':NOW,
              'check_enabled':lambda:None, 'authorized':nullcontext}
    kwargs.update(options)
    return create_expense(connection,payload() if body is None else body,**kwargs)


@pytest.fixture(scope='session')
def templates(tmp_path_factory):
    parent = tmp_path_factory.mktemp('legacy-bridge-templates')
    assert (ROOT/'backend/vendor/private-data') in parent.parents
    paths = {}
    for name in ('empty','posted'):
        path = parent/(name+'.db')
        c = sqlite3.connect(path)
        c.executescript((ROOT/'tests/runtime/schema-v1.sql').read_text())
        stamp = NOW.isoformat()
        c.execute("INSERT INTO meta VALUES('schema_version','1',?)",(stamp,))
        for key,kind,currency,bucket in (
                ('Wallet','cash','TWD','living'),('Second','cash','TWD','living'),
                ('Bank','other','TWD','living'),('Foreign','cash','USD','living'),
                ('Invest','cash','TWD','investment')):
            c.execute('INSERT INTO accounts(account_key,display_name,account_type,currency,bucket,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                      (key,key,kind,currency,bucket,stamp,stamp))
        for key in ('food','other','income','loan_interest'):
            c.execute('INSERT INTO categories(category_key,display_name,created_at,updated_at) VALUES(?,?,?,?)',
                      (key,key,stamp,stamp))
        c.commit()
        c.execute('PRAGMA journal_mode=WAL')
        c.close()
        if name == 'posted':
            from finova_v1.store import expense_from
            result = Store(path).create(expense_from(payload()),lambda:None,nullcontext)
            assert result['status']=='created'
            # The production v1 writer deliberately disables checkpoint-on-close.
            # A drained migration must checkpoint before the core's clean-sidecar
            # precondition; exercise that step on this synthetic fixture too.
            c = sqlite3.connect(path)
            assert c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]==0
            c.close()
        result = migrate.migrate_database(path)
        assert result['status']=='migrated'
        paths[name] = path
    return paths


@pytest.fixture
def connection(tmp_path,templates):
    path = tmp_path/'test.db'
    shutil.copyfile(templates['empty'],path)
    c = db.open_rw(path,allow_roots=[str(tmp_path)])
    try:
        yield c
    finally:
        c.close()


@pytest.fixture
def posted(tmp_path,templates):
    path = tmp_path/'posted.db'
    shutil.copyfile(templates['posted'],path)
    c = db.open_rw(path,allow_roots=[str(tmp_path)])
    try:
        yield c
    finally:
        c.close()


def test_ack_lost_before_upgrade_returns_original_without_writes(posted):
    before = frozen(posted)
    result = request(posted)
    assert result.status=='duplicate' and result.ids==(1,)
    assert frozen(posted)==before
    assert posted.execute('SELECT idempotency_key,source,client FROM transactions').fetchone()==('finova:'+KEY,'finova-pwa','finova-pwa')
    assert not posted.in_transaction


def test_new_draft_and_repeated_ack_loss_create_one_core_transaction(connection):
    result = request(connection)
    assert result.status=='created'
    before = frozen(connection)
    for amount in ('73.2','73.20'):
        retry = request(connection,payload(amount=amount),request_id='new-request-id')
        assert retry.status=='duplicate' and retry.ids==result.ids
        assert frozen(connection)==before
    row = connection.execute('SELECT idempotency_key,amount_minor,signed_amount_minor,source,client FROM transactions').fetchone()
    assert row==(KEY,7320,-7320,'web','wealth-dashboard')
    assert len(before['raw_events'])==len(before['transaction_history'])==1


@pytest.mark.parametrize('changes',[{'amount':'73.21'},{'merchant':'別家店'},{'note':'不同'},
                                    {'account_key':'Second'},{'category_key':'other'},
                                    {'occurred_at':'2026-11-01T03:04:06Z'}])
@pytest.mark.parametrize('namespace',['legacy','native'])
def test_same_key_changed_semantics_conflicts_without_writes(posted,connection,changes,namespace):
    c = posted if namespace=='legacy' else connection
    if namespace=='native': request(c)
    before = frozen(c)
    with pytest.raises(WriteError,match='IDEMPOTENCY_CONFLICT'):
        request(c,payload(**changes))
    assert frozen(c)==before and not c.in_transaction


def test_legacy_duplicate_after_account_archival_and_other_unsupported_rows(posted):
    posted.execute("UPDATE accounts SET is_active=0 WHERE account_key='Wallet'")
    posted.execute('UPDATE transactions SET amount=73.201 WHERE id=1')
    posted.commit()
    before = frozen(posted)
    with pytest.raises(WriteError,match='IDEMPOTENCY_CONFLICT'):
        request(posted)
    assert frozen(posted)==before
    posted.execute('UPDATE transactions SET amount=73.2 WHERE id=1')
    posted.commit()
    before = frozen(posted)
    assert request(posted).status=='duplicate'
    assert frozen(posted)==before


@pytest.mark.parametrize('sql',[
    "UPDATE transactions SET amount_minor=1",
    "UPDATE transactions SET signed_amount_minor=1",
    "UPDATE transactions SET version=2",
    "UPDATE transactions SET raw_event_id=NULL",
    "UPDATE raw_events SET payload_json='{}'",
    "UPDATE raw_events SET status='failed'",
    "UPDATE raw_events SET source='telegram-hermes'",
    "UPDATE transactions SET client='other'",
    "DELETE FROM raw_events",
    "DELETE FROM transactions",
])
def test_legacy_corruption_or_orphan_refuses_replay(posted,sql):
    posted.execute(sql)
    posted.commit()
    before = frozen(posted)
    with pytest.raises(WriteError,match='IDEMPOTENCY_CONFLICT'):
        request(posted)
    assert frozen(posted)==before


@pytest.mark.parametrize('sql',[
    "UPDATE transactions SET amount_minor=1",
    "UPDATE transactions SET source='telegram-hermes'",
    "UPDATE raw_events SET payload_json='{}'",
    "UPDATE raw_events SET received_at='2000-01-01T00:00:00+08:00'",
    "UPDATE transaction_history SET after_json='{}'",
    "UPDATE transaction_history SET actor='somebody-else'",
    "DELETE FROM transaction_history",
    "DELETE FROM transactions",
])
def test_native_corruption_refuses_replay(connection,sql):
    request(connection)
    connection.execute(sql)
    connection.commit()
    before = frozen(connection)
    with pytest.raises(WriteError,match='IDEMPOTENCY_CONFLICT'):
        request(connection)
    assert frozen(connection)==before


def test_two_namespaces_even_same_semantics_refuse_to_choose(posted):
    # Simulate the defect this adapter prevents, using an independent native key.
    other = KEY[:-1]+'d'
    request(posted,payload(idempotency_key=other))
    posted.execute('UPDATE transactions SET idempotency_key=? WHERE idempotency_key=?',(KEY,other))
    posted.execute('UPDATE raw_events SET idempotency_key=? WHERE idempotency_key=?',(KEY,other))
    posted.commit()
    before = frozen(posted)
    with pytest.raises(WriteError,match='IDEMPOTENCY_CONFLICT'):
        request(posted)
    assert frozen(posted)==before


def test_deleted_then_purged_native_row_is_never_recreated(connection):
    created = request(connection)
    write.delete_transaction(connection,created.ids[0],expected_version=1,now=NOW)
    for purge in (False,True):
        if purge:
            connection.execute('DELETE FROM transactions_trash')
            connection.commit()
        before = frozen(connection)
        with pytest.raises(WriteError,match='IDEMPOTENCY_CONFLICT'):
            request(connection)
        assert frozen(connection)==before


@pytest.mark.parametrize('changes',[
    {'type':'income'},{'currency':'USD'},{'account_key':'Bank'},
    {'account_key':'Invest'},{'category_key':'income'}, {'tag_ids':['tag']},
    {'project_id':'project'},{'source':'web'}, {'amount':73.2},
])
def test_bridge_keeps_existing_capability_scope(connection,changes):
    before = frozen(connection)
    with pytest.raises(WriteError):
        request(connection,payload(**changes))
    assert frozen(connection)==before


@pytest.mark.parametrize('when',[1,2,3,4])
def test_write_gate_refusal_including_before_commit_rolls_back(connection,when):
    calls = 0
    def gate():
        nonlocal calls
        calls += 1
        if calls==when:
            raise ApiError('METHOD_NOT_ALLOWED','暫停寫入',status=405)
    before = frozen(connection)
    with pytest.raises(ApiError):
        request(connection,check_enabled=gate)
    assert calls==when and frozen(connection)==before and not connection.in_transaction


def test_authorization_covers_transaction_and_commit(connection):
    events=[]
    @contextmanager
    def auth():
        events.append('authorized')
        try: yield
        finally: events.append('released')
    def trace(sql):
        if sql=='BEGIN IMMEDIATE': events.append('begin')
        if sql=='COMMIT': events.append('commit')
    connection.set_trace_callback(trace)
    request(connection,authorized=auth)
    assert events==['authorized','begin','commit','released']
    before = frozen(connection)
    @contextmanager
    def expired():
        raise ApiError('AUTH_EXPIRED','登入逾期')
        yield
    with pytest.raises(ApiError): request(connection,authorized=expired)
    assert frozen(connection)==before


def test_sql_failure_rolls_back_all_core_rows(connection):
    connection.execute("CREATE TRIGGER fail_history BEFORE INSERT ON transaction_history BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
    connection.commit()
    before = frozen(connection)
    with pytest.raises(WriteError): request(connection)
    assert frozen(connection)==before and not connection.in_transaction


def test_simultaneous_retries_serialize_to_one_row(tmp_path,templates):
    path = tmp_path/'concurrent.db'
    shutil.copyfile(templates['empty'],path)
    barrier = threading.Barrier(2)
    def worker(index):
        # Synthetic-only direct connection allows both to stay open concurrently.
        c = sqlite3.connect(path)
        try:
            barrier.wait(timeout=10)
            return request(c,request_id='concurrent-'+str(index))
        finally: c.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker,(1,2)))
    assert sorted(r.status for r in results)==['created','duplicate']
    assert results[0].ids==results[1].ids
    with sqlite3.connect(path) as c:
        assert {name:len(rows) for name,rows in frozen(c).items()}=={
            'transactions':1,'raw_events':1,'transaction_history':1,'transaction_tags':0,'transactions_trash':0}
