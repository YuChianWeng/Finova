"""Complete report golden values and owner lifecycle against disposable SQLite."""
from contextlib import nullcontext
from datetime import datetime,timedelta
from decimal import Decimal
import json
import sqlite3
from urllib.parse import urlencode

import pytest

from backend.tests.test_owner_v2 import ledger,create
from backend.tests.test_legacy_bridge import templates,frozen
from finova_v1.errors import ApiError
from finova_v1.store import TAIPEI
from finova_v2.portal import read,report,route
from finova_v2.projection import Projection
from ledger_api.integrity import audit


def mutation(store,tx,action,body):
    return store.mutate(('write',action,tx),body,lambda:None,nullcontext)


def overview(store):
    with store.reading() as c:
        return report(c,'from=2026-11-01&to=2026-11-30')


def test_full_report_more_than_recent_limit_exact_minor(ledger):
    for i in range(31):
        create(ledger,amount='0.10',idempotency_key=f'web:00000000-0000-4000-8000-{i:012d}')
    create(ledger,type='income',category_key='income',account_key='Bank',amount='100.30')
    data=overview(ledger)
    assert data['kpi']['expense']['TWD']=='3.1'
    assert data['kpi']['income']['TWD']=='100.3'
    assert data['kpi']['net']['TWD']=='97.2'
    assert sum(Decimal(p['expense']) for p in data['series'])==Decimal('3.10')
    assert sum(Decimal(p['amount']) for p in data['categories'])==Decimal('3.10')
    assert data['coverage']['complete_query'] and data['granularity']=='day'
    with ledger.reading() as c: assert len(Projection.recent(c)['rows'])==25


def test_update_delete_restore_history_and_report_recompute(ledger):
    t=create(ledger)['transaction']
    result=mutation(ledger,t['id'],'update',{'expected_version':1,'patch':{'amount':'21.01','merchant':'合成修正','account_key':'Bank'}})
    assert result['version']==2
    assert overview(ledger)['kpi']['expense']['TWD']=='21.01'
    with ledger.reading() as c:
        tx=Projection.detail(c,t['id']);assert tx['version']==2 and tx['account']['account_key']=='Bank'
        history=read(c,('read','history',t['id']),'')['history']
        assert [h['action'] for h in history]==['create','update']
    mutation(ledger,t['id'],'delete',{'expected_version':2})
    assert overview(ledger)['kpi']['expense']=={}
    with ledger.reading() as c:
        items=read(c,('read','trash',None),'')['rows']
        assert len(items)==1 and items[0]['id']==t['id']
        assert c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]==0
    mutation(ledger,t['id'],'restore',{})
    assert overview(ledger)['kpi']['expense']['TWD']=='21.01'
    with ledger.reading() as c:
        assert Projection.detail(c,t['id'])['version']==3
        assert read(c,('read','trash',None),'')['rows']==[]
        assert audit(c).ok
        assert [h['action'] for h in read(c,('read','history',t['id']),'')['history']]==['create','update','delete','restore']


@pytest.mark.parametrize('action,body',[
    ('update',{'expected_version':1,'patch':{'amount':'22'}}),('delete',{'expected_version':1})])
def test_stale_version_refuses_without_any_write(ledger,action,body):
    t=create(ledger)['transaction']
    mutation(ledger,t['id'],'update',{'expected_version':1,'patch':{'note':'最新'}})
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError) as e:mutation(ledger,t['id'],action,body)
    assert e.value.code=='VERSION_CONFLICT'
    with ledger.reading() as c:assert frozen(c)==before


@pytest.mark.parametrize('action',['update','delete','restore'])
def test_gate_loss_at_commit_rolls_back_every_row_and_audit(ledger,action):
    t=create(ledger)['transaction']
    if action=='restore':mutation(ledger,t['id'],'delete',{'expected_version':1})
    with ledger.reading() as c:before=frozen(c)
    checks=0
    def gate():
        nonlocal checks
        checks+=1
        if checks==4:raise ApiError('METHOD_NOT_ALLOWED','合成停寫')
    body={'update':{'expected_version':1,'patch':{'amount':'22'}},'delete':{'expected_version':1},'restore':{}}[action]
    with pytest.raises(ApiError):ledger.mutate(('write',action,t['id']),body,gate,nullcontext)
    with ledger.reading() as c:assert frozen(c)==before


