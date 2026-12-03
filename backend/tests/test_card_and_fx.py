"""Schema-preserving owner card/FX workflows against an isolated real ledger."""
from contextlib import nullcontext
from datetime import datetime
import sqlite3
from urllib.parse import urlencode

import pytest

from backend.tests.test_daily_batch import key, tx
from backend.tests.test_owner_v2 import create,ledger
from backend.tests.test_legacy_bridge import templates
from backend.tests.test_portal_batch import mutation
from finova_v1.errors import ApiError
from finova_v1.store import TAIPEI
from finova_v2.portal import read, report, route
from finova_v2.projection import Projection
from ledger_api.integrity import audit

CARD='Second'
START='2026-10-21'
DAY='2026-11-02'
MONTH='2026-11'


@pytest.fixture
def card(ledger):
    with sqlite3.connect(ledger.path) as c:
        c.execute("""UPDATE accounts SET account_group='credit_card',is_debt=1,statement_day=20,due_day=5,
                   opening_date=?,opening_balance_minor=0 WHERE account_key=?""",(START,CARD))
    return ledger


def post(store,path,body):
    return store.mutate(route('/api/ledger/portal/'+path,'POST',''),body,lambda:None,nullcontext)


def get(store,path,**query):
    encoded=urlencode(query)
    with store.reading() as c:
        return read(c,route('/api/ledger/portal/'+path,'GET',encoded),encoded)


def charge(store,amount='100',day=DAY,**kw):
    return create(store,idempotency_key=key(),account_key=CARD,amount=amount,
                  occurred_at=day+'T09:00:00+08:00',**kw)['transaction']


def refund(store,row,amount='30',day='2026-11-08',**changes):
    request=dict(charge_id=row['id'],expected_version=row['version'],idempotency_key=key(),
                 amount=amount,occurred_at=day+'T10:00:00+08:00',note=None)|changes
    return post(store,'cards/refund',request)


def transfer_body(account,**kw):
    return dict(type='transfer',idempotency_key=key(),from_account_key='Bank',to_account_key=account,
                amount_out='600',amount_in='20.25',occurred_at=DAY+'T12:00:00+08:00',
                fee={'amount':'5','category_key':'food'})|kw


def foreign(store,opening='12.00',currency='USD'):
    return post(store,'fx/account',{'name':'合成外幣帳戶 '+currency,'idempotency_key':key(),'currency':currency,
                                  'opening_date':START,'opening':opening})['id']


def test_card_refund_is_linked_nets_category_and_guards_charge_lifecycle(card):
    row=charge(card)
    key1=key()
    credit=refund(card,row,idempotency_key=key1)
    assert refund(card,row,idempotency_key=key1)=={'status':'duplicate','id':credit['id']}
    with pytest.raises(ApiError):refund(card,row,amount='70.01')
    with pytest.raises(ApiError):mutation(card,row['id'],'delete',{'expected_version':1})
    with card.reading() as c:
        item=Projection.detail(c,credit['id'])
        assert item['card_refund_of']==row['id'] and item['direction']=='in' and audit(c).ok
        data=report(c,'from=2026-11-01&to=2026-11-30',now=datetime(2026,12,2,tzinfo=TAIPEI))
        assert data['kpi']['expense']['TWD']=='70'
        assert data['categories'][0]['amount']=='70'
        assert next(r for r in data['series'] if r['date']=='2026-11-08')['expense']=='-30'
    rows=get(card,'search',**{'from':'2026-11-01','to':'2026-11-30','category':'food','type':'expense'})
    assert rows['summary']['expense']=='70' and len(rows['rows'])==2
    mutation(card,credit['id'],'delete',{'expected_version':1})
    full=refund(card,row,amount='100')
    with pytest.raises(ApiError):mutation(card,credit['id'],'restore',{})
    mutation(card,full['id'],'delete',{'expected_version':1})
    mutation(card,credit['id'],'restore',{})
    with card.reading() as c:assert Projection.detail(c,credit['id'])['card_refund_of']==row['id']


def test_statement_carry_split_payments_close_date_and_overpayment(card):
    row=charge(card)
    refund(card,row)
    charge(card,'45','2026-11-20')
    charge(card,'10','2026-11-21')
    for amount,day in (('75','2026-11-22'),('55','2026-11-23')):
        tx(card,type='credit_card_payment',to_account_key=CARD,amount_out=amount,occurred_at=day+'T10:00:00+08:00')
    november=get(card,'card-statement',account=CARD,month=MONTH)
    assert (november['start'],november['end'],november['due'])==(START,'2026-11-20','2026-12-05')
    s=november['summary']
    assert (s['charge'],s['refund'],s['due_amount'],s['paid_after_close'],s['remaining'],s['credit'])==('145','30','115','115','0','5')
    december=get(card,'card-statement',account=CARD,month='2026-12')
    assert december['summary']['charge']=='10' and december['summary']['payment']=='130'


