"""Daily bookkeeping milestone against disposable, migrated real schemas."""
from contextlib import nullcontext
import json
import sqlite3
import uuid

import pytest

from backend.tests.test_owner_v2 import ledger,create
from backend.tests.test_legacy_bridge import templates,frozen
from backend.tests.test_portal_batch import mutation,overview
from finova_bridge.web_transaction import parse
from finova_v1.errors import ApiError
from finova_v2.portal import read
from finova_v2.projection import Projection
from ledger_api.integrity import audit


def key():return 'web:'+str(uuid.uuid4())
def meta(store,kind,action,body):return store.mutate(('write','metadata',kind,action),body,lambda:None,nullcontext)
def entities(store,kind):
    with store.reading() as c:return read(c,('read','metadata',None),'')[kind]
def catbody(**changes):return dict(idempotency_key=key(),id='webcat:'+str(uuid.uuid4()),name='午餐分類',kind='expense',parent_key=None,**changes)
def tagbody():return dict(idempotency_key=key(),id='webtag:'+str(uuid.uuid4()),name='旅行')
def updatebody(item,**change):
    return dict(idempotency_key=key(),id=item['id'],name=change.get('name',item['name']),expected_revision=item['revision'],**({'is_hidden':change.get('is_hidden',item['is_hidden'])} if 'kind' in item else {}))
def tx(store,body=None,**changes):
    req={'idempotency_key':key(),'type':'transfer','from_account_key':'Bank','to_account_key':'Wallet','amount_out':'123.45','occurred_at':'2026-11-30T12:00:00+08:00','note':'合成轉帳','fee':None}
    req.update(changes)
    return store.mutate(('write','transfer',None),req if body is None else body,lambda:None,nullcontext)

def test_metadata_create_replay_revision_conflict_and_audit(ledger):
    b=catbody();meta(ledger,'categories','create',b)
    with ledger.reading() as c:before=frozen(c)
    assert meta(ledger,'categories','create',b)['status']=='duplicate'
    with ledger.reading() as c:assert frozen(c)==before
    item=next(x for x in entities(ledger,'categories') if x['id']==b['id'])
    change=updatebody(item,name='更名午餐');meta(ledger,'categories','update',change)
    with pytest.raises(ApiError) as e:meta(ledger,'categories','update',dict(change,idempotency_key=key()))
    assert e.value.code=='VERSION_CONFLICT'
    with ledger.reading() as c:
        raw=[json.loads(r[0]) for r in c.execute("SELECT payload_json FROM raw_events WHERE event_type='finance_metadata'")]
        assert len(raw)==2 and raw[1]['before']['display_name']=='午餐分類'
        assert raw[1]['actor']=='web:owner' and audit(c).ok


def test_hidden_categories_keep_history_and_report_but_block_new_writes(ledger):
    t=create(ledger)['transaction'];item=next(x for x in entities(ledger,'categories') if x['id']=='food')
    meta(ledger,'categories','update',updatebody(item,is_hidden=True))
    with ledger.reading() as c:
        assert Projection.detail(c,t['id'])['id']==t['id']
        assert not any(x['category_key']=='food' for x in Projection.catalog(c)['categories'])
        assert len(Projection().history.page(c,'from=2026-11-01&to=2026-11-30')['rows'])==1
    assert overview(ledger)['kpi']['expense']['TWD']=='73.2'
    with pytest.raises(ApiError):create(ledger,idempotency_key=key())
    mutation(ledger,t['id'],'update',{'expected_version':1,'patch':{'note':'分類已隱藏仍能修正'}})


def test_tags_create_replay_show_edit_and_restore_preserve(ledger):
    b=tagbody();meta(ledger,'tags','create',b)
    t=create(ledger,tag_ids=[b['id']])['transaction'];assert t['tags']==[{'tag_id':b['id'],'name':'旅行'}]
    assert create(ledger,tag_ids=[b['id']])['status']=='duplicate'
    mutation(ledger,t['id'],'update',{'expected_version':1,'patch':{'tag_ids':[]}})
    mutation(ledger,t['id'],'update',{'expected_version':2,'patch':{'tag_ids':[b['id']]}})
    mutation(ledger,t['id'],'delete',{'expected_version':3})
    item=entities(ledger,'tags')[0]
    with pytest.raises(ApiError):meta(ledger,'tags','delete',{'idempotency_key':key(),'id':item['id'],'expected_revision':item['revision']})
    meta(ledger,'tags','update',updatebody(item,name='長途旅行'))
    mutation(ledger,t['id'],'restore',{})
    with ledger.reading() as c:assert Projection.detail(c,t['id'])['tags'][0]['name']=='長途旅行'


