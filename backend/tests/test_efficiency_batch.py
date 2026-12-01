"""Owner templates and suggestions on disposable real-schema ledgers."""
from contextlib import nullcontext
from datetime import datetime
import json
import sqlite3
import uuid
from urllib.parse import urlencode
import pytest
from backend.tests.test_owner_v2 import ledger,create
from backend.tests.test_legacy_bridge import templates,frozen
from finova_v1.errors import ApiError
from finova_v1.store import TAIPEI
from finova_v2.portal import read,route
from finova_v2.suggestions import suggestions
from finova_bridge.templates import PREFIX
from ledger_api.integrity import audit

def key():return 'web:'+str(uuid.uuid4())
def body(**change):
    data={'idempotency_key':key(),'id':'webtpl:'+str(uuid.uuid4()),'name':'合成早餐範本','template':{'type':'expense','amount':'12.30','currency':'TWD','account_key':'Wallet','category_key':'food','merchant':'合成早餐','note':'合成備註','tag_ids':[]}}
    data.update(change);return data

def command(store,action,data,gate=lambda:None):return store.mutate(('write','templates',action),data,gate,nullcontext)
def listing(store):
    with store.reading() as c:return read(c,('read','templates',None),'')
def suggest(store,q='合成',kind='expense'):
    with store.reading() as c:return suggestions(c,urlencode({'q':q,'type':kind,'limit':5}))['rows']

def test_template_atomic_audit_durable_replay_and_no_financial_rows(ledger):
    b=body();r=command(ledger,'create',b);assert r['status']=='created'
    item=listing(ledger)['rows'][0];assert item['template']['amount']=='12.3' and item['available']
    with ledger.reading() as c:
        before=frozen(c);assert c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]==0
        event=json.loads(c.execute("SELECT payload_json FROM raw_events WHERE event_type='finance_template'").fetchone()[0]);assert event['actor']=='web:owner' and event['after']['name']==b['name'] and audit(c).ok
    assert command(ledger,'create',b)['status']=='duplicate'
    with ledger.reading() as c:assert frozen(c)==before

@pytest.mark.parametrize('amount',[None,'0.01','99999999.99'])
def test_optional_template_amount_and_same_ordinary_create_path(ledger,amount):
    b=body();b['template']['amount']=amount;command(ledger,'create',b)
    data=listing(ledger)['rows'][0]['template'];assert data['amount']==amount
    create(ledger,idempotency_key=key(),**dict(data,amount=data['amount'] or '7.50'))
    create(ledger,idempotency_key=key(),**dict(data,amount=data['amount'] or '7.50'))
    with ledger.reading() as c:assert c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]==2

@pytest.mark.parametrize('change',[{'type':'transfer'},{'currency':'USD'},{'amount':'0'},{'amount':'1.001'},{'amount':2},{'account_key':'Invest'},{'category_key':'income'},{'tag_ids':['missing']},{'occurred_at':'2026-11-01'},{'idempotency_key':'unexpected'}])
def test_invalid_template_never_changes_ledger(ledger,change):
    b=body();b['template'].update(change)
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError):command(ledger,'create',b)
    with ledger.reading() as c:assert frozen(c)==before


def test_income_template_kind_validation(ledger):
    b=body();b['template'].update(type='income',category_key='income',account_key='Bank');command(ledger,'create',b)
    assert listing(ledger)['rows'][0]['template']['type']=='income'


def test_template_update_conflict_delete_and_never_reuse_old_identity(ledger):
    b=body();command(ledger,'create',b);item=listing(ledger)['rows'][0]
    edit={**b,'idempotency_key':key(),'name':'新早餐','expected_revision':item['revision']};command(ledger,'update',edit)
    with pytest.raises(ApiError) as e:command(ledger,'update',dict(edit,idempotency_key=key()))
    assert e.value.code=='VERSION_CONFLICT'
    item=listing(ledger)['rows'][0];delete={'idempotency_key':key(),'id':item['id'],'expected_revision':item['revision']};command(ledger,'delete',delete)
    assert listing(ledger)['rows']==[] and command(ledger,'delete',delete)['status']=='duplicate'
    assert command(ledger,'create',b)['status']=='duplicate'
    with pytest.raises(ApiError):command(ledger,'create',dict(b,idempotency_key=key()))
    with ledger.reading() as c:assert audit(c).ok and c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]==0

@pytest.mark.parametrize('reason',['account','category','tag'])
def test_unavailable_references_visible_but_cannot_save_until_fixed(ledger,reason):
    b=body()
    if reason=='tag':
        with sqlite3.connect(ledger.path) as c:c.execute("INSERT INTO tags(tag_id,name,created_at,updated_at) VALUES('synthetic-tag','合成標籤','2026-11-01','2026-11-01')")
        b['template']['tag_ids']=['synthetic-tag']
    command(ledger,'create',b)
    with sqlite3.connect(ledger.path) as c:
        if reason=='account':c.execute("UPDATE accounts SET is_active=0 WHERE account_key='Wallet'")
        if reason=='category':c.execute("UPDATE categories SET is_hidden=1 WHERE category_key='food'")
        if reason=='tag':c.execute("DELETE FROM tags WHERE tag_id='synthetic-tag'")
    item=listing(ledger)['rows'][0];assert not item['available'] and item['unavailable_reason']
    assert command(ledger,'create',b)['status']=='duplicate'
    with pytest.raises(ApiError):command(ledger,'update',dict(b,idempotency_key=key(),expected_revision=item['revision']))


