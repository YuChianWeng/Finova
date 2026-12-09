"""Owner account setup and reconciliation on schema 2, without inferred balances.

Opening is the balance immediately BEFORE the chosen Taipei day's first event.
Previews bind the full account and every transaction, including future rows, so
an intervening legacy edit, restore or transfer invalidates confirmation.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib
import json
import re
import uuid

from . import write as w
from .errors import WriteError
from .metadata_write import KEY, name, revision
from ledger_api.money import exact_minor, format_minor
from ledger_api.timeutil import TAIPEI, normalize_datetime

GROUPS=('cash','bank','stored_value','credit_card')
CAP=99999999999999  # exact cents, comfortably within JS and SQLite integers
NOTICE='依您確認的期初與已記錄資金變動計算；漏記或舊資料錯誤仍會影響餘額。快照僅供參考，未設定期初保持未知。信用卡欠款以負數表示。'


def digest(value): return hashlib.sha256(w._canonical_json(value).encode()).hexdigest()

def rows(c,sql,args=()):
    cur=c.execute(sql,args);cols=[d[0] for d in cur.description]
    return [dict(zip(cols,row)) for row in cur]

def account(c,key,*,allow_foreign=False):
    found=rows(c,'SELECT * FROM accounts WHERE account_key=?',(key,))
    if not found: raise WriteError('NOT_FOUND','找不到這個帳戶')
    a=found[0]
    twd=a['currency']=='TWD'
    card=a['account_group']=='credit_card'
    if twd or not allow_foreign:
        currency=c.execute("SELECT minor_exponent FROM currencies WHERE code='TWD'").fetchone()
        if not currency or currency[0]!=2:w._invalid('currency','台幣精度設定需要確認，暫不開放本版帳戶操作')
    if a['bucket']!='living' or a['account_group'] not in GROUPS or bool(a['is_debt'])!=card:
        w._invalid('account_key','此帳戶類型不支援這項操作')
    if not twd and (not allow_foreign or card):
        w._invalid('account_key','此帳戶幣別不支援這項操作')
    return a

def money(value):
    if not isinstance(value,str) or not re.fullmatch(r'-?(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,2})?',value):
        w._invalid('amount','請輸入台幣金額，最多兩位小數；信用卡欠款輸入負數')
    result=int(Decimal(value)*100)
    if abs(result)>CAP:w._invalid('amount','金額超過本版範圍')
    return result

def text(n): return format_minor(n,2) if n is not None else None

def instant(value):
    try:return datetime.fromisoformat(normalize_datetime(value))
    except (ValueError,TypeError):w._invalid('as_of','無法解析帳本時間，請先核對資料')

def context(c,a):
    return rows(c,'SELECT * FROM transactions WHERE account_key=? ORDER BY id',(a['account_key'],))

def events(a,tx):
    result=[]
    for t in tx:
        if t['currency']!='TWD' or t['status']!='confirmed':w._invalid('balance','此帳戶有不同幣別或未確認紀錄，餘額暫不可計算')
        n=exact_minor(t['signed_amount_minor'],t['signed_amount'],2)
        if n is None:w._invalid('balance','此帳戶有無法精確計算的金額')
        result.append((instant(t['timestamp']),n))
    return result

def balance(a,ev,as_of):
    if a['opening_date'] is None or a['opening_balance_minor'] is None:return None
    if type(a['opening_balance_minor']) is not int or abs(a['opening_balance_minor'])>CAP:w._invalid('opening_balance_minor','期初金額需要確認')
    try:
        day=date.fromisoformat(a['opening_date'])
        if day.isoformat()!=a['opening_date']:raise ValueError()
        start=datetime.combine(day,datetime.min.time(),TAIPEI)
    except (ValueError,TypeError):w._invalid('opening_date','期初日期需要確認')
    if as_of<start:return None
    value=a['opening_balance_minor']+sum(n for t,n in ev if start<=t<=as_of)
    if abs(value)>CAP:w._invalid('balance','餘額超過本版可顯示範圍')
    return value

def snapshot(c,*,now=None):
    now=(now or datetime.now(TAIPEI)).astimezone(TAIPEI)
    result=[]
    for row in rows(c,"SELECT * FROM accounts WHERE currency='TWD' AND bucket='living' AND account_group IN ('cash','bank','stored_value','credit_card') ORDER BY sort_order,display_name,account_key"):
        try:a=account(c,row['account_key'])
        except WriteError:continue
        tx=context(c,a);value=None;reason='請先設定並確認期初';series=[]
        try:
            ev=events(a,tx);value=balance(a,ev,now)
            if value is not None:
                reason=''
                for offset in range(29,-1,-1):
                    day=now.date()-timedelta(days=offset)
                    end=min(datetime.combine(day,datetime.max.time(),TAIPEI),now)
                    series.append({'date':day.isoformat(),'amount':text(balance(a,ev,end))})
        except WriteError as error:reason=error.message
        snaps=rows(c,'SELECT snapshot_date,snapshot_time,balance,currency FROM balance_snapshots WHERE account_key=? ORDER BY snapshot_date DESC,id DESC LIMIT 1',(a['account_key'],))
        snap=snaps[0] if snaps else None
        if snap:
            n=exact_minor(None,snap.pop('balance'),2) if snap['currency']=='TWD' else None
            snap['amount']=text(n)
        history=rows(c,'SELECT reconciliation_id,as_of,actual_minor,computed_minor,diff_minor,resolution,note,adjustment_transaction_id FROM reconciliations WHERE account_key=? ORDER BY as_of DESC,reconciliation_id DESC LIMIT 10',(a['account_key'],))
        for h in history:
            for field in ('actual','computed','diff'):h[field]=text(h.pop(field+'_minor'))
        result.append({'id':a['account_key'],'name':a['display_name'],'group':a['account_group'],'archived':not bool(a['is_active']),
                       'revision':revision(a),'opening_date':a['opening_date'],'opening_amount':text(a['opening_balance_minor']),
                       'amount':text(value),'reason':reason,'series':series,'snapshot':snap,'reconciliations':history,
                       'statement_day':a['statement_day'],'due_day':a['due_day'],'credit_limit':text(a['credit_limit_minor'])})
    return {'accounts':result,'as_of':now.replace(microsecond=0).isoformat(),'notice':NOTICE}

def preview(c,kind,body,*,now=None):
    if kind not in ('opening','reconcile') or type(body) is not dict:w._invalid('request','預覽格式錯誤')
    expected={'id','as_of','amount','opening_date'} if kind=='opening' else {'id','as_of','amount','resolution','note'}
    if set(body)!=expected or not isinstance(body.get('id'),str):w._invalid('request','預覽欄位錯誤')
    now=(now or datetime.now(TAIPEI)).astimezone(TAIPEI)
    if not isinstance(body['as_of'],str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00',body['as_of']):w._invalid('as_of','請選擇台北日期與時間')
    when=instant(body['as_of'])
    if when>now:w._invalid('as_of','時間不可在未來，請重新讀取')
    a=account(c,body['id'])
    if not a['is_active']:w._invalid('id','請先恢復帳戶再設定期初或對帳')
    tx=context(c,a);ev=events(a,tx);actual=money(body['amount'])
    current=balance(a,ev,when);new=current;diff=None;count=0
    if kind=='opening':
        try:
            day=date.fromisoformat(body['opening_date'])
            if day.isoformat()!=body['opening_date'] or day>when.date():raise ValueError()
        except (TypeError,ValueError):w._invalid('opening_date','期初日期須為有效日期且不晚於預覽時間')
        proposed=dict(a,opening_date=day.isoformat(),opening_balance_minor=actual)
        new=balance(proposed,ev,when)
        count=sum(1 for t,n in ev if datetime.combine(day,datetime.min.time(),TAIPEI)<=t<=when)
    else:
        if current is None:w._invalid('opening_date','此時間尚無已確認期初，請先設定期初')
        diff=actual-current
        if abs(diff)>CAP:w._invalid('amount','差額超過本版範圍')
        if body['resolution'] not in ('matched','adjusted','left_open'):w._invalid('resolution','請選擇差額處理方式')
        if body['resolution']=='matched' and diff!=0:w._invalid('resolution','差額不為零，請保留差異或明確選擇調整')
        if body['resolution']=='adjusted' and diff==0:w._invalid('resolution','差額為零，請選擇核對一致')
        if not isinstance(body['note'],str) or len(body['note'])>500 or any(ord(x)<32 and x!='\n' for x in body['note']):w._invalid('note','備註最多 500 字')
        new=actual if body['resolution']=='adjusted' else current
    reconciliations=rows(c,'SELECT * FROM reconciliations WHERE account_key=? ORDER BY reconciliation_id',(a['account_key'],))
    return {'proof':digest({'kind':kind,'body':body,'account':a,'transactions':tx,'reconciliations':reconciliations}),
            'before':text(current),'after':text(new),'actual':text(actual),'diff':text(diff),'event_count':count,
            'as_of':body['as_of'],'notice':NOTICE}

def mutate(c,action,body,*,now,origin,check_enabled):
    if type(body) is not dict or action not in ('create','update','archive','opening','reconcile'):w._invalid('request','不支援的帳戶操作')
    data=dict(body);key=data.pop('idempotency_key',None)
    if not isinstance(key,str) or not KEY.fullmatch(key):w._invalid('idempotency_key','請求識別碼錯誤')
    request={'action':action,'body':data};auditkey='accounts:'+key
    stamp=w._stamp_now(now);org=w._origin({'origin':origin})
    w._begin(c)
    try:
        check_enabled()
        prior=rows(c,'SELECT payload_json FROM raw_events WHERE idempotency_key=?',(auditkey,))
        if prior:
            if len(prior)!=1 or json.loads(prior[0]['payload_json']).get('request')!=request:raise w._conflict(auditkey)
            check_enabled();c.commit();return {'status':'duplicate','id':data['id']}
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        before=None;adjustment=None;details=None
        if action in ('create','update'):
            keys={'id','name','statement_day','due_day','credit_limit'}|({'group'} if action=='create' else {'expected_revision','archived'})
            if set(data)!=keys:w._invalid('request','帳戶欄位錯誤')
            label=name(data['name']);item_id=data['id']
            if not isinstance(item_id,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}',item_id):w._invalid('id','帳戶識別碼錯誤')
            if action=='create':
                if not re.fullmatch(r'webacc:[0-9a-f-]{36}',item_id) or data['group'] not in GROUPS:w._invalid('id','請使用本表單產生的帳戶')
                if c.execute('SELECT 1 FROM accounts WHERE account_key=?',(item_id,)).fetchone():w._invalid('id','帳戶已存在')
                group=data['group']
            else:
                before=account(c,item_id);group=before['account_group']
                if data['expected_revision']!=revision(before):raise WriteError('VERSION_CONFLICT','帳戶已變更，請重新讀取；本次未覆寫')
                if type(data['archived']) is not bool:w._invalid('archived','封存狀態錯誤')
            if c.execute('SELECT 1 FROM accounts WHERE account_key<>? AND (display_name=? OR account_key=?)',(item_id,label,label)).fetchone() or c.execute('SELECT 1 FROM account_aliases WHERE alias=? AND account_key<>?',(label,item_id)).fetchone():w._invalid('name','名稱已被其他帳戶或別名使用，請使用不同名稱')
            for field in ('statement_day','due_day'):
                v=data[field]
                if v is not None and (type(v) is not int or not 1<=v<=31):w._invalid(field,'日期請填 1–31 或留空')
            limit=money(data['credit_limit']) if data['credit_limit'] is not None else None
            if limit is not None and limit<=0:w._invalid('credit_limit','額度須大於零')
            if group!='credit_card' and any(data[f] is not None for f in ('statement_day','due_day','credit_limit')):w._invalid('group','帳單設定僅適用信用卡')
            if action=='create':
                c.execute("INSERT INTO accounts(account_key,display_name,account_type,account_group,currency,is_debt,bucket,created_at,updated_at,statement_day,due_day,credit_limit_minor) VALUES(?,?,?,?,'TWD',?,'living',?,?,?,?,?)",(item_id,label,'credit_card' if group=='credit_card' else 'cash' if group=='cash' else 'other',group,int(group=='credit_card'),stamp,stamp,data['statement_day'],data['due_day'],limit))
            else:c.execute('UPDATE accounts SET display_name=?,is_active=?,statement_day=?,due_day=?,credit_limit_minor=?,updated_at=? WHERE account_key=?',(label,int(not data['archived']),data['statement_day'],data['due_day'],limit,stamp,item_id))
        elif action=='archive':
            if (set(data)!={'id','expected_revision','archived'} or type(data['id']) is not str
                    or type(data['archived']) is not bool):
                w._invalid('request','請提供帳戶、版本及封存狀態')
            before=account(c,data['id'],allow_foreign=True)
            if data['expected_revision']!=revision(before):
                raise WriteError('VERSION_CONFLICT','帳戶已變更，請重新讀取；本次未覆寫')
            # Separate successive archive/restore revisions within the same second.
            updated_at=now.astimezone(TAIPEI).isoformat(timespec='microseconds')
            c.execute('UPDATE accounts SET is_active=?,updated_at=? WHERE account_key=?',
                      (int(not data['archived']),updated_at,data['id']))
        else:
            proof=data.get('expected_preview');inputs={k:v for k,v in data.items() if k!='expected_preview'}
            details=preview(c,action,inputs,now=now)
            if proof!=details['proof']:raise WriteError('VERSION_CONFLICT','預覽後帳戶或交易已變更，請重新預覽；本次未寫入')
            before=account(c,data['id'])
            if action=='opening':c.execute('UPDATE accounts SET opening_date=?,opening_balance_minor=?,updated_at=? WHERE account_key=?',(data['opening_date'],money(data['amount']),stamp,data['id']))
        raw=w._insert_raw_event(c,key=auditkey,source=org.source,event_type='finance_account',stamp=stamp,payload={'request':request,'before':before,'after':account(c,data['id'],allow_foreign=action=='archive'),'preview':details,'actor':org.actor,'client':org.client,'request_id':org.request_id})
        if action=='reconcile':
            diff=money(details['diff'])
            if data['resolution']=='adjusted':
                row=w._Row(idempotency_key=key+'#adjustment',timestamp=data['as_of'],transaction_type='adjustment',account_key=data['id'],amount=Decimal(abs(diff))/100,amount_minor=abs(diff),signed=Decimal(diff)/100,signed_minor=diff,currency='TWD',merchant='對帳調整',note=data['note'] or None)
                adjustment=w._insert_row(c,row,source=org.source,client=org.client,raw_event_id=raw,stamp=stamp)
                w._insert_history(c,adjustment,action='create',actor=org.actor,request_id=org.request_id,before=None,after=row.record(),changed=None,stamp=stamp)
            # Do not overwrite a legacy same-day snapshot. The reconciliation
            # itself is the precise, immutable actual-balance observation.
            c.execute('INSERT INTO reconciliations(reconciliation_id,account_key,as_of,currency,actual_minor,computed_minor,diff_minor,resolution,adjustment_transaction_id,actor,note,created_at) VALUES(?,?,?,\'TWD\',?,?,?,?,?,?,?,?)',(str(uuid.uuid4()),data['id'],data['as_of'],money(data['amount']),money(details['before']),diff,data['resolution'],adjustment,org.actor,data['note'],stamp))
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        check_enabled();c.commit();return {'status':'created' if action=='create' else 'updated','id':data['id']}
    except BaseException as exc:
        w._rollback(c);mapped=w._map_failure(exc)
        if mapped is exc:raise
        raise mapped from exc
