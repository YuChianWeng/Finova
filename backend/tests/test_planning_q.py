"""Owner planning and recurring confirmation over a disposable schema-2 ledger."""
import sqlite3
from urllib.parse import urlencode

import pytest

from backend.tests.test_card_and_fx import get,post,refund
from backend.tests.test_daily_batch import key
from backend.tests.test_legacy_bridge import templates
from backend.tests.test_owner_v2 import create,ledger
from backend.tests.test_portal_batch import mutation
from finova_v1.errors import ApiError


def command(store,action,revision=None,**values):
    return post(store,'planning/'+action,dict(expected_revision=revision,idempotency_key=key(),**values))


def project(store,**options):
    fields=dict(id=None,name='合成旅行',start='2026-10-01',end='2026-12-31',
                status='planned',count_monthly=False,note=None)|options
    return command(store,'project',**fields)['id']


def spend(store,amount='80',date='2026-11-02',**kw):
    return create(store,idempotency_key=key(),amount=amount,occurred_at=date+'T09:00:00+08:00',**kw)['transaction']


def budgets(store,month='2026-11',currency='TWD'):
    return get(store,'budget',month=month,currency=currency)


def test_monthly_budget_version_rollover_and_warning_boundaries(ledger):
    command(ledger,'budget',month='2026-10',currency='TWD',category=None,amount='100',rollover=True)
    spend(ledger,'20','2026-10-31')
    spend(ledger,'144')
    november=budgets(ledger)
    row=november['lines'][0]
    assert (row['carry'],row['limit'],row['status'])==('80','180','warning')
    spend(ledger,'36')
    assert budgets(ledger)['lines'][0]['status']=='over'
    args=dict(month='2026-11',currency='TWD',category=None,amount='200',rollover=False)
    command(ledger,'budget',row['revision'],**args)
    with pytest.raises(ApiError) as error:command(ledger,'budget',row['revision'],**args)
    assert error.value.code=='VERSION_CONFLICT'
    override=budgets(ledger)['lines'][0]
    assert override['limit']=='200'
    command(ledger,'budget-remove',override['revision'],month='2026-11',currency='TWD',category=None)
    assert budgets(ledger)['lines'][0]['limit']=='180'


@pytest.mark.parametrize('category',[None,'food'])
def test_new_budget_at_later_month_keeps_inherited_setting_and_rejects_overwrite(ledger,category):
    settings=dict(currency='TWD',category=category,amount='300',rollover=False)
    command(ledger,'budget',month='2026-11',**settings)
    spend(ledger,'243')
    original=budgets(ledger)['lines'][0]
    inherited=budgets(ledger,'2026-12')['lines'][0]
    assert inherited['effective_month']=='2026-11'
    assert inherited['revision']==original['revision']

    request=dict(settings,month='2026-12',rollover=True,expected_revision=None,idempotency_key=key())
    assert post(ledger,'planning/budget',request)['status']=='updated'
    assert post(ledger,'planning/budget',request)['status']=='duplicate'
    current=budgets(ledger,'2026-12')['lines'][0]
    assert (current['effective_month'],current['base'],current['carry'],current['limit'])==('2026-12','300','57','357')
    assert budgets(ledger)['lines']==[original]

    for revision in (None,inherited['revision']):
        with pytest.raises(ApiError) as error:
            post(ledger,'planning/budget',dict(request,amount='900',expected_revision=revision,idempotency_key=key()))
        assert error.value.code=='VERSION_CONFLICT'
    assert budgets(ledger,'2026-12')['lines']==[current]


def test_project_budget_membership_refund_and_disjoint_monthly_usage(ledger):
    p=project(ledger)
    with sqlite3.connect(ledger.path) as c:
        c.execute("UPDATE accounts SET account_group='credit_card',is_debt=1 WHERE account_key='Second'")
    charge=spend(ledger,'100',account_key='Second',project_id=p)
    assert refund(ledger,charge,'30')['status']=='created'
    ordinary=spend(ledger,'25')
    assert budgets(ledger)['total_used']=='25'
    view=get(ledger,'planning')['projects'][0]
    assert view['spent']=={'TWD':'70'}
    command(ledger,'project-budget',view['revision'],id=p,currency='TWD',category='food',amount='80')
    line=get(ledger,'planning')['projects'][0]['lines'][0]
    assert (line['used'],line['remaining'],line['status'])==('70','10','warning')
    command(ledger,'project-budget',line['revision'],id=p,currency='JPY',category=None,amount='123')
    assert [r['currency'] for r in get(ledger,'planning')['projects'][0]['lines']]==['JPY','TWD']
    with pytest.raises(ApiError):spend(ledger,'10','2026-09-30',project_id=p)
    with pytest.raises(ApiError):mutation(ledger,charge['id'],'update',{'expected_version':1,'patch':{'project_id':None}})
    mutation(ledger,ordinary['id'],'update',{'expected_version':1,'patch':{'project_id':p}})
    search=get(ledger,'search',**{'from':'2026-11-01','to':'2026-11-30','project':p})
    assert search['summary']['expense']=='95' and len(search['rows'])==3
    row=get(ledger,'planning')['projects'][0]
    command(ledger,'project',row['revision'],id=p,name=row['name'],start=row['start'],end=row['end'],
            status='planned',count_monthly=True,note=None)
    assert budgets(ledger)['total_used']=='95'


