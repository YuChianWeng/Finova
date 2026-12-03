"""Scheduled owner entries require a separate confirmation for each occurrence."""
from calendar import monthrange
from datetime import date, datetime, time, timedelta
import json
import re

from finance_core import accounts_write as a, write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import name
from finova_v1.store import FIELD, TAIPEI
from . import templates
from .web_transaction import account_currency

FREQUENCIES=('daily','weekly','monthly','yearly')
RULE_LIMIT=50


def schedule(row,start):
    freq,interval=row['freq'],row['interval']
    if freq in ('daily','weekly'):
        day=start
        if freq=='weekly' and row['by_weekday'] is not None:
            delta=(row['by_weekday']-start.isoweekday())%7
            if delta>(date(2199,12,31)-start).days:return
            day+=timedelta(days=delta)
        step=timedelta(days=interval*(7 if freq=='weekly' else 1))
        while day.year<=2199:
            yield day
            if day.year==2199 and (date(2199,12,31)-day)<step:return
            day+=step
        return
    first_month=start.year*12+start.month-1
    offset=interval*(12 if freq=='yearly' else 1)
    anchor=row['by_monthday'] or start.day
    for index in range(first_month,2200*12,offset):
        year,month=index//12,index%12+1
        day=date(year,month,min(anchor,monthrange(year,month)[1]))
        if day>=start:
            yield day


def validate_fields(c,row):
    from .planning import iso_day,exponent
    start=iso_day(row['start_date'],'start')
    end=iso_day(row['end_date'],'end') if row['end_date'] else date(2199,12,31)
    clock=time.fromisoformat(row['time_local'])
    data=json.loads(row['template_json'])
    if (type(data) is not dict or set(data) not in (templates.FIELDS,templates.FIELDS|{'project_id'})
            or data.get('project_id') is not None or data['type'] not in ('income','expense')
            or not isinstance(data['amount'],str) or not isinstance(data['account_key'],str)
            or not isinstance(data['category_key'],str) or not isinstance(data['merchant'],str)
            or type(data['tag_ids']) is not list
            or len(data['tag_ids'])>10 or any(not isinstance(tag,str) for tag in data['tag_ids'])
            or len(set(data['tag_ids']))!=len(data['tag_ids'])
            or row['mode']!='confirm' or row['freq'] not in FREQUENCIES
            or type(row['interval']) is not int or not 1<=row['interval']<=12 or clock.tzinfo is not None
            ):
        raise ValueError()
    w._parse_amount(data['amount'],'amount',exponent(c,data['currency']))
    return data,start,end,clock


def processed(c,key):
    return a.rows(c,"""SELECT o.due_date,o.status,o.transaction_id,t.id AS active_transaction
                       FROM recurring_occurrences o LEFT JOIN transactions t ON t.id=o.transaction_id
                       WHERE o.rule_id=? AND o.status<>'pending' ORDER BY o.due_date DESC""",(key,))


def next_date(row,start,end,done):
    for day in schedule(row,start):
        if day>end:return None
        if day.isoformat() not in done:return day
    return None


def listing(c,now):
    result=[]
    for row in a.rows(c,'SELECT * FROM recurring_rules ORDER BY is_active DESC,start_date,rule_id'):
        records=processed(c,row['rule_id'])
        shaped={'id':row['rule_id'],'name':row['name'],'frequency':row['freq'],'interval':row['interval'],
                'start':row['start_date'],'end':row['end_date'],'time':row['time_local'][:5],
                'weekday':row['by_weekday'],'monthday':row['by_monthday'],
                'active':bool(row['is_active']),'revision':a.digest(row),'schedule_fixed':bool(records),
                'template':None,'next':None,'due':False,'message':'','history':records[:5]}
        try:
            data,first,last,clock=validate_fields(c,row)
            issue=templates.available(c,data)
        except (TypeError,ValueError,KeyError,WriteError):
            shaped['message']='既有週期規則需從原入口維護'
            result.append(shaped)
            continue
        # Complex existing templates stay readable, but this owner form
        # does not overwrite their existing label or category semantics.
        shaped['template']=data
        shaped['message']=issue or ''
        if row['is_active']:
            pending=next_date(row,first,last,{r['due_date'] for r in records})
            if pending is not None:
                shaped['next']=pending.isoformat()
                shaped['due']=datetime.combine(pending,clock,TAIPEI)<=now
        result.append(shaped)
    return result


