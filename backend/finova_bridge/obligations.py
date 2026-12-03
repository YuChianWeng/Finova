"""Receivables and payables backed by paired transfers, including partial settlement."""
from datetime import date
import json
import re

from finance_core import accounts_write as a,write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import KEY,name
from ledger_api.money import format_minor

from . import planning
from .web_transaction import account_currency,choices

PREFIX='finova.obligation.v1:'
EVENT='finance_obligation'
KINDS=('receivable','payable')
ID=re.compile('[0-9a-f-]{36}')


def stored(c,key):
    row=c.execute('SELECT value FROM meta WHERE key=?',(PREFIX+key,)).fetchone()
    return json.loads(row[0]) if row else None


def listing(c):
    items=[]
    for raw, in c.execute('SELECT value FROM meta WHERE substr(key,1,?)=? ORDER BY key',(len(PREFIX),PREFIX)):
        value=json.loads(raw)
        precision=planning.exponent(c,value['currency'])
        items.append({**value,'amount':format_minor(value['principal'],precision),
                      'remaining':format_minor(value['outstanding'],precision),
                      'revision':a.digest(value),
                      'movements':[{**row,'amount':format_minor(row['minor'],precision)} for row in value['movements']]})
    allowed,_=choices(c,foreign=True)
    return {'rows':sorted(items,key=lambda item:(not bool(item['outstanding']),item['due'] or '9999-12-31',item['name'])),
            'accounts':[{'id':key,'name':allowed[key],'currency':currency}
                        for key,currency in c.execute('SELECT account_key,currency FROM accounts ORDER BY sort_order,display_name')
                        if key in allowed]}


def posting(c,row):
    if not row['transfer_group_id']:return None
    raw=c.execute('SELECT payload_json FROM raw_events WHERE id=? AND event_type=?',(row['raw_event_id'],EVENT)).fetchone()
    return json.loads(raw[0])['id'] if raw else None


def transfer(c,value,account,minor,occurred,action,request_key,stamp,org):
    currency=value['currency']
    amount,checked=w._parse_amount(format_minor(minor,planning.exponent(c,currency)),'amount',planning.exponent(c,currency))
    if checked!=minor:raise ValueError('amount proof failed')
    outgoing=(value['kind']=='receivable')==(action in ('open','reverse'))
    source,target=(account,value['holding']) if outgoing else (value['holding'],account)
    group='obligation:'+request_key
    labels={'open':'建立款項','settle':'結清款項','reverse':'沖回結清'}
    legs=tuple(w._Row(idempotency_key=group+'#'+leg,timestamp=occurred,transaction_type='transfer',
                      account_key=key,amount=amount,amount_minor=minor,signed=amount*sign,signed_minor=minor*sign,
                      currency=currency,merchant=labels[action]+' · '+value['name'],note=value['counterparty'],
                      transfer_group_id=group,transfer_leg=leg)
               for leg,key,sign in (('out',source,-1),('in',target,1)))
    ids=[]
    raw=w._insert_raw_event(c,key=group,event_type=EVENT,source=org.source,stamp=stamp,
                            payload={'id':value['id'],'action':action,'actor':org.actor,'request_id':org.request_id,
                                     'legs':[leg.record() for leg in legs]})
    for leg in legs:
        tx=w._insert_row(c,leg,source=org.source,client=org.client,raw_event_id=raw,stamp=stamp)
        w._insert_history(c,tx,action=w.ACTION_CREATE,actor=org.actor,request_id=org.request_id,
                          before=None,after=leg.record(),changed=None,stamp=stamp)
        ids.append(tx)
    return ids