def test_project_expense_lost_ack_keeps_assignment_and_key(ledger):
    p=project(ledger)
    body=dict(idempotency_key=key(),project_id=p)
    receipt=create(ledger,**body)
    retry=create(ledger,**body)
    assert retry['status']=='duplicate' and receipt['transaction']['project']['project_id']==p
    with pytest.raises(ApiError) as error:create(ledger,**(body|{'project_id':None}))
    assert error.value.code=='IDEMPOTENCY_CONFLICT'


def goal(store,**options):
    fields=dict(id=None,name='緊急準備金',currency='TWD',target='1000',start_amount='100',start='2026-11-01',
                deadline='2027-06-01',mode='manual',account=None,status='active',note=None)|options
    return command(store,'goal',**fields)['id']


def test_manual_savings_does_not_create_financial_entries(ledger):
    g=goal(ledger)
    initial=get(ledger,'planning')['goals'][0]
    request=dict(id=g,date='2026-11-02',amount='300',note='存入',idempotency_key=key(),expected_revision=initial['revision'])
    assert post(ledger,'planning/goal-entry',request)['status']=='updated'
    assert post(ledger,'planning/goal-entry',request)['status']=='duplicate'
    updated=get(ledger,'planning')['goals'][0]
    with pytest.raises(ApiError):command(ledger,'goal-entry',updated['revision'],id=g,date='2026-11-01',amount='-101',note=None)
    command(ledger,'goal-entry',updated['revision'],id=g,date='2026-11-03',amount='-25',note=None)
    result=get(ledger,'planning')['goals'][0]
    assert result['current']=='375' and result['remaining']=='625'
    with ledger.reading() as c:
        assert c.execute('SELECT count(*) FROM transactions').fetchone()[0]==0
        assert c.execute('SELECT count(*) FROM savings_goal_entries').fetchone()[0]==2


def test_linked_savings_requires_real_opening_and_traces_balance(ledger):
    with pytest.raises(ApiError):goal(ledger,mode='linked_account',account='Bank',start_amount='0')
    with sqlite3.connect(ledger.path) as c:
        c.execute("UPDATE accounts SET opening_date='2026-11-01',opening_balance_minor=90000 WHERE account_key='Bank'")
    g=goal(ledger,mode='linked_account',account='Bank',start_amount='0')
    spend(ledger,'25',account_key='Bank')
    result=get(ledger,'planning')['goals'][0]
    assert (result['current'],result['remaining'])==('875','125')
    with pytest.raises(ApiError):command(ledger,'goal-entry',result['revision'],id=g,date='2026-11-03',amount='10',note=None)


def recurring(store,**options):
    fields=dict(id=None,name='合成訂閱',kind='expense',account='Wallet',category='food',amount='39.25',frequency='monthly',
                interval=1,start='2026-10-31',end=None,time='08:00',active=True,note=None)|options
    return command(store,'rule',**fields)['id']


def test_recurring_month_end_skip_explicit_confirmation_and_same_key(ledger):
    rid=recurring(ledger)
    state=get(ledger,'planning')['rules'][0]
    assert state['next']=='2026-10-31' and state['due']
    with ledger.reading() as c:assert c.execute('SELECT count(*) FROM transactions').fetchone()[0]==0
    command(ledger,'rule-skip',state['revision'],id=rid,due=state['next'])
    state=get(ledger,'planning')['rules'][0]
    assert state['next']=='2026-11-30'
    body=dict(id=rid,due=state['next'],expected_revision=state['revision'],idempotency_key=key())
    assert post(ledger,'planning/rule-confirm',body)['status']=='updated'
    assert post(ledger,'planning/rule-confirm',body)['status']=='duplicate'
    with pytest.raises(ApiError):post(ledger,'planning/rule-confirm',body|{'idempotency_key':key()})
    with ledger.reading() as c:
        actual=c.execute('SELECT recurring_rule_id,date,amount_minor FROM transactions').fetchall()
        assert list(map(tuple,actual))==[(rid,'2026-11-30',3925)]
    state=get(ledger,'planning')['rules'][0]
    assert state['next']=='2026-12-31' and not state['due']
    with pytest.raises(ApiError):command(ledger,'rule-confirm',state['revision'],id=rid,due=state['next'])
