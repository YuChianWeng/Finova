"""End-to-end owner operations on disposable original-currency accounts."""
import sqlite3
from urllib.parse import urlencode

import pytest

from backend.tests.test_bulk_edit import call as bulk,prepared
from backend.tests.test_card_and_fx import CARD,MONTH,card,foreign,get,post
from backend.tests.test_category_structure import category
from backend.tests.test_daily_batch import key,meta,tagbody
from backend.tests.test_efficiency_batch import body as template_body
from backend.tests.test_legacy_bridge import templates
from backend.tests.test_organization import call as organize
from backend.tests.test_owner_v2 import create,ledger
from backend.tests.test_planning_q import budgets,command,goal,project,recurring
from backend.tests.test_portal_batch import mutation
from finova_v1.errors import ApiError
from finova_v2.projection import Projection
from ledger_api.integrity import audit


PERIOD={'from':'2026-11-01','to':'2026-11-30'}


def record(store,account,**changes):
    body={'idempotency_key':key(),'currency':'USD','account_key':account,'amount':'3.47'}|changes
    return create(store,**body)


def test_foreign_entry_replay_search_report_planning_and_restore(ledger):
    account=foreign(ledger,opening='25')
    request={'idempotency_key':key(),'account_key':account,'currency':'USD','amount':'4.37'}
    command(ledger,'budget',month='2026-11',currency='USD',category=None,amount='20',rollover=False)
    command(ledger,'budget',month='2026-11',currency='USD',category='food',amount='8',rollover=False)
    goal(ledger,mode='linked_account',currency='USD',account=account,start_amount='0')
    row=create(ledger,**request)['transaction']
    assert (row['amount']['currency'],row['amount']['amount'])==('USD','4.37')
    assert create(ledger,**request)=={'status':'duplicate','transaction':row}
    with pytest.raises(ApiError) as error:
        create(ledger,**(request|{'amount':'4.38'}))
    assert error.value.code=='IDEMPOTENCY_CONFLICT'
    with pytest.raises(ApiError):
        mutation(ledger,row['id'],'update',{'expected_version':1,'patch':{'account_key':'Bank'}})
    mutation(ledger,row['id'],'update',{'expected_version':1,'patch':{'amount':'7.62'}})
    assert get(ledger,'report',**PERIOD)['kpi']['expense']['USD']=='7.62'
    search=get(ledger,'search',currency='USD',**PERIOD)
    assert search['summary']['expense']=='7.62'
    csv=get(ledger,'export',currency='USD',snapshot=search['coverage']['snapshot'],**PERIOD)
    assert 'USD,7.62' in csv['csv']
    assert budgets(ledger,currency='USD')['total_used']=='7.62'
    assert [line['used'] for line in budgets(ledger,currency='USD')['lines']]==['7.62','7.62']
    assert get(ledger,'planning')['goals'][0]['current']=='17.38'
    with ledger.reading() as c:
        assert Projection.detail(c,row['id'])['version']==2
        assert Projection().history.page(c,urlencode(PERIOD))['rows'][0]['id']==row['id']
        assert Projection.catalog(c)['frequent']['recent_expense_categories']==['food']
    mutation(ledger,row['id'],'delete',{'expected_version':2})
    assert get(ledger,'trash')['rows'][0]['currency']=='USD'
    assert budgets(ledger,currency='USD')['total_used']=='0'
    mutation(ledger,row['id'],'restore',{})
    assert budgets(ledger,currency='USD')['total_used']=='7.62'
    assert get(ledger,'planning')['goals'][0]['current']=='17.38'


def test_whole_minor_currency_edits_and_precision_check(ledger):
    account=foreign(ledger,currency='JPY',opening='500')
    with pytest.raises(ApiError) as error:
        record(ledger,account,currency='JPY',amount='41.0')
    assert error.value.code=='AMOUNT_PRECISION'
    with pytest.raises(ApiError):
        record(ledger,account,currency='USD',amount='41')
    row=record(ledger,account,type='income',category_key='income',currency='JPY',amount='41')['transaction']
    mutation(ledger,row['id'],'update',{'expected_version':1,'patch':{'note':'合成異動'}})
    assert get(ledger,'search',currency='JPY',**PERIOD)['summary']['income']=='41'
    with ledger.reading() as c:
        assert tuple(c.execute('SELECT currency,amount_minor,signed_amount_minor FROM transactions').fetchone())==('JPY',41,41)


def test_foreign_template_and_confirmed_rule_use_same_currency(ledger):
    account=foreign(ledger,opening='25')
    request=template_body()
    request['template'].update(account_key=account,currency='USD',amount='2.77')
    assert post(ledger,'templates/create',request)['status']=='created'
    template=get(ledger,'templates')['rows'][0]
    assert template['available'] and template['template']['currency']=='USD'
    recorded=create(ledger,idempotency_key=key(),**template['template'])['transaction']
    assert recorded['amount']['amount']=='2.77'
    rule_id=recurring(ledger,account=account,amount='3.14',start='2026-11-01',end='2026-11-01')
    rule=get(ledger,'planning')['rules'][0]
    assert rule['due'] and rule['template']['currency']=='USD'
    receipt=dict(id=rule_id,due=rule['next'],expected_revision=rule['revision'],idempotency_key=key())
    assert post(ledger,'planning/rule-confirm',receipt)['status']=='updated'
    assert post(ledger,'planning/rule-confirm',receipt)['status']=='duplicate'
    assert budgets(ledger,currency='USD')['total_used']=='5.91'
    with ledger.reading() as c:
        assert tuple(c.execute('SELECT currency,amount_minor FROM transactions WHERE recurring_rule_id=?',(rule_id,)).fetchone())==('USD',314)
        assert audit(c).ok