def setup(c,body,old,stamp,now):
    from .planning import iso_day, clean_note
    label=name(body['name'])
    start=iso_day(body['start'],'start')
    end=iso_day(body['end'],'end') if body['end'] is not None else None
    frequency,interval,clock=body['frequency'],body['interval'],body['time']
    weekday,monthday=body.get('weekday'),body.get('monthday')
    if (end and end<start or frequency not in FREQUENCIES or type(interval) is not int or not 1<=interval<=12
            or not isinstance(clock,str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',clock)
            or type(body['active']) is not bool):
        w._invalid('rule','請核對週期、起訖日期及時間')
    if ((weekday is not None and (type(weekday) is not int or not 1<=weekday<=7 or frequency!='weekly'))
            or (monthday is not None and (type(monthday) is not int or not 1<=monthday<=31 or frequency not in ('monthly','yearly')))):
        w._invalid('rule','週期指定的星期或日期有誤')
    occupied=[]
    if old:
        try:validate_fields(c,old)
        except (TypeError,ValueError,KeyError,WriteError):w._invalid('rule','此規則須從原入口維護')
        occupied=processed(c,old['rule_id'])
        if occupied and (start.isoformat(),frequency,interval)!=(old['start_date'],old['freq'],old['interval']):
            w._invalid('rule','已有確認或略過紀錄，原開始日期與頻率需保留')
        if occupied and (weekday is not None and weekday!=old['by_weekday'] or monthday is not None and monthday!=old['by_monthday']):
            w._invalid('rule','已有確認或略過紀錄，固定入帳日需保留')
    if not isinstance(body['amount'],str) or body['kind'] not in ('expense','income'):
        w._invalid('amount','請輸入正數的收支金額')
    currency=account_currency(c,body['account']) if isinstance(body['account'],str) else None
    if currency is None:w._invalid('account','請選擇週期記帳的帳戶')
    data=templates.definition(c,{'type':body['kind'],'currency':currency,'amount':body['amount'],
        'account_key':body['account'],'category_key':body['category'],'merchant':label,'note':clean_note(body['note']),
        'tag_ids':json.loads(old['template_json']).get('tag_ids',[]) if old else []},body['idempotency_key'],now)
    issue=templates.available(c,data)
    if body['active'] and issue:w._invalid('rule',issue)
    key=old['rule_id'] if old else body['idempotency_key'][4:]
    weekday=(old['by_weekday'] if occupied else weekday or start.isoweekday()) if frequency=='weekly' else None
    monthday=(old['by_monthday'] if occupied else monthday or start.day) if frequency in ('monthly','yearly') else None
    values=(label,w._canonical_json(data),frequency,interval,weekday,monthday,clock+':00',start.isoformat(),end.isoformat() if end else None,int(body['active']))
    if old:
        c.execute("""UPDATE recurring_rules SET name=?,template_json=?,freq=?,interval=?,by_weekday=?,by_monthday=?,
                      time_local=?,start_date=?,end_date=?,is_active=?,updated_at=? WHERE rule_id=?""",(*values,stamp,key))
    else:
        if c.execute('SELECT count(*) FROM recurring_rules').fetchone()[0]>=RULE_LIMIT:w._invalid('rule','最多設定 50 條週期規則')
        c.execute("""INSERT INTO recurring_rules(name,template_json,freq,interval,by_weekday,by_monthday,
                         time_local,start_date,end_date,is_active,created_at,updated_at,rule_id)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",(*values,stamp,stamp,key))
    return key


def decide(c,action,body,row,stamp,now,org):
    if not row or not row['is_active']:w._invalid('rule','請先啟用週期規則')
    try:data,start,end,clock=validate_fields(c,row)
    except (ValueError,TypeError,KeyError,WriteError):w._invalid('rule','此規則須從原入口維護')
    histories=processed(c,row['rule_id'])
    pending=next_date(row,start,end,{item['due_date'] for item in histories})
    occurred=datetime.combine(pending,clock,TAIPEI) if pending is not None else None
    if pending is None or body['due']!=pending.isoformat() or occurred>now:
        raise WriteError('VERSION_CONFLICT','到期項目已改變或尚未到期')
    tx_id=None
    if action=='rule-confirm':
        issue=templates.available(c,data)
        if issue:w._invalid('rule',issue)
        meta=w._metadata(c)
        w._refuse_if_unsupported(c,meta,request_id=org.request_id)
        amount,minor=w._parse_amount(data['amount'],'amount',meta.exponent(data['currency']))
        sign=w.SIGN_BY_TYPE[data['type']]
        key='recurring:'+row['rule_id']+':'+pending.isoformat()
        tx=w._Row(idempotency_key=key,timestamp=occurred.isoformat(),transaction_type=data['type'],
                  account_key=data['account_key'],amount=amount,amount_minor=minor,signed=amount*sign,signed_minor=minor*sign,currency=data['currency'],
                  category_key=data['category_key'],merchant=data['merchant'],note=data['note'],
                  tag_ids=tuple(sorted(data['tag_ids'])))
        record=dict(tx.record(),recurring_rule_id=row['rule_id'])
        raw=w._insert_raw_event(c,key=key,source=org.source,stamp=stamp,
            payload={'operation':'confirm_occurrence','request_id':org.request_id,'actor':org.actor,'request':record})
        tx_id=w._insert_row(c,tx,source=org.source,client=org.client,raw_event_id=raw,stamp=stamp)
        c.execute('UPDATE transactions SET recurring_rule_id=? WHERE id=?',(row['rule_id'],tx_id))
        w._insert_tags(c,tx_id,tx.tag_ids)
        w._insert_history(c,tx_id,action=w.ACTION_CREATE,actor=org.actor,request_id=org.request_id,
                          before=None,after=record,changed=None,stamp=stamp)
        w._refuse_if_unsupported(c,meta,request_id=org.request_id)
    c.execute("""INSERT INTO recurring_occurrences(rule_id,due_date,status,transaction_id,decided_at) VALUES(?,?,?,?,?)
        ON CONFLICT(rule_id,due_date) DO UPDATE SET status=excluded.status,transaction_id=excluded.transaction_id,decided_at=excluded.decided_at""",
        (row['rule_id'],body['due'],'confirmed' if tx_id is not None else 'skipped',tx_id,stamp))
    return row['rule_id']


def write_rule(c,action,body,stamp,now,org):
    from .planning import check_rev, settings
    key=body['id']
    if key is not None and (not isinstance(key,str) or not FIELD.fullmatch(key)):
        w._invalid('id','週期識別碼不符')
    old=settings(c,'recurring_rules','rule_id',key) if key else None
    check_rev(body['expected_revision'],a.digest(old) if old else None)
    if action=='rule':
        return setup(c,body,old,stamp,now)
    return decide(c,action,body,old,stamp,now,org)
