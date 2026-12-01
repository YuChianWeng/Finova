"""Complete query/export behavior on disposable ledgers, including hostile text."""
from datetime import datetime
import csv
import io
import sqlite3
import uuid
from urllib.parse import urlencode

import pytest
from backend.tests.test_owner_v2 import ledger,create
from backend.tests.test_legacy_bridge import templates,frozen
from backend.tests.test_portal_batch import mutation
from backend.tests.test_daily_batch import meta,tagbody,tx,updatebody,entities
from finova_v1.errors import ApiError
from finova_v1.store import TAIPEI
from finova_v2.search import search,safe_cell
from finova_v2.portal import read,route


def key():return 'web:'+str(uuid.uuid4())
def page(store,export=False,**q):
    with store.reading() as c:return search(c,urlencode(dict({'from':'2026-11-01','to':'2026-11-30'},**q)),export=export,now=datetime(2026,12,1,tzinfo=TAIPEI))
def populate(store,n=32):
    return [create(store,idempotency_key=key(),amount=str(i+1),merchant='合成餐點',note='搜尋備註')['transaction'] for i in range(n)]

def test_complete_totals_and_pagination_not_recent_limit(ledger):
    populate(ledger);p=page(ledger)
    assert len(p['rows'])==25 and p['summary']['count']==32 and p['summary']['expense']=='528'
    p2=page(ledger,cursor=p['next_cursor'])
    assert len(p2['rows'])==7 and p2['next_cursor'] is None
    assert p2['coverage']['snapshot']==p['coverage']['snapshot']
    assert len({r['id'] for r in p['rows']+p2['rows']})==32
    csvdata=page(ledger,True,snapshot=p['coverage']['snapshot'])
    assert len(list(csv.reader(io.StringIO(csvdata['csv'].lstrip('\ufeff')))))==33

@pytest.mark.parametrize('change',['insert','update','delete','tagrename'])
def test_snapshot_rejects_changed_pages_and_export(ledger,change):
    tag=tagbody();meta(ledger,'tags','create',tag)
    rows=populate(ledger);p=page(ledger)
    if change=='insert':create(ledger,idempotency_key=key())
    if change=='update':mutation(ledger,rows[-1]['id'],'update',{'expected_version':1,'patch':{'note':'變更'}})
    if change=='delete':mutation(ledger,rows[-1]['id'],'delete',{'expected_version':1})
    if change=='tagrename':meta(ledger,'tags','update',updatebody(entities(ledger,'tags')[0],name='新標籤'))
    for query,export in [({'cursor':p['next_cursor']},False),({'snapshot':p['coverage']['snapshot']},True)]:
        with pytest.raises(ApiError,match='資料'):page(ledger,export,**query)

@pytest.mark.parametrize('q',[{'min':'1.001'},{'max':'NaN'},{'min':'20','max':'1'},{'sort':'sql'},{'from':'2025-01-01'},{'to':'2026-12-02'},{'account':'Invest'},{'tag':'missing'},{'type':'adjustment'},{'currency':'USD'}])
def test_bad_filters_fail_readonly(ledger,q):
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError):page(ledger,**q)
    with ledger.reading() as c:assert frozen(c)==before


def test_filters_literal_keyword_tree_tags_and_exact_minor(ledger):
    with sqlite3.connect(ledger.path) as c:c.execute("INSERT INTO categories(category_key,display_name,parent_category,kind,created_at,updated_at) VALUES('food.lunch','午餐','food','expense','2026-11-01','2026-11-01')")
    tag=tagbody();meta(ledger,'tags','create',tag)
    chosen=create(ledger,idempotency_key=key(),account_key='Bank',category_key='food.lunch',tag_ids=[tag['id']],amount='10.10',merchant='100%_餐點',note='CASE NOTE')['transaction']
    create(ledger,idempotency_key=key(),amount='10.09')
    p=page(ledger,q='%_',account='Bank',category='food',tag=tag['id'],min='10.10',max='10.10',type='expense')
    assert [r['id'] for r in p['rows']]==[chosen['id']] and p['summary']['expense']=='10.1'
    assert page(ledger,q='case note')['summary']['count']==1
    assert page(ledger,q="' OR 1=1 --")['summary']['count']==0


def test_cursor_bound_to_filter_limit_and_signature(ledger):
    populate(ledger);p=page(ledger)
    for q in [{'cursor':p['next_cursor'],'q':'餐點'},{'cursor':p['next_cursor'],'limit':50},{'cursor':p['next_cursor'][:-1]+'z'}]:
        with pytest.raises(ApiError):page(ledger,**q)


def test_transfers_and_fees_not_double_counted_in_income_expense(ledger):
    tx(ledger,fee={'amount':'2.50','category_key':'food'})
    create(ledger,idempotency_key=key(),type='income',category_key='income',amount='10')
    p=page(ledger)
    assert p['summary']=={'count':4,'income':'10','expense':'2.5','net':'7.5','currency':'TWD','decimals':2}