def update(c,action,body,*,now,origin,check_enabled):
    basis={'idempotency_key','occurred_at'}
    fields={'open':{'kind','name','counterparty','account','amount','due'},
            'settle':{'id','expected_revision','account','amount'},
            'reverse':{'id','expected_revision'}}
    if (type(body) is not dict or action not in fields or set(body)!=basis|fields[action]
            or not isinstance(body['idempotency_key'],str) or not KEY.fullmatch(body['idempotency_key'])):
        w._invalid('request','請檢查應收應付操作欄位')
    key=body['idempotency_key'][4:] if action=='open' else body['id']
    if not isinstance(key,str) or not ID.fullmatch(key):
        w._invalid('id','款項識別碼格式錯誤')
    occurred=w._occurred_at(body)
    if a.instant(occurred)>now:
        w._invalid('occurred_at','請勿使用未來的入帳日期時間')
    stamp=w._stamp_now(now)
    org=w._origin({'origin':origin})
    fingerprint=a.digest({'action':action,'body':body})
    event='obligation-request:'+body['idempotency_key']
    w._begin(c)
    try:
        check_enabled()
        previous=c.execute('SELECT payload_json FROM raw_events WHERE idempotency_key=?',(event,)).fetchone()
        if previous:
            saved=json.loads(previous[0])
            if saved['fingerprint']!=fingerprint:raise w._conflict(event)
            check_enabled();c.commit()
            return {'status':'duplicate','id':key,'ids':saved['ids']}
        if action=='open':
            if (body['kind'] not in KINDS or stored(c,key)
                    or c.execute('SELECT count(*) FROM meta WHERE substr(key,1,?)=?',(len(PREFIX),PREFIX)).fetchone()[0]>=200):
                w._invalid('kind','請選擇款項類型，最多保留 200 筆款項')
            account=body['account']
            currency=account_currency(c,account) if isinstance(account,str) else None
            if currency is None:w._invalid('account','請選擇原幣帳戶')
            _,minor=w._parse_amount(body['amount'],'amount',planning.exponent(c,currency))
            due=planning.iso_day(body['due'],'due').isoformat() if body['due'] is not None else None
            if due is not None and due<occurred[:10]:w._invalid('due','到期日不可早於款項建立日')
            holding='webdue:'+key
            value={'id':key,'kind':body['kind'],'name':name(body['name']),'counterparty':name(body['counterparty']),
                   'currency':currency,'due':due,'holding':holding,'principal':minor,'outstanding':minor,'movements':[]}
            receivable=body['kind']=='receivable'
            c.execute("""INSERT INTO accounts(account_key,display_name,account_type,account_group,currency,bucket,is_debt,
                         opening_date,opening_balance_minor,created_at,updated_at) VALUES(?,?,?,?,?,?,?, ?,0,?,?)""",
                      (holding,('應收 ' if receivable else '應付 ')+value['name']+' · '+key[:8],body['kind'],
                       'receivable' if receivable else 'liability',currency,'living' if receivable else 'liability',
                       int(not receivable),occurred[:10],stamp,stamp))
        else:
            value=stored(c,key)
            if not value:raise WriteError('NOT_FOUND','找不到這筆款項')
            planning.check_rev(body['expected_revision'],a.digest(value))
            if len(value['movements'])>=201:w._invalid('amount','每筆款項最多保留 200 次後續操作')
            if occurred<value['movements'][-1]['at']:w._invalid('occurred_at','操作時間不可早於上一筆款項紀錄')
            currency=value['currency']
            if action=='settle':
                account=body['account']
                _,minor=w._parse_amount(body['amount'],'amount',planning.exponent(c,currency))
                if minor>value['outstanding']:w._invalid('amount','結清金額不可超過剩餘款項')
                value['outstanding']-=minor
            else:
                reversed_ids={row['reverses'] for row in value['movements'] if row['action']=='reverse'}
                previous=next((row for row in reversed(value['movements'])
                               if row['action']=='settle' and row['key'] not in reversed_ids),None)
                if previous is None:w._invalid('id','沒有可沖回的結清紀錄')
                account,minor=previous['account'],previous['minor']
                value['outstanding']+=minor
        allowed,_=choices(c,foreign=True)
        if not isinstance(account,str) or account not in allowed or account_currency(c,account)!=currency:
            w._invalid('account','請選擇可用且幣別相同的生活帳戶')
        meta=w._metadata(c)
        w._refuse_if_unsupported(c,meta,request_id=org.request_id)
        ids=transfer(c,value,account,minor,occurred,action,body['idempotency_key'],stamp,org)
        value['movements'].append({'key':body['idempotency_key'],'action':action,'minor':minor,'at':occurred,
                                    'account':account,'ids':ids,'reverses':previous['key'] if action=='reverse' else None})
        c.execute("""INSERT INTO meta(key,value,updated_at) VALUES(?,?,?)
                     ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
                  (PREFIX+key,w._canonical_json(value),stamp))
        w._insert_raw_event(c,key=event,event_type='finance_obligation_request',source=org.source,stamp=stamp,
                            payload={'id':key,'ids':ids,'fingerprint':fingerprint,'action':action,
                                     'actor':org.actor,'request_id':org.request_id})
        w._refuse_if_unsupported(c,meta,request_id=org.request_id)
        check_enabled();c.commit()
        return {'status':'updated','id':key,'ids':ids}
    except BaseException:
        w._rollback(c)
        raise