def test_batch_original_currency_totals_and_move_delete_restore(ledger):
    usd=foreign(ledger,opening='25')
    with sqlite3.connect(ledger.path) as c:
        c.execute("UPDATE accounts SET currency='USD' WHERE account_key='Second'")
    foreign_tx=record(ledger,usd)['transaction']['id']
    twd_tx=create(ledger,idempotency_key=key(),amount='11.29')['transaction']['id']
    with pytest.raises(ApiError):
        prepared(ledger,'move','Second',[foreign_tx,twd_tx])
    tag=tagbody()
    meta(ledger,'tags','create',tag)
    new_category=category(ledger,'合成新分類')
    for action,value in [('add-tag',tag['id']),('remove-tag',tag['id']),('category',new_category),('move','Second')]:
        _,request=prepared(ledger,action,value,[foreign_tx])
        assert bulk(ledger,'confirm',request)['ids']==[foreign_tx]
    plan,request=prepared(ledger,'delete','',[foreign_tx,twd_tx])
    assert plan['totals_by_currency']=={'USD':{'income':'0','expense':'3.47'},'TWD':{'income':'0','expense':'11.29'}}
    assert 'totals' not in plan
    bulk(ledger,'confirm',request)
    _,request=prepared(ledger,'restore','',[foreign_tx,twd_tx])
    bulk(ledger,'confirm',request)
    with ledger.reading() as c:
        assert tuple(c.execute('SELECT account_key,currency,amount_minor,category_key FROM transactions WHERE id=?',(foreign_tx,)).fetchone())==(
            'Second','USD',347,new_category)
        assert audit(c).ok


@pytest.mark.parametrize('policy,amount',[('keep-target',4900),('use-source',3700)])
def test_category_merge_moves_children_aliases_and_resolves_budget_conflicts(ledger,policy,amount):
    source=category(ledger,'合成來源分類')
    target=category(ledger,'合成目標分類')
    child=category(ledger,'合成子分類',parent=source)
    project_id=project(ledger)
    with sqlite3.connect(ledger.path) as c:
        c.execute('INSERT INTO category_aliases VALUES(?,?,?)',('合成別名',source,'2026-10-01'))
    for group,value in [(source,'37'),(target,'49')]:
        command(ledger,'budget',month='2026-11',currency='USD',category=group,amount=value,rollover=False)
        revision=get(ledger,'planning')['projects'][0]['revision']
        command(ledger,'project-budget',revision,id=project_id,currency='USD',category=group,amount=value)
    command(ledger,'budget',month='2026-12',currency='USD',category=source,amount='67',rollover=True)
    body={'action':'category-merge','source':source,'target':target}
    blocked=organize(ledger,'preview',body)
    assert blocked['budget_conflicts']==2 and blocked['blockers']
    assert {'alias','child','budget'}=={item['type'] for item in blocked['refs']}
    body['budget_policy']=policy
    plan=organize(ledger,'preview',body)
    assert not plan['blockers']
    request=dict(body,expected_preview=plan['proof'],confirmation=plan['confirm'],idempotency_key=key())
    assert organize(ledger,'confirm',request)['status']=='updated'
    assert organize(ledger,'confirm',request)['status']=='duplicate'
    with ledger.reading() as c:
        assert c.execute('SELECT parent_category FROM categories WHERE category_key=?',(child,)).fetchone()[0]==target
        assert c.execute('SELECT category_key FROM category_aliases').fetchone()[0]==target
        assert [tuple(row) for row in c.execute('SELECT category_key,amount_minor FROM budgets ORDER BY effective_from')]==[(target,amount),(target,6700)]
        assert tuple(c.execute('SELECT category_key,amount_minor FROM project_budgets').fetchone())==(target,amount)
        assert audit(c).ok


def test_statement_mapping_reordered_labeled_and_confirmed(card):
    path='cards/preview'
    csv='扣款金額,補充,交易商家,交易分類,銀行入帳日\n4.37,,合成消費,刷卡,2026-11-02\n-2.13,,合成退款,退刷,2026-11-03\n'
    body={'account':CARD,'month':MONTH,'csv':csv}
    assert post(card,path,body|{'mapping':None})['columns'][0]=='扣款金額'
    mapping={'amount':0,'description':2,'kind':3,'date':4}
    with pytest.raises(ApiError):
        post(card,path,body|{'mapping':mapping|{'amount':2}})
    mapped=body|{'mapping':mapping}
    plan=post(card,path,mapped)
    assert [(row['kind'],row['amount']) for row in plan['rows']]==[('charge','4.37'),('refund','-2.13')]
    request=mapped|{'expected_revision':plan['proof'],'idempotency_key':key()}
    with pytest.raises(ApiError):
        post(card,'cards/import',request|{'mapping':mapping|{'description':1}})
    assert post(card,'cards/import',request)['lines'][0]['name']=='合成消費'
    assert len(post(card,'cards/import',request)['lines'])==2
    reordered=body|{'csv':'amount,kind,date,description\n4.37,charge,2026-11-02,合成消費\n'}
    assert post(card,path,reordered)['rows'][0]['amount']=='4.37'
