"""Owner card cycles and CSV reconciliation on the existing schema."""
from calendar import monthrange
import csv
from datetime import date, datetime, time, timedelta
from io import StringIO
import json
import re

from finance_core import accounts_write as a, write as w
from finance_core.metadata_write import KEY
from finova_v1.store import SAFE_ID_MAX, visible_text
from ledger_api.money import exact_minor
from ledger_api.timeutil import TAIPEI
from . import card_book
from .web_transaction import choices

PREFIX='finova.card-statement.v1:'
CSV_FIELDS=['date','kind','description','amount']
KINDS=('charge','refund','payment')
KIND_LABELS={'消費':'charge','刷卡':'charge','退款':'refund','退刷':'refund','繳款':'payment','繳卡費':'payment'}
MAX_ROWS=20000
MAX_IMPORT=100


def shifted(month,delta):
    index=month.year*12+month.month-1+delta
    return date(index//12,index%12+1,1)


def day_in(month,day):
    return month.replace(day=min(day,monthrange(month.year,month.month)[1]))


def cycle_bounds(card,month,now):
    if not isinstance(month,str) or not re.fullmatch(r'20[0-9]{2}-(0[1-9]|1[012])',month):
        w._invalid('month','請選擇帳單月份')
    month=date.fromisoformat(month+'-01')
    if month>shifted(now.date(),1):
        w._invalid('month','此月份尚未開始')
    if card['statement_day'] is None:
        w._invalid('card','請先在帳戶管理設定結帳日')
    end=day_in(month,card['statement_day'])
    start=day_in(shifted(month,-1),card['statement_day'])+timedelta(days=1)
    due=None
    if card['due_day'] is not None:
        due=day_in(month,card['due_day'])
        if due<=end:
            due=day_in(shifted(month,1),card['due_day'])
    return start,end,due


def listing(c):
    active,_=choices(c,cards=True)
    return {'cards':[{'id':key,'name':active[key],'close_day':close}
                     for key,close in c.execute("SELECT account_key,statement_day FROM accounts WHERE account_group='credit_card' ORDER BY sort_order,account_key")
                     if key in active]}


def key_for(card,month):
    return PREFIX+card+':'+month


def stored(c,key):
    row=c.execute('SELECT value FROM meta WHERE key=?',(key,)).fetchone()
    return json.loads(row[0]) if row else {'lines':[],'finalized':False,'import_hash':None}


def book_events(c,card,now):
    raw=a.rows(c,"""SELECT t.*,r.event_type FROM transactions t LEFT JOIN raw_events r ON r.id=t.raw_event_id
                       WHERE t.account_key=? ORDER BY t.timestamp,t.id LIMIT ?""",(card['account_key'],MAX_ROWS+1))
    if len(raw)>MAX_ROWS:
        w._invalid('card','此信用卡超過可完整核對範圍')
    seen=[]
    valid=True
    for row in raw:
        at=a.instant(row['timestamp'])
        if at>now:
            continue
        amount=exact_minor(row['signed_amount_minor'],row['signed_amount'],2)
        if row['currency']!='TWD' or amount is None or row['status']!='confirmed':
            valid=False
            continue
        kind=None
        if row['transaction_type']=='expense' and amount<0:
            kind='charge'
        elif row['event_type']==card_book.REFUND_EVENT and amount>0:
            kind='refund'
        elif row['transaction_type']=='credit_card_payment' and row['transfer_leg']=='in' and amount>0:
            kind='payment'
        seen.append((at,amount,kind,row))
    return seen,valid


def summary(card,events,valid,start,end,now):
    today=now.date()
    totals=dict.fromkeys(KINDS,0)
    for at,amount,kind,_ in events:
        if start<=at.date()<=end and kind:
            totals[kind]+=abs(amount)
    as_of=min(now,datetime.combine(end,time.max,TAIPEI))
    balance=a.balance(card,[(at,amount) for at,amount,_,_ in events],as_of) if valid and as_of.date()>=start else None
    owed,paid,after_refunds,remaining,credit=None,None,None,None,None
    if balance is not None:
        owed=max(0,-balance)
        applied={'payment':0,'refund':0}
        outstanding=owed
        for at,amount,kind,_ in sorted(events,key=lambda item:(item[0],item[3]['id'])):
            if at.date()>end and kind in applied:
                used=min(outstanding,amount)
                applied[kind]+=used
                outstanding-=used
        paid=applied['payment']
        after_refunds=applied['refund']
        remaining=outstanding
        current=a.balance(card,[(at,amount) for at,amount,_,_ in events],now)
        credit=max(0,current) if current is not None else None
    return {**{k:a.text(v) for k,v in totals.items()},'open':today<=end,'due_amount':a.text(owed),
            'paid_after_close':a.text(paid),'refunded_after_close':a.text(after_refunds),
            'remaining':a.text(remaining),'credit':a.text(credit)}


def detail(c,account,month,now):
    card=card_book.card_account(c,account)
    start,end,due=cycle_bounds(card,month,now)
    key=key_for(account,month)
    model=stored(c,key)
    if 'bounds' in model:
        start,end=map(date.fromisoformat,model['bounds'][:2])
        due=date.fromisoformat(model['bounds'][2]) if model['bounds'][2] else None
    events,valid=book_events(c,card,now)
    ledger={}
    for at,amount,kind,row in events:
        if kind and start-timedelta(days=7)<=at.date()<=end+timedelta(days=7):
            ledger[row['id']]={'id':row['id'],'date':at.date().isoformat(),'kind':kind,
                               'name':row['merchant'] or ('繳卡費' if kind=='payment' else '未命名刷卡'),
                               'minor':-amount,'amount':a.text(-amount)}
    used={int(k.removeprefix(card_book.MATCH_PREFIX)) for k, in c.execute(
        'SELECT key FROM meta WHERE substr(key,1,?)=?',(len(card_book.MATCH_PREFIX),card_book.MATCH_PREFIX))}
    lines=[]
    delta=0
    for row in model['lines']:
        matched=ledger.get(row['matched'])
        if row['ignored']:
            state='ignored'
        elif matched:
            state='matched' if (matched['kind'],matched['minor'])==(row['kind'],row['minor']) else 'difference'
        elif row['duplicate']:
            state='duplicate'
        else:
            state='unmatched'
        if not row['ignored']:
            delta+=row['minor']-(matched['minor'] if matched else 0)
        day=date.fromisoformat(row['date'])
        options=[item for item in ledger.values() if item['kind']==row['kind'] and item['id'] not in used
                 and abs((date.fromisoformat(item['date'])-day).days)<=7]
        options.sort(key=lambda item:(item['minor']!=row['minor'],
                                        abs((date.fromisoformat(item['date'])-day).days),item['id']))
        lines.append({**row,'amount':a.text(row['minor']),'match':matched,'state':state,'candidates':options[:12]})
    return {'account':account,'month':month,'start':start.isoformat(),'end':end.isoformat(),
            'due':due.isoformat() if due else None,'summary':summary(card,events,valid,start,end,now),
            'lines':lines,'difference':a.text(delta),'finalized':model['finalized'],
            'revision':a.digest({'statement':model,'bindings':[(line['id'],line['match']) for line in lines]}),
            'can_finalize':bool(lines) and delta==0 and all(line['state'] in ('ignored','matched') for line in lines)}


def csv_reader(text):
    if not isinstance(text,str) or len(text.encode('utf-8'))>6500:
        w._invalid('csv','CSV 每次最多 6,500 bytes')
    for delimiter in (',','\t',';'):
        reader=csv.reader(StringIO(text.lstrip('\ufeff'),newline=''),delimiter=delimiter,strict=True)
        try:
            columns=[label.strip() for label in next(reader,[])]
        except csv.Error:
            continue
        if 4<=len(columns)<=24 and all(label and visible_text(label,100) for label in columns):
            return reader,columns
    w._invalid('csv','請使用逗號、Tab 或分號分隔的 4 至 24 個具名欄位')


def statement_day(value):
    match=re.fullmatch(r'(\d{3,4})[/-](\d{1,2})[/-](\d{1,2})',value)
    if match is None:raise ValueError()
    year,month,day=map(int,match.groups())
    if len(match[1])==3:year+=1911
    return date(year,month,day)


def parse_csv(text,start,end,mapping=None,*,offer_mapping=False):
    rows=[]
    seen=set()
    try:
        reader,columns=csv_reader(text)
        if mapping is None:
            names=[label.casefold() for label in columns]
            if any(names.count(field)!=1 for field in CSV_FIELDS):
                if offer_mapping:
                    return None,columns
                w._invalid('csv','請對應入帳日期、交易類型、交易名稱與金額欄位')
            mapping={field:names.index(field) for field in CSV_FIELDS}
        if (type(mapping) is not dict or set(mapping)!=set(CSV_FIELDS)
                or any(type(index) is not int or not 0<=index<len(columns) for index in mapping.values())
                or len(set(mapping.values()))!=len(CSV_FIELDS)):
            w._invalid('mapping','請為每個帳單項目選擇不同的 CSV 欄位')
        for cols in reader:
            if not cols:
                continue
            if len(cols)!=len(columns) or len(rows)==MAX_IMPORT:
                w._invalid('csv','每列欄位數須與標題一致，每次最多 100 筆')
            raw_date,kind,name,money=(cols[mapping[field]].strip() for field in CSV_FIELDS)
            kind=KIND_LABELS.get(kind,kind.casefold())
            day=statement_day(raw_date)
            if (not start<=day<=end or kind not in KINDS
                    or not visible_text(name,100)):
                w._invalid('csv',f'第 {reader.line_num} 行的入帳日期、類型或名稱不符')
            raw_date=day.isoformat()
            if re.fullmatch(r'[+-]?\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?',money):
                money=money.replace(',','')
            money=money.removeprefix('+')
            minor=a.money(money)
            if minor==0 or (minor>0)!=(kind=='charge'):
                w._invalid('csv',f'第 {reader.line_num} 行的消費須為正，退款及繳款須為負')
            marker=(raw_date,kind,name,minor)
            rows.append({'id':len(rows)+1,'date':raw_date,'kind':kind,'name':name,'minor':minor,
                         'duplicate':marker in seen,'matched':None,'ignored':False})
            seen.add(marker)
    except (csv.Error,ValueError):
        w._invalid('csv','CSV 日期或欄位格式錯誤')
    if not rows:
        w._invalid('csv','CSV 至少須有一筆資料')
    return rows,columns


def preview(c,body,now):
    fields={'account','month','csv'}
    if type(body) is not dict or set(body) not in (fields,fields|{'mapping'}):
        w._invalid('request','請選擇信用卡、帳單月份及 CSV')
    data=detail(c,body['account'],body['month'],now)
    mapping=body.get('mapping')
    rows,columns=parse_csv(body['csv'],date.fromisoformat(data['start']),date.fromisoformat(data['end']),
                           mapping,offer_mapping='mapping' in body and mapping is None)
    if rows is None:
        return {'columns':columns}
    return {'rows':[{**row,'amount':a.text(row['minor'])} for row in rows],
            'proof':a.digest({'lines':rows,'account':body['account'],'month':body['month'],'rev':data['revision'],'mapping':mapping}),
            'replace_available':not data['finalized'] and not any(row['matched'] is not None for row in data['lines'])}


def change(c,action,body,*,now,origin,check_enabled):
    fields={'account','month','idempotency_key','expected_revision'}
    extras={'import':{'csv'},'match':{'line','transaction'},'unmatch':{'line'},'ignore':{'line'},
            'finalize':set(),'reopen':set()}
    expected_fields=fields|extras.get(action,set())
    if action=='import' and type(body) is dict and 'mapping' in body:
        expected_fields|={'mapping'}
    if (type(body) is not dict or action not in extras or set(body)!=expected_fields
            or action=='import' and 'mapping' in body and type(body['mapping']) is not dict
            or not isinstance(body['idempotency_key'],str) or not KEY.fullmatch(body['idempotency_key'])
            or not isinstance(body['expected_revision'],str) or not re.fullmatch('[a-f0-9]{64}',body['expected_revision'])):
        w._invalid('request','帳單操作欄位錯誤')
    org=w._origin({'origin':origin})
    stamp=w._stamp_now(now)
    audit_key='card-statement:'+body['idempotency_key']
    fingerprint=a.digest({'action':action,'body':body})
    w._begin(c)
    try:
        check_enabled()
        prior=c.execute('SELECT payload_json FROM raw_events WHERE idempotency_key=?',(audit_key,)).fetchone()
        data=detail(c,body['account'],body['month'],now)
        if prior:
            if json.loads(prior[0])['fingerprint']!=fingerprint:
                raise w._conflict(audit_key)
            check_enabled();c.commit()
            return data
        key=key_for(body['account'],body['month'])
        model=stored(c,key)
        expected=body['expected_revision']
        if action=='import':
            plan=preview(c,{k:body[k] for k in ('account','month','csv','mapping') if k in body},now)
            if plan['proof']!=expected:
                raise w.errors.WriteError('VERSION_CONFLICT','帳單或預覽已變更，請重新核對')
            if not plan['replace_available']:
                w._invalid('csv','請先解除既有配對並重新開啟對帳，再匯入這一期')
            model['lines']=[{k:v for k,v in row.items() if k!='amount'} for row in plan['rows']]
            model['import_hash']=a.digest(model['lines'])
            model['bounds']=[data['start'],data['end'],data['due']]
        else:
            if data['revision']!=expected:
                raise w.errors.WriteError('VERSION_CONFLICT','帳單或帳本已變更，請重新讀取')
            if model['finalized'] and action!='reopen':
                w._invalid('statement','帳單已核對完成，請先重新開啟')
            if action=='finalize':
                if not data['can_finalize']:
                    w._invalid('statement','請先處理未配對及差額項目')
                model['finalized']=True
            elif action=='reopen':
                if not model['finalized']:
                    w._invalid('statement','此帳單已開啟')
                model['finalized']=False
            else:
                line=body['line']
                if type(line) is not int or not 1<=line<=len(model['lines']):
                    w._invalid('line','找不到帳單明細')
                row=model['lines'][line-1]
                view=data['lines'][line-1]
                if action=='match':
                    tx_id=body['transaction']
                    if (type(tx_id) is not int or not 1<=tx_id<=SAFE_ID_MAX or row['matched'] is not None
                            or not any(opt['id']==tx_id for opt in view['candidates'])):
                        w._invalid('transaction','請選擇這張卡上尚未配對的候選交易')
                    row.update(matched=tx_id,ignored=False)
                    c.execute('INSERT INTO meta(key,value,updated_at) VALUES(?,?,?)',
                              (card_book.MATCH_PREFIX+str(tx_id),key,stamp))
                elif action=='unmatch':
                    if row['matched'] is not None:
                        c.execute('DELETE FROM meta WHERE key=? AND value=?',(card_book.MATCH_PREFIX+str(row['matched']),key))
                    row.update(matched=None,ignored=False)
                elif row['matched'] is None and row['duplicate']:
                    row['ignored']=True
                else:
                    w._invalid('line','只可略過已核對的重複明細')
        c.execute('INSERT INTO meta(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',
                  (key,w._canonical_json(model),stamp))
        w._insert_raw_event(c,key=audit_key,source=org.source,event_type='finance_card_statement',stamp=stamp,
                            payload={'fingerprint':fingerprint,'operation':action,'statement':key,'actor':org.actor,
                                     'request_id':org.request_id,'line':body.get('line'),'transaction':body.get('transaction')})
        data=detail(c,body['account'],body['month'],now)
        check_enabled()
        c.commit()
        return data
    except BaseException as error:
        w._rollback(c)
        mapped=w._map_failure(error)
        if mapped is error:
            raise
        raise mapped from error
