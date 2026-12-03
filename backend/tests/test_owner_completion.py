"""Regression coverage for the remaining owner-only Finova workflows."""
import base64
from datetime import datetime,timedelta
import json
import sqlite3

import pytest

from backend.tests.test_account_cleanup import call as cleanup,draft,operations,pair,req,restore
from backend.tests.test_bulk_edit import call as bulk,prepared
from backend.tests.test_card_and_fx import CARD,MONTH,card,foreign,get,post,transfer_body
from backend.tests.test_daily_batch import key,tx
from backend.tests.test_efficiency_batch import body as template_body
from backend.tests.test_legacy_bridge import templates
from backend.tests.test_owner_v2 import create,ledger
from backend.tests.test_planning_q import command,goal,project
from backend.tests.test_portal_batch import mutation
from finova_bridge import trash_maintenance
from finova_v1.errors import ApiError
from finova_v1.store import TAIPEI
from finova_v2.projection import Projection
from ledger_api.integrity import audit

PERIOD={'from':'2026-11-01','to':'2026-11-30'}


def test_original_currency_report_project_detail_and_batch_assignment(ledger):
    usd=foreign(ledger,opening='35')
    project_id=project(ledger)
    receipt=create(ledger,idempotency_key=key(),account_key=usd,currency='USD',amount='5.67',merchant='合成點心')['transaction']
    preview,body=prepared(ledger,'project',project_id,[receipt['id']])
    assert preview['affected']==1
    assert bulk(ledger,'confirm',body)['ids']==[receipt['id']]
    report=get(ledger,'report',currency='USD',**PERIOD)
    assert report['currency']=='USD' and report['kpi']['expense']=={'USD':'5.67'}
    assert report['categories'][0]['amount']=='5.67' and report['merchants'][0]['merchant']=='合成點心'
    detail=get(ledger,'project-detail',id=project_id)
    assert detail['daily'][0]['amount']=={'USD':'5.67'}
    assert get(ledger,'report',currency='USD',exclude_projects='true',**PERIOD)['kpi']['expense']=={}
    assert get(ledger,'search',mode='report',currency='USD',exclude_projects='true',**PERIOD)['rows']==[]
    assert get(ledger,'search',mode='report',currency='USD',**PERIOD)['rows'][0]['id']==receipt['id']
    event=get(ledger,'organization')['batches'][0]['id']
    inputs={'action':'bulk-undo','source':event,'target':''}
    plan=post(ledger,'organization/preview',inputs)
    assert not plan['blockers'],plan
    post(ledger,'organization/confirm',dict(inputs,expected_preview=plan['proof'],confirmation=plan['confirm'],idempotency_key=key()))
    assert get(ledger,'project-detail',id=project_id)['daily']==[]


def test_bank_tsv_roc_date_and_thousands_amount(card):
    data='日期\t項目\t商家\t支出\n115/11/02\t刷卡\t合成店家\t1,572.30\n'
    request={'account':CARD,'month':MONTH,'csv':data,'mapping':{'date':0,'kind':1,'description':2,'amount':3}}
    result=post(card,'cards/preview',request)
    row=result['rows'][0]
    assert (row['date'],row['kind'],row['amount'])==('2026-11-02','charge','1572.3')


def test_debt_open_settle_and_reverse_are_paired_and_never_cashflow(ledger):
    usd=foreign(ledger,opening='50')
    opened=post(ledger,'obligations/open',{'idempotency_key':key(),'kind':'receivable','name':'合成款項','counterparty':'合成對象',
                'account':usd,'amount':'17.25','due':'2026-11-19','occurred_at':'2026-11-07T09:00:00+08:00'})
    item=get(ledger,'obligations')['rows'][0]
    assert item['remaining']=='17.25'
    body={'id':opened['id'],'expected_revision':item['revision'],'account':usd,'amount':'6.35',
          'idempotency_key':key(),'occurred_at':'2026-11-09T09:00:00+08:00'}
    settled=post(ledger,'obligations/settle',body)
    assert post(ledger,'obligations/settle',body)['status']=='duplicate'
    item=get(ledger,'obligations')['rows'][0]
    assert item['remaining']=='10.9'
    with pytest.raises(ApiError):
        post(ledger,'obligations/settle',dict(body,amount='11.01',expected_revision=item['revision'],idempotency_key=key()))
    post(ledger,'obligations/reverse',{'id':opened['id'],'expected_revision':item['revision'],'idempotency_key':key(),
                                    'occurred_at':'2026-11-10T09:00:00+08:00'})
    assert get(ledger,'obligations')['rows'][0]['remaining']=='17.25'
    assert get(ledger,'report',currency='USD',**PERIOD)['kpi']['expense']=={}
    assert get(ledger,'search',account=usd,currency='USD',**PERIOD)['summary']['count']==3
    with ledger.reading() as c:
        original=Projection.detail(c,opened['ids'][0])
        assert original['obligation_id']==opened['id'] and audit(c).ok
        assert c.execute('SELECT count(*) FROM transactions').fetchone()[0]==6
    with pytest.raises(ApiError):
        mutation(ledger,settled['ids'][1],'delete',{'expected_version':1})


