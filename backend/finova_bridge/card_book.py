"""Card refunds share the ledger's atomic writer and retain their charge links."""
from datetime import datetime
from decimal import Decimal
import json

from finance_core import accounts_write as a, write as w
from finance_core.metadata_write import KEY
from finova_v1.store import SAFE_ID_MAX, visible_text
from .web_transaction import choices

REFUND_EVENT = 'finance_card_refund'
MATCH_PREFIX = 'finova.card-match.v1:'


def refund_of(c,row):
    if row['transaction_type']!='adjustment' or row['raw_event_id'] is None:
        return None
    found=c.execute('SELECT payload_json FROM raw_events WHERE id=? AND event_type=?',
                    (row['raw_event_id'],REFUND_EVENT)).fetchone()
    return json.loads(found[0])['charge_id'] if found else None


def card_account(c,key,*,archived=False):
    accounts,_=choices(c,readable=archived,cards=True)
    if not isinstance(key,str) or key not in accounts:
        w._invalid('account','請選擇可用的台幣信用卡')
    card=a.account(c,key)
    if card['account_group']!='credit_card':
        w._invalid('account','請選擇台幣信用卡')
    return card


def refunded(c,charge_id,exclude=None):
    return sum(row[0] for row in c.execute("""
        SELECT t.amount_minor FROM transactions t JOIN raw_events r ON r.id=t.raw_event_id
        WHERE r.event_type=? AND json_extract(r.payload_json,'$.charge_id')=? AND t.id IS NOT ?
        """,(REFUND_EVENT,charge_id,exclude)))


def charge_for_refund(c,charge_id,amount,occurred,*,exclude=None,archived=False):
    charge=w._fetch_transaction(c,charge_id)
    if (not charge or charge['transaction_type']!='expense' or charge['currency']!='TWD'
            or charge['status']!='confirmed' or charge['fee_of_transaction_id'] is not None
            or charge['recurring_rule_id'] is not None
            or type(charge['amount_minor']) is not int or charge['category_key'] is None):
        w._invalid('charge','請選擇可退款的原信用卡刷卡紀錄')
    card_account(c,charge['account_key'],archived=archived)
    if a.instant(occurred)<a.instant(charge['timestamp']):
        w._invalid('occurred_at','退款時間須在原刷卡之後')
    if refunded(c,charge_id,exclude)+amount>charge['amount_minor']:
        w._invalid('amount','退款合計不能超過原刷卡金額')
    return charge


def refund(c,body,*,now,origin,check_enabled):
    if (type(body) is not dict or set(body)!={'charge_id','expected_version','idempotency_key','amount','occurred_at','note'}
            or type(body['charge_id']) is not int or not 1<=body['charge_id']<=SAFE_ID_MAX
            or type(body['expected_version']) is not int or body['expected_version']<1
            or not isinstance(body['idempotency_key'],str) or not KEY.fullmatch(body['idempotency_key'])
            or not isinstance(body['amount'],str) or (body['note'] is not None and not visible_text(body['note'],500))):
        w._invalid('request','退款欄位不完整')
    decimal,minor=w._parse_amount(body['amount'],'amount',2)
    occurred=w._occurred_at(body)
    if a.instant(occurred)>now:
        w._invalid('occurred_at','退款時間不可晚於現在')
    org=w._origin({'origin':origin})
    stamp=w._stamp_now(now)
    key='card-refund:'+body['idempotency_key']
    w._begin(c)
    try:
        check_enabled()
        prior=c.execute('SELECT id,payload_json FROM raw_events WHERE idempotency_key=?',(key,)).fetchall()
        if prior:
            row=c.execute('SELECT id,version FROM transactions WHERE raw_event_id=?',(prior[0][0],)).fetchone()
            if len(prior)!=1 or json.loads(prior[0][1])['request']!=body or not row or row[1]!=1:
                raise w._conflict(key)
            check_enabled()
            c.commit()
            return {'status':'duplicate','id':row[0]}
        charge=charge_for_refund(c,body['charge_id'],minor,occurred)
        if w._version_of(charge)!=body['expected_version']:
            raise w.errors.WriteError('VERSION_CONFLICT','原刷卡紀錄已變更，請重新讀取')
        meta=w._metadata(c)
        w._refuse_if_unsupported(c,meta,request_id=org.request_id)
        row=w._Row(idempotency_key=key,timestamp=occurred,transaction_type='adjustment',
                   account_key=charge['account_key'],amount=decimal,amount_minor=minor,
                   signed=decimal,signed_minor=minor,currency='TWD',category_key=charge['category_key'],
                   merchant=charge['merchant'],note=body['note'] or None,project_id=charge['project_id'])
        event=w._insert_raw_event(c,key=key,source=org.source,event_type=REFUND_EVENT,stamp=stamp,
                   payload={'request':body,'charge_id':charge['id'],'request_id':org.request_id,'actor':org.actor})
        tx_id=w._insert_row(c,row,source=org.source,client=org.client,raw_event_id=event,stamp=stamp)
        w._insert_history(c,tx_id,action=w.ACTION_CREATE,actor=org.actor,request_id=org.request_id,
                          before=None,after=dict(row.record(),card_refund_of=charge['id']),changed=None,stamp=stamp)
        w._refuse_if_unsupported(c,meta,request_id=org.request_id)
        check_enabled()
        c.commit()
        return {'status':'created','id':tx_id}
    except BaseException as error:
        w._rollback(c)
        mapped=w._map_failure(error)
        if mapped is error:
            raise
        raise mapped from error


def matched(c,tx_id):
    return c.execute('SELECT 1 FROM meta WHERE key=?',(MATCH_PREFIX+str(tx_id),)).fetchone() is not None


def has_refund_history(c,charge_id):
    return c.execute("SELECT 1 FROM raw_events WHERE event_type=? AND json_extract(payload_json,'$.charge_id')=? LIMIT 1",
                     (REFUND_EVENT,charge_id)).fetchone() is not None


def protect_lifecycle(c,row,action,patch):
    tx_id=row['id']
    ids=[tx_id]
    if row['transfer_group_id']:
        ids=[r[0] for r in c.execute('SELECT id FROM transactions WHERE transfer_group_id=?',
                                     (row['transfer_group_id'],))]
    if any(matched(c,t) for t in ids):
        w._invalid('transaction','帳單配對中的交易須先解除配對')
    original=refund_of(c,row)
    if original is not None:
        if action=='update':
            w._invalid('transaction','退款金額須由原刷卡重新登記')
        if action=='restore':
            charge=charge_for_refund(c,original,row['amount_minor'],row['timestamp'],exclude=tx_id,archived=True)
            if any(charge[field]!=row[field] for field in ('account_key','category_key','project_id')):
                w._invalid('transaction','原刷卡的帳戶或分類已變更，無法復原退款')
    elif row['transaction_type']=='expense' and (
            action=='delete' or {'account_key','category_key','amount','occurred_at'}.intersection(patch)
            or 'project_id' in patch and patch['project_id']!=row['project_id']):
        if refunded(c,tx_id)>0:
            w._invalid('transaction','此刷卡仍有關聯退款，請先處理退款')


def refund_rows(c,start,end):
    return a.rows(c,"""SELECT t.* FROM transactions t JOIN raw_events r ON r.id=t.raw_event_id
        WHERE r.event_type=? AND t.status='confirmed' AND t.date BETWEEN ? AND ? ORDER BY t.id""",
        (REFUND_EVENT,start,end))