def test_two_level_categories_and_duplicate_names(ledger):
    main=catbody();meta(ledger,'categories','create',main)
    child=catbody();child.update(parent_key=main['id'],name='午間');meta(ledger,'categories','create',child)
    for b in [dict(catbody(),parent_key=child['id']),dict(catbody(),parent_key=main['id'],kind='income'),dict(catbody(),parent_key=main['id'],name='午間')]:
        with pytest.raises(ApiError):meta(ledger,'categories','create',b)
    t=create(ledger,category_key=child['id'])['transaction'];assert t['category']['sub']['name']=='午間'
    parent=next(x for x in entities(ledger,'categories') if x['id']==main['id'])
    meta(ledger,'categories','update',updatebody(parent,is_hidden=True))
    with ledger.reading() as c:assert Projection.detail(c,t['id'])['category']['sub']['name']=='午間'
    with pytest.raises(ApiError):create(ledger,idempotency_key=key(),category_key=child['id'])


def test_transfer_fee_atomic_lifecycle_reports_and_delayed_replay(ledger):
    b={'idempotency_key':key(),'type':'transfer','from_account_key':'Bank','to_account_key':'Wallet','amount_out':'100','occurred_at':'2026-11-30T12:00:00+08:00','note':'合成轉帳','fee':{'amount':'2.50','category_key':'food'}}
    result=tx(ledger,b);ids=[x['id'] for x in result['legs']];fid=result['fee_id']
    assert len(ids)==2 and fid and result['legs'][0]['transfer']['fee']['amount']=='2.5'
    assert tx(ledger,b)['status']=='duplicate'
    assert overview(ledger)['kpi']['expense']['TWD']=='2.5'
    assert set(overview(ledger)['kpi']['income'].values())<={'0'}
    mutation(ledger,ids[1],'update',{'expected_version':1,'patch':{'amount_out':'200','note':'更正','fee_amount':'3.00'}})
    with ledger.reading() as c:
        data=[dict(r) for r in c.execute('SELECT * FROM transactions ORDER BY id')]
        assert len(data)==3 and {r['version'] for r in data}=={2}
        assert sum(r['signed_amount_minor'] for r in data)==-300
        assert audit(c).ok
        page=Projection().history.page(c,'from=2026-11-01&to=2026-11-30')
        assert len(page['rows'])==3
    with pytest.raises(ApiError):tx(ledger,b)
    with pytest.raises(ApiError):mutation(ledger,fid,'delete',{'expected_version':2})
    mutation(ledger,ids[1],'delete',{'expected_version':2})
    with ledger.reading() as c:
        assert c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]==0
        assert len(read(c,('read','trash',None),'')['rows'])==1
    with pytest.raises(ApiError):tx(ledger,b)
    mutation(ledger,ids[0],'restore',{})
    with ledger.reading() as c:
        assert [r[0] for r in c.execute('SELECT id FROM transactions ORDER BY id')]==sorted(ids+[fid])
        assert {r[0] for r in c.execute('SELECT version FROM transactions')}=={3}
        assert audit(c).ok
    assert overview(ledger)['kpi']['expense']['TWD']=='3'


def test_fee_failure_rolls_back_transfer_audit_and_history(ledger):
    with sqlite3.connect(ledger.path) as c:
        c.execute("CREATE TRIGGER fail_fee BEFORE INSERT ON transactions WHEN NEW.merchant='轉帳手續費' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
    # Trigger changes exact schema; inject after the Store validates its schema.
    from finova_bridge.web_transfer import create as transfer
    from finova_v1.store import TAIPEI
    from datetime import datetime
    with sqlite3.connect(ledger.path) as c:
        c.row_factory=sqlite3.Row;before=frozen(c)
        from finance_core.errors import WriteError
        with pytest.raises(WriteError):transfer(c,{'idempotency_key':key(),'type':'transfer','from_account_key':'Bank','to_account_key':'Wallet','amount_out':'100','occurred_at':'2026-11-30T12:00:00+08:00','fee':{'amount':'2','category_key':'food'}},now=datetime.now(TAIPEI),request_id='synthetic',check_enabled=lambda:None,authorized=nullcontext)
        assert frozen(c)==before


@pytest.mark.parametrize('changes',[{'to_account_key':'Bank'},{'from_account_key':'Invest'},{'amount_in':'1'},{'amount_out':'0.001'},{'type':'credit_card_payment'},{'fee':{'amount':'1','category_key':'income'}},{'fee':{'amount':'1'}},{'currency_out':'USD'}])
def test_invalid_transfer_does_not_write(ledger,changes):
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError):tx(ledger,**changes)
    with ledger.reading() as c:assert frozen(c)==before