@pytest.mark.parametrize('patch',[
    {'amount':'-1'},{'amount':'0.001'},{'account_key':'Invest'},{'category_key':'income'},
    {'source':'auto'},{'tag_ids':['unknown']},{'project_id':None},{'merchant':'<script>\x00'},{'occurred_at':'2026-11-30T11:00:00'},
])
def test_rejected_patch_never_writes(ledger,patch):
    t=create(ledger)['transaction']
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError):mutation(ledger,t['id'],'update',{'expected_version':1,'patch':patch})
    with ledger.reading() as c:assert frozen(c)==before


def test_trash_expiry_is_not_restored(ledger):
    t=create(ledger)['transaction'];mutation(ledger,t['id'],'delete',{'expected_version':1})
    with sqlite3.connect(ledger.path) as c:c.execute("UPDATE transactions_trash SET purge_after='2020-01-01T00:00:00+08:00'")
    with ledger.reading() as c:before=frozen(c);assert read(c,('read','trash',None),'')['rows']==[]
    with pytest.raises(ApiError):mutation(ledger,t['id'],'restore',{})
    with ledger.reading() as c:assert frozen(c)==before


@pytest.mark.parametrize('query',[
    '', 'from=2026-11-01', 'from=2026-11-01&to=2026-11-30&from=2026-11-02',
    'from=2026-02-30&to=2026-11-30','from=2025-01-01&to=2026-11-30',
    'from=2026-11-30&to=2026-11-01','from=2026-11-01&to=2026-11-30&q=x',
    'from=2026-11-01&to=2026-11-30&compare=true'])
def test_bounded_report_rejects_invalid_or_extra_selectors(ledger,query):
    with ledger.reading() as c:
        with pytest.raises(ApiError):report(c,query)


def test_routes_only_expose_explicit_gets_and_posts():
    base='/api/ledger/portal/'
    assert route(base+'report','GET','from=2026-11-01&to=2026-11-30')==('read','report',None)
    assert route(base+'transactions/1/update','POST','')==('write','update',1)
    assert route(base+'transactions/1/history','GET','')==('read','history',1)
    for path in ['transactions/0/update','transactions/01/delete','transactions/1/update/','transactions/1/bulk','accounts/delete','report.csv']:
        assert route(base+path,'POST','') is None
    with pytest.raises(ApiError):route(base+'transactions/1/delete','GET','')


def test_unconfirmed_period_refuses_instead_of_inaccurate_report(ledger):
    t=create(ledger)['transaction']
    with sqlite3.connect(ledger.path) as c:c.execute("UPDATE transactions SET status='pending' WHERE id=?",(t['id'],))
    with ledger.reading() as c:
        with pytest.raises(ApiError):report(c,'from=2026-11-01&to=2026-11-30')


def test_report_excludes_non_consumption_and_keeps_currency_separate(ledger):
    import subprocess,sys
    from pathlib import Path
    cli=Path(__file__).resolve().parents[1]/'consumer-fixtures/legacy_finance_add.py'
    for i,(kind,category,account,extra) in enumerate([
        ('income','income','Wallet',[]),('expense','food','Wallet',[]),
        ('loan_interest_payment','loan_interest','Wallet',[]),('transfer','other','Wallet',[]),
        ('credit_card_payment','other','Wallet',[]),('adjustment','other','Wallet',[]),
        ('expense','food','Foreign',['--currency','USD']),('expense','food','Invest',[])]):
        cmd=[sys.executable,'-B',str(cli),'--db',str(ledger.path),'--item','合成報表核對',
             '--amount','12.30','--account',account,'--category',category,'--type',kind,
             '--timestamp','2026-11-01T00:00:00+08:00','--idempotency-key',f'synthetic-report-{i}','--json',*extra]
        subprocess.run(cmd,check=True,capture_output=True,timeout=15)
    data=overview(ledger)
    assert data['kpi']['income']=={'TWD':'12.3','USD':'0'}
    assert data['kpi']['expense']=={'TWD':'24.6','USD':'12.3'}
    assert sum(Decimal(p['amount']) for p in data['categories'])==Decimal('24.6')
    # Inclusive Taipei day boundaries; no truncation or floating arithmetic.
    with ledger.reading() as c:
        assert report(c,'from=2026-11-02&to=2026-11-02')['kpi']['expense']=={}


def test_legacy_unclassified_expense_still_adds_up_in_report(ledger):
    t=create(ledger,amount='12.34')['transaction']
    with sqlite3.connect(ledger.path) as c:
        c.execute('UPDATE transactions SET category_key=NULL WHERE id=?',(t['id'],))
    data=overview(ledger)
    assert data['kpi']['expense']['TWD']=='12.34'
    assert data['categories']==[{'category_key':'__unclassified__','name':'未分類／待對應','amount':'12.34','ratio':1.0}]
    assert data['currency_decimals']['TWD']==2