def test_template_key_cannot_change_content(ledger):
    b=body();command(ledger,'create',b)
    with pytest.raises(ApiError) as e:command(ledger,'create',dict(b,name='別的範本'))
    assert e.value.code=='IDEMPOTENCY_CONFLICT'


def test_template_duplicate_names_limit_and_gate_rollback(ledger,monkeypatch):
    b=body();command(ledger,'create',b)
    with pytest.raises(ApiError):command(ledger,'create',body())
    monkeypatch.setattr('finova_bridge.templates.LIMIT',1)
    with pytest.raises(ApiError):command(ledger,'create',body(name='不同範本'))
    item=listing(ledger)['rows'][0];edit=dict(b,idempotency_key=key(),expected_revision=item['revision'],name='修改')
    with ledger.reading() as c:before=frozen(c)
    calls=0
    def gate():
        nonlocal calls
        calls+=1
        if calls==4:raise ApiError('METHOD_NOT_ALLOWED','合成停寫')
    with pytest.raises(ApiError):command(ledger,'update',edit,gate)
    with ledger.reading() as c:assert frozen(c)==before


def test_parallel_template_updates_only_one_revision_wins(ledger):
    from concurrent.futures import ThreadPoolExecutor
    b=body();command(ledger,'create',b);item=listing(ledger)['rows'][0]
    requests=[dict(b,idempotency_key=key(),expected_revision=item['revision'],name='合成'+str(i)) for i in range(2)]
    def attempt(data):
        try:command(ledger,'update',data);return 'ok'
        except ApiError as error:return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:assert sorted(pool.map(attempt,requests))==['VERSION_CONFLICT','ok']


def test_suggestions_literal_keyword_counts_and_active_same_kind_scope(ledger):
    for i in range(3):create(ledger,idempotency_key=key(),merchant='合成%_早餐',account_key='Bank')
    create(ledger,idempotency_key=key(),merchant='合成收入',type='income',category_key='income')
    create(ledger,idempotency_key=key(),merchant='合成其他')
    result=suggest(ledger,'%_');assert len(result)==1 and result[0]['use_count']==3 and result[0]['last_account_key']=='Bank'
    assert [x['merchant'] for x in suggest(ledger,kind='income')]==['合成收入']
    assert suggest(ledger,"' OR 1=1 --")==[]
    with ledger.reading() as c:before=frozen(c)
    suggest(ledger)
    with ledger.reading() as c:assert frozen(c)==before
    with sqlite3.connect(ledger.path) as c:c.execute("UPDATE accounts SET is_active=0 WHERE account_key='Bank'")
    assert suggest(ledger,'%_')==[]
    with sqlite3.connect(ledger.path) as c:c.execute("UPDATE categories SET is_hidden=1 WHERE category_key='food'")
    assert suggest(ledger)==[]

@pytest.mark.parametrize('query',['q=x&type=expense&limit=11','q=&type=expense&limit=5','q=x&type=transfer&limit=5','q=x&type=expense&limit=5&q=y','q=x&type=expense&limit=5&extra=x'])
def test_strict_suggestion_query_and_template_routes(ledger,query):
    with ledger.reading() as c:
        with pytest.raises(ApiError):suggestions(c,query)
    assert route('/api/ledger/portal/templates/create','POST','')==('write','templates','create')
    with pytest.raises(ApiError):route('/api/ledger/portal/templates/create','GET','')
    with pytest.raises(ApiError):read(c,('read','templates',None),'extra=x')


def test_deployer_requires_template_ack_and_explicit_save_evidence(tmp_path):
    import importlib.util,sys
    from pathlib import Path
    root=Path(__file__).resolve().parents[2];sys.path.insert(0,str(root/'scripts/verify-portal'))
    spec=importlib.util.spec_from_file_location('efficiency_deployer',root/'scripts/verify-portal/deploy_owner_update.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    runtime=tmp_path/'runtime';(runtime/'finova_bridge').mkdir(parents=True);(runtime/'finova_bridge/templates.py').touch()
    fields=('efficiency_batch','suggestions','template_create','lost_template_ack_same_key','apply_before_save','offline_template_entry','session_persistence','template_update','open_amount','template_delete')
    proof={'core_tests':385,'unit_tests':62,'engines':{engine:{**dict.fromkeys(fields,True),'phases':20} for engine in ('chromium','webkit')}}
    module.verify_efficiency_proof(runtime,proof)
    for field in fields:
        proof['engines']['webkit'][field]=False
        with pytest.raises(AssertionError):module.verify_efficiency_proof(runtime,proof)
        proof['engines']['webkit'][field]=True


def test_corrupt_template_meta_fails_closed_without_repairing_it(ledger):
    b=body();command(ledger,'create',b)
    with sqlite3.connect(ledger.path) as c:c.execute('UPDATE meta SET value=? WHERE key=?',(json.dumps({'id':b['id'],'name':'壞資料','template':{},'deleted':False,'updated_at':'2026-11-01'}),PREFIX+b['id']))
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError):listing(ledger)
    with ledger.reading() as c:assert frozen(c)==before