def test_credit_card_payment_is_not_consumption(ledger):
    with sqlite3.connect(ledger.path) as c:
        c.execute("UPDATE accounts SET account_group='credit_card',is_debt=1 WHERE account_key='Second'")
    result=tx(ledger,to_account_key='Second',type='credit_card_payment')
    assert result['legs'][1]['account']['group']=='credit_card'
    assert set(overview(ledger)['kpi']['expense'].values())<={'0'}
    mutation(ledger,result['legs'][0]['id'],'delete',{'expected_version':1})
    mutation(ledger,result['legs'][0]['id'],'restore',{})
    with ledger.reading() as c:assert audit(c).ok


@pytest.mark.parametrize('operation',['transfer','metadata'])
def test_write_gate_at_commit_rolls_back_batch(ledger,operation):
    calls=0
    def gate():
        nonlocal calls
        calls+=1
        if calls==4:raise ApiError('METHOD_NOT_ALLOWED','合成停寫')
    with ledger.reading() as c:before=frozen(c)
    if operation=='transfer':
        match=('write','transfer',None);body={'idempotency_key':key(),'type':'transfer','from_account_key':'Bank','to_account_key':'Wallet','amount_out':'10','occurred_at':'2026-11-30T12:00:00+08:00'}
    else:match=('write','metadata','tags','create');body=tagbody()
    with pytest.raises(ApiError):ledger.mutate(match,body,gate,nullcontext)
    with ledger.reading() as c:assert frozen(c)==before

@pytest.mark.parametrize('fee_change',[None,{'amount':'3','category_key':'food'},{'amount':'2','category_key':'other'}])
def test_transfer_key_cannot_drop_or_change_a_committed_fee(ledger,fee_change):
    b={'idempotency_key':key(),'type':'transfer','from_account_key':'Bank','to_account_key':'Wallet','amount_out':'100','occurred_at':'2026-11-30T12:00:00+08:00','fee':{'amount':'2','category_key':'food'}}
    tx(ledger,b)
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError) as e:tx(ledger,dict(b,fee=fee_change))
    assert e.value.code=='IDEMPOTENCY_CONFLICT'
    with ledger.reading() as c:assert frozen(c)==before


def test_parallel_metadata_edits_only_one_revision_wins(ledger):
    from concurrent.futures import ThreadPoolExecutor
    item=entities(ledger,'categories')[0]
    requests=[updatebody(item,name='合成改名'+str(i)) for i in range(2)]
    def attempt(body):
        try:meta(ledger,'categories','update',body);return 'ok'
        except ApiError as e:return e.code
    with ThreadPoolExecutor(max_workers=2) as pool:outcomes=list(pool.map(attempt,requests))
    assert sorted(outcomes)==['VERSION_CONFLICT','ok']


def test_parallel_transfer_retries_create_exactly_one_three_row_group(ledger):
    from concurrent.futures import ThreadPoolExecutor
    b={'idempotency_key':key(),'type':'transfer','from_account_key':'Bank','to_account_key':'Wallet','amount_out':'100','occurred_at':'2026-11-30T12:00:00+08:00','fee':{'amount':'2','category_key':'food'}}
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(lambda _:tx(ledger,b),range(2)))
    assert sorted(r['status'] for r in results)==['created','duplicate']
    with ledger.reading() as c:
        assert c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]==3
        assert c.execute('SELECT COUNT(*) FROM raw_events').fetchone()[0]==1
        assert c.execute('SELECT COUNT(*) FROM transaction_history').fetchone()[0]==3
        assert audit(c).ok


def test_cash_emergency_mode_retains_tagged_create_as_retryable_not_rejected():
    from finova_v2.compat_runtime import LegacyProjection
    from backend.tests.test_legacy_bridge import payload
    with pytest.raises(ApiError) as e:LegacyProjection.parse(payload(tag_ids=['webtag:'+str(uuid.uuid4())]))
    assert e.value.status==405
