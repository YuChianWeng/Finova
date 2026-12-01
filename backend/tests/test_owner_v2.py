"""Same owner Store and real core, synthetic schema with real v1 migration."""
from contextlib import nullcontext
from pathlib import Path
import shutil
import sqlite3
from urllib.parse import urlencode

import pytest

from finova_v1.errors import ApiError
from finova_v2.store import Store
from finova_v2.projection import Projection,SCOPE
from finova_bridge.web_transaction import parse
from backend.tests.test_legacy_bridge import templates,payload,frozen


@pytest.fixture
def ledger(tmp_path,templates):
    p=tmp_path/'owner.db'
    shutil.copyfile(templates['empty'],p)
    with sqlite3.connect(p) as c:
        c.execute("UPDATE accounts SET account_group=CASE account_key WHEN 'Wallet' THEN 'cash' WHEN 'Second' THEN 'bank' WHEN 'Bank' THEN 'bank' ELSE 'investment' END")
        c.execute('PRAGMA journal_mode=WAL')
    result=Store(p)
    result.validate()
    return result


def create(store,**body):
    return store.create(parse(payload(**body)),lambda:None,nullcontext)


@pytest.mark.parametrize('kind,category,account,group,direction',[
    ('expense','food','Wallet','cash','out'),('expense','food','Bank','bank','out'),
    ('income','income','Bank','bank','in'),('income','income','Wallet','cash','in')])
def test_live_contract_receipt_and_retry(ledger,kind,category,account,group,direction):
    body={'type':kind,'category_key':category,'account_key':account}
    result=create(ledger,**body)
    assert result['status']=='created'
    t=result['transaction']
    assert (t['type'],t['direction'],t['account']['group'],t['amount']['amount'])==(kind,direction,group,'73.2')
    with ledger.reading() as c: before=frozen(c)
    retry=create(ledger,**body)
    assert retry['status']=='duplicate' and retry['transaction']==t
    with ledger.reading() as c: assert frozen(c)==before


def test_income_and_bank_visible_in_catalog_recents_history_and_detail(ledger):
    projection=Projection()
    expense=create(ledger,account_key='Bank')
    income=create(ledger,type='income',category_key='income',account_key='Second',idempotency_key='web:11111111-1111-1111-1111-111111111111')
    with ledger.reading() as c:
        cat=projection.catalog(c)
        assert {a['group'] for a in cat['accounts']}=={'cash','bank'}
        assert {x['kind'] for x in cat['categories']}=={'expense','income'}
        assert {r['type'] for r in projection.recent(c)['rows']}=={'expense','income'}
        assert [r['type'] for r in projection.recent(c,query='limit=25&types=expense')['rows']]==['expense']
        assert projection.detail(c,income['transaction']['id'])==income['transaction']
        page=projection.history.page(c,urlencode({'from':'2026-11-01','to':'2026-11-30'}))
        assert page['coverage']['scope']==SCOPE and len(page['rows'])==2
        assert all(r['balance_after'] is None for r in page['rows'])


@pytest.mark.parametrize('body',[
    {'type':'income','category_key':'food'},{'type':'expense','category_key':'income'},
    {'account_key':'Invest'},{'account_key':'Foreign','currency':'USD'},{'type':'transfer'},
    {'tag_ids':['unexpected']},{'project_id':'project'}])
def test_unopened_capabilities_and_category_mismatch_do_not_write(ledger,body):
    with ledger.reading() as c: before=frozen(c)
    with pytest.raises(ApiError): create(ledger,**body)
    with ledger.reading() as c: assert frozen(c)==before


def test_new_scope_caps_do_not_expose_future_writes():
    caps=Projection.capabilities()
    assert caps['schema_version']==2
    assert caps['features']['income_create'] and caps['features']['bank_expense_create']
    assert caps['features']['transfer_create'] and caps['features']['transaction_update']
    assert caps['features']['account_balance'] and not caps['features']['bulk_write']


def test_two_level_expense_classification(ledger):
    with sqlite3.connect(ledger.path) as c:
        c.execute("INSERT INTO categories(category_key,display_name,parent_category,kind,created_at,updated_at) VALUES('food.lunch','合成午餐分類','food','expense','2026-11-01T12:00:00+08:00','2026-11-01T12:00:00+08:00')")
    result=create(ledger,category_key='food.lunch')
    assert result['transaction']['category']['sub']['category_key']=='food.lunch'