def test_csv_preview_match_duplicate_difference_and_finalization(card):
    first=charge(card)
    wrong=charge(card,'101')
    text=f'date,kind,description,amount\n{DAY},charge,"列一,逗號",100\n{DAY},charge,"列一,逗號",100\n'
    inputs={'account':CARD,'month':MONTH,'csv':text}
    plan=post(card,'cards/preview',inputs)
    assert [line['duplicate'] for line in plan['rows']]==[False,True]
    assert not get(card,'card-statement',account=CARD,month=MONTH)['lines']
    request=dict(inputs,expected_revision=plan['proof'],idempotency_key=key())
    state=post(card,'cards/import',request)
    assert post(card,'cards/import',request)==state
    assert state['difference']=='200'
    def change(action,state,**kw):
        return post(card,'cards/'+action,dict(account=CARD,month=MONTH,idempotency_key=key(),expected_revision=state['revision'],**kw))
    bad=change('match',state,line=1,transaction=wrong['id'])
    assert bad['lines'][0]['state']=='difference'
    with pytest.raises(ApiError):change('finalize',bad)
    state=change('unmatch',bad,line=1)
    state=change('match',state,line=1,transaction=first['id'])
    with pytest.raises(ApiError):change('match',state,line=2,transaction=first['id'])
    state=change('ignore',state,line=2)
    done=change('finalize',state)
    assert done['finalized'] and done['difference']=='0'
    with pytest.raises(ApiError):mutation(card,first['id'],'delete',{'expected_version':1})
    state=change('reopen',done)
    state=change('unmatch',state,line=1)
    assert not state['finalized']


def test_fx_quote_commits_original_currencies_and_group_lifecycle(ledger):
    account=foreign(ledger)
    body=transfer_body(account)
    with pytest.raises(ApiError):post(ledger,'transfers',body)
    quote=post(ledger,'fx/preview',body)
    assert (quote['currency_out'],quote['currency_in'],quote['rate'],quote['fee'])==('TWD','USD','0.03375','5')
    with pytest.raises(ApiError):post(ledger,'fx/confirm',{'transfer':dict(body,amount_in='10'),'expected_preview':quote['proof']})
    request={'transfer':body,'expected_preview':quote['proof']}
    created=post(ledger,'fx/confirm',request)
    assert post(ledger,'fx/confirm',request)['status']=='duplicate'
    legs=created['legs']
    assert [(t['amount']['currency'],t['amount']['amount']) for t in legs]==[('TWD','600'),('USD','20.25')]
    assert next(a for a in get(ledger,'fx')['accounts'] if a['id']==account)['balance']=='32.25'
    mutation(ledger,legs[1]['id'],'update',{'expected_version':1,'patch':{'amount_out':'610','amount_in':'21','fee_amount':'6'}})
    mutation(ledger,legs[1]['id'],'delete',{'expected_version':2})
    with ledger.reading() as c:
        assert c.execute('SELECT COUNT(*) FROM transactions_trash').fetchone()[0]==3
    assert next(a for a in get(ledger,'fx')['accounts'] if a['id']==account)['balance']=='12'
    mutation(ledger,legs[0]['id'],'restore',{})
    assert next(a for a in get(ledger,'fx')['accounts'] if a['id']==account)['balance']=='33'
    with ledger.reading() as c:
        assert Projection.detail(c,legs[1]['id'])['transfer']['fee']['amount']=='6'
        assert audit(c).ok
    with pytest.raises(ApiError):post(ledger,'fx/confirm',request)


def test_fx_currency_precision_and_foreign_fee(ledger):
    yen=foreign(ledger,'800','JPY')
    request=transfer_body('Bank',from_account_key=yen,amount_out='100',amount_in='23.45')
    with pytest.raises(ApiError):post(ledger,'fx/preview',dict(request,amount_out='100.01'))
    quote=post(ledger,'fx/preview',request)
    result=post(ledger,'fx/confirm',{'transfer':request,'expected_preview':quote['proof']})
    assert result['legs'][0]['transfer']['fee']['currency']=='JPY'
    assert next(a for a in get(ledger,'fx')['accounts'] if a['id']==yen)['balance']=='695'