def test_report_scope_includes_interest_unclassified_and_matches_report(ledger):
    rows=populate(ledger,3)
    with sqlite3.connect(ledger.path) as c:
        c.execute("UPDATE transactions SET transaction_type='loan_interest_payment' WHERE id=?",(rows[0]['id'],))
        c.execute('UPDATE transactions SET category_key=NULL WHERE id=?',(rows[1]['id'],))
    p=page(ledger,mode='report',type='expense')
    assert p['summary']['count']==3 and p['summary']['expense']=='6'
    unclassified=page(ledger,mode='report',category='__unclassified__')
    assert [r['id'] for r in unclassified['rows']]==[rows[1]['id']]
    with ledger.reading() as c:report=read(c,('read','report',None),'from=2026-11-01&to=2026-11-30')
    assert report['kpi']['expense']['TWD']==p['summary']['expense']
    assert page(ledger,category='food')['summary']['count']==1


def test_csv_quotes_unicode_and_formula_defense(ledger):
    create(ledger,idempotency_key=key(),merchant='=SUM(1,2)',note='繁體中文,"引號"')
    with sqlite3.connect(ledger.path) as c:c.execute("UPDATE transactions SET note=note || char(10) || '下一行'")
    p=page(ledger,mode='report');data=page(ledger,True,mode='report',snapshot=p['coverage']['snapshot'])
    cells=list(csv.reader(io.StringIO(data['csv'].lstrip('\ufeff'))))
    assert data['csv'].startswith('\ufeff') and len(cells)==2 and len(cells[1])==13
    assert cells[1][8]=="'=SUM(1,2)" and cells[1][9]=="'繁體中文,\"引號\"\n下一行"
    for value in [' =1','\t@x','-2','+SUM(1)','\rfoo']:assert safe_cell(value).startswith("'")


def test_export_requires_snapshot_and_fails_instead_of_truncating(ledger,monkeypatch):
    populate(ledger,3);p=page(ledger)
    with pytest.raises(ApiError):page(ledger,True)
    monkeypatch.setattr('finova_v2.search.MAX_EXPORT',2)
    with pytest.raises(ApiError,match='5,000'):page(ledger,True,snapshot=p['coverage']['snapshot'])
    monkeypatch.setattr('finova_v2.search.MAX_ROWS',2)
    with pytest.raises(ApiError,match='20,000'):page(ledger)


def test_routing_strict_query_keys_duplicates_and_export_mutation_denied(ledger):
    assert route('/api/ledger/portal/search','GET','from=x')==('read','search',None)
    for name in ('search','export'):
        with pytest.raises(ApiError):route('/api/ledger/portal/'+name,'POST','')
    with ledger.reading() as c:
        for suffix in ('&from=2026-11-01','&unexpected=x','&q=','&q=%00'):
            with pytest.raises(ApiError):search(c,'from=2026-11-01&to=2026-11-30'+suffix)


def test_deployer_requires_both_browser_export_and_drilldown_proof(tmp_path):
    import importlib.util
    import sys
    from pathlib import Path
    root=Path(__file__).resolve().parents[2]
    sys.path.insert(0,str(root/'scripts/verify-portal'))
    spec=importlib.util.spec_from_file_location('search_deployer',root/'scripts/verify-portal/deploy_owner_update.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    runtime=tmp_path/'runtime';(runtime/'finova_v2').mkdir(parents=True);(runtime/'finova_v2/search.py').touch()
    proof={'core_tests':353,'unit_tests':58,'engines':{e:{'phases':19,'search_batch':True,'export_all_pages':True,'report_drilldown':True,'search_ledger_unchanged':True,'cross_day_dom_sort':True,'sorted_page_append':True,'negative_net':True,'csv_download_parsed':True} for e in ('chromium','webkit')}}
    module.verify_search_proof(runtime,proof)
    for engine in ('chromium','webkit'):
        for field in ('search_batch','export_all_pages','report_drilldown','search_ledger_unchanged','cross_day_dom_sort','sorted_page_append','negative_net','csv_download_parsed'):
            proof['engines'][engine][field]=False
            with pytest.raises(AssertionError):module.verify_search_proof(runtime,proof)
            proof['engines'][engine][field]=True


@pytest.mark.parametrize('name',['  合成商店  ','\u00a0合成商店\u00a0'])
def test_merchant_drilldown_matches_sqlite_trim_not_unicode_strip(ledger,name):
    t=create(ledger,idempotency_key=key())['transaction']
    with sqlite3.connect(ledger.path) as c:c.execute('UPDATE transactions SET merchant=? WHERE id=?',(name,t['id']))
    with ledger.reading() as c:report=read(c,('read','report',None),'from=2026-11-01&to=2026-11-30')
    merchant=report['merchants'][0]
    p=page(ledger,mode='report',type='expense',merchant=merchant['merchant'])
    assert p['summary']['count']==1 and p['summary']['expense']==merchant['amount']