def test_record_metadata_is_separate_from_money_and_receipts_follow_restore(ledger):
    receipt=create(ledger,idempotency_key=key(),amount='16.50')['transaction']
    ident=receipt['id']
    extras=get(ledger,'record-extras',id=ident)
    edited={'id':ident,'expected_revision':extras['revision'],'idempotency_key':key(),
            'store':'合成店家','invoice':'AB-12345678','invoice_code':'3456','reward':'1.25'}
    assert post(ledger,'record-extras/edit',edited)['status']=='updated'
    assert post(ledger,'record-extras/edit',edited)['status']=='duplicate'
    extras=get(ledger,'record-extras',id=ident)
    assert extras['store']=='合成店家' and extras['reward']=='1.25'
    photo=base64.b64encode(bytes.fromhex('ffd8ffe00004ffd9')).decode()
    payload={'id':ident,'expected_revision':extras['revision'],'idempotency_key':key(),'data':photo,'label':'合成收據'}
    assert post(ledger,'record-extras/attachment',payload)['status']=='updated'
    file_id=get(ledger,'record-extras',id=ident)['photos'][0]['id']
    assert get(ledger,'receipt-photo',id=ident,photo=file_id)['data']==photo
    mutation(ledger,ident,'delete',{'expected_version':1})
    with pytest.raises(ApiError):get(ledger,'receipt-photo',id=ident,photo=file_id)
    mutation(ledger,ident,'restore',{})
    assert get(ledger,'receipt-photo',id=ident,photo=file_id)['data']==photo
    assert get(ledger,'report',**PERIOD)['kpi']['expense']=={'TWD':'16.5'}


def test_complex_merge_aligns_opening_moves_foreign_counterpart_and_goal(ledger):
    source,target=pair(ledger)
    foreign_key=foreign(ledger)
    with sqlite3.connect(ledger.path) as c:
        c.execute('UPDATE accounts SET opening_date=?,opening_balance_minor=? WHERE account_key=?',('2026-10-01',80000,source))
        c.execute('UPDATE accounts SET opening_date=?,opening_balance_minor=? WHERE account_key=?',('2026-10-12',120000,target))
    goal(ledger,mode='linked_account',account=source,start_amount='0')
    body=transfer_body(foreign_key,from_account_key=source)
    quote=post(ledger,'fx/preview',body)
    event=post(ledger,'fx/confirm',{'transfer':body,'expected_preview':quote['proof']})
    inputs=draft(source,target,'merge-complex',missing_amount='')
    plan=cleanup(ledger,'preview',inputs)
    assert plan['can_confirm'],plan
    assert {'TWD','USD'}=={row['currency'] for row in plan['rows']}
    assert plan['opening']['date']=='2026-10-12' and plan['references'][0]['type']=='goal'
    assert cleanup(ledger,'confirm',req(ledger,inputs))['status']=='updated'
    assert get(ledger,'planning')['goals'][0]['account']==target
    undo=restore(ledger,operations(ledger)['rows'][0])
    assert cleanup(ledger,'confirm',req(ledger,undo))['status']=='restored'
    assert get(ledger,'planning')['goals'][0]['account']==source
    with ledger.reading() as c:
        assert Projection.detail(c,event['legs'][0]['id'])['account']['account_key']==source


def test_group_expiry_and_schedule_gate_are_atomic(ledger):
    transfer=tx(ledger,fee={'amount':'3','category_key':'food'})
    legs=transfer['legs']
    ids=[legs[0]['id'],legs[1]['id'],transfer['fee_id']]
    mutation(ledger,legs[0]['id'],'delete',{'expected_version':1})
    now=datetime.now(TAIPEI)
    with sqlite3.connect(ledger.path) as c:
        c.execute('UPDATE transactions_trash SET purge_after=? WHERE id IN (?,?)',
                  ((now-timedelta(days=1)).isoformat(),*ids[:2]))
    inputs={'action':'purge-groups','source':'','target':''}
    assert post(ledger,'organization/preview',inputs)['rows']==[]
    with sqlite3.connect(ledger.path) as c:
        c.execute('UPDATE transactions_trash SET purge_after=?',((now-timedelta(days=1)).isoformat(),))
    plan=post(ledger,'organization/preview',inputs)
    assert {row['id'] for row in plan['rows']}==set(ids)
    assert get(ledger,'trash-schedule')['enabled'] is False
    settings=get(ledger,'trash-schedule')
    post(ledger,'organization/schedule',{'enabled':True,'hour':0,'confirmation':'啟用到期清理',
                                        'expected_revision':settings['revision'],'idempotency_key':key()})
    with ledger._open(write=True) as c:
        assert trash_maintenance.run(c,now,lambda:None)['rows']==3
        assert trash_maintenance.run(c,now,lambda:None) is None
        assert c.execute('SELECT count(*) FROM transactions_trash').fetchone()[0]==0
        assert c.execute("SELECT count(*) FROM transaction_history WHERE action='purge'").fetchone()[0]==3


def test_template_project_and_recurring_month_end_reminders(ledger):
    p=project(ledger)
    template=template_body()
    template['template']['project_id']=p
    assert post(ledger,'templates/create',template)['status']=='created'
    assert get(ledger,'templates')['rows'][0]['template']['project_id']==p
    command(ledger,'rule',id=None,name='合成月底提醒',kind='expense',account='Wallet',category='food',amount='2.34',
            frequency='monthly',interval=1,start='2026-11-01',end=None,time='08:00',active=True,note=None,weekday=None,monthday=31)
    rule=get(ledger,'planning')['rules'][0]
    assert (rule['monthday'],rule['next'])==(31,'2026-11-30')
    notifications=get(ledger,'reminders')
    assert any(row['kind']=='recurring' for row in notifications['rows'])
    command(ledger,'reminder-settings',notifications['revision'],reconcile_days=12,card_days=5)
    assert get(ledger,'reminders')['settings']=={'reconcile_days':12,'card_days':5}
