"""Owner templates in namespaced meta records, with atomic core audit/retry.

No schema change and no financial events. Applying a template is an ordinary
new draft, not a write endpoint; dates and idempotency keys are never stored.
"""
import json
import re
import unicodedata

from finance_core import write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import revision,name,KEY
from ledger_api.money import format_minor
from finova_v1.errors import ApiError
from .web_transaction import parse,choices,resolve_expense,account_currency

PREFIX='finova.template.v1:'
ID=re.compile(r'webtpl:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')
LIMIT=50
FIELDS={'type','amount','currency','account_key','category_key','merchant','note','tag_ids'}

def definition(c,data,key,now):
    if type(data) is not dict or set(data) not in (FIELDS,FIELDS|{'project_id'}) or data.get('type') not in ('expense','income'):
        w._invalid('template','範本僅支援一般收入與支出')
    draft=dict(data)
    if data['amount'] is not None and not isinstance(data['amount'],str):w._invalid('amount','金額須為字串或留空')
    draft.update(amount=data['amount'] if data['amount'] is not None else '1',idempotency_key=key,occurred_at=now.replace(microsecond=0).isoformat())
    try:parsed=resolve_expense(c,parse(draft))
    except ApiError as error:raise WriteError(error.code,error.message,details=error.details) from None
    _,expense=parsed
    return {'type':data['type'],'amount':format_minor(expense.minor,getattr(expense,'exponent',2)) if data['amount'] is not None else None,
            'currency':data['currency'],'account_key':expense.account,'category_key':expense.category,
            'merchant':expense.merchant,'note':expense.note or None,'tag_ids':list(parsed.tags),
            **({'project_id':parsed.project} if parsed.project else {})}

def available(c,data):
    accounts,categories=choices(c,foreign=True)
    if data['account_key'] not in accounts:return '帳戶已封存或目前不支援，請修改範本或恢復帳戶'
    if account_currency(c,data['account_key'])!=data['currency']:return '帳戶原幣已不同，請重新選擇帳戶並核對金額'
    if data['category_key'] not in categories:return '分類已隱藏或停用，請修改範本或恢復分類'
    cat=c.execute('SELECT kind FROM categories WHERE category_key=?',(data['category_key'],)).fetchone()
    if not cat or cat[0]!=data['type']:return '分類類型不符，請修改範本'
    existing={r[0] for r in c.execute('SELECT tag_id FROM tags')}
    if any(t not in existing for t in data['tag_ids']):return '部分標籤已不存在，請修改範本'
    if data.get('project_id'):
        row=c.execute('SELECT status FROM projects WHERE project_id=?',(data['project_id'],)).fetchone()
        if not row or row[0] in ('closed','archived'):return '原專案目前已結束或封存，請修改範本'
    return None

def stored(c,template_id):
    row=c.execute('SELECT value FROM meta WHERE key=?',(PREFIX+template_id,)).fetchone()
    if not row:return None
    try:
        data=json.loads(row[0])
        if set(data)!={'id','name','template','deleted','updated_at'} or data['id']!=template_id or type(data['deleted']) is not bool:raise ValueError()
        t=data['template']
        if (type(t) is not dict or set(t) not in (FIELDS,FIELDS|{'project_id'}) or t['type'] not in ('expense','income')
                or t.get('project_id') is not None and (t['type']!='expense' or not isinstance(t['project_id'],str))
                or not isinstance(t['currency'],str) or not re.fullmatch('[A-Z]{3,8}',t['currency'])
                or not isinstance(data['name'],str) or not isinstance(data['updated_at'],str)
                or not all(isinstance(t[k],str) for k in ('account_key','category_key','merchant'))
                or type(t['tag_ids']) is not list or any(not isinstance(x,str) for x in t['tag_ids'])
                or t['amount'] is not None and not isinstance(t['amount'],str)
                or t['note'] is not None and not isinstance(t['note'],str)):raise ValueError()
        return data
    except (ValueError,TypeError,KeyError):raise WriteError('VALIDATION_ERROR','範本資料格式不符，請先核對設定') from None

def snapshot(c):
    result=[]
    for (key,) in c.execute('SELECT key FROM meta WHERE substr(key,1,?)=? ORDER BY key',(len(PREFIX),PREFIX)):
        data=stored(c,key[len(PREFIX):])
        if data['deleted']:continue
        reason=available(c,data['template'])
        result.append({**data,'revision':revision(data),'available':reason is None,'unavailable_reason':reason})
    return {'rows':sorted(result,key=lambda x:(x['name'],x['id'])),'limit':LIMIT}

def mutate(c,action,body,*,now,origin,check_enabled):
    required={'idempotency_key','id'}|({'expected_revision'} if action!='create' else set())|({'name','template'} if action!='delete' else set())
    if action not in ('create','update','delete') or type(body) is not dict or set(body)!=required or not isinstance(body.get('idempotency_key'),str) or not KEY.fullmatch(body['idempotency_key']):w._invalid('request','範本請求欄位或識別碼錯誤')
    if not isinstance(body['id'],str) or not ID.fullmatch(body['id']):w._invalid('id','範本識別碼錯誤')
    if action!='create' and (not isinstance(body['expected_revision'],str) or not re.fullmatch('[a-f0-9]{64}',body['expected_revision'])):w._invalid('expected_revision','請重新讀取範本後再修改')
    data=dict(body)
    if action!='delete':data.update(name=name(body['name']),template=definition(c,body['template'],body['idempotency_key'],now))
    request={'action':action,'body':data};stamp=w._stamp_now(now);org=w._origin({'origin':origin});auditkey='template:'+data['idempotency_key']
    w._begin(c)
    try:
        check_enabled()
        prior=c.execute("SELECT payload_json FROM raw_events WHERE idempotency_key=?",(auditkey,)).fetchall()
        if prior:
            if len(prior)!=1 or json.loads(prior[0][0]).get('request')!=request:raise w._conflict(auditkey)
            check_enabled();c.commit();return {'status':'duplicate','id':data['id']}
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        before=stored(c,data['id'])
        if action=='create':
            if before is not None:w._invalid('id','範本識別碼已使用，請重新開啟表單')
            if len(snapshot(c)['rows'])>=LIMIT:w._invalid('template','常用範本最多 50 個，請先整理既有範本')
        elif before is None or before['deleted']:raise WriteError('NOT_FOUND','找不到這個範本，請重新讀取')
        elif revision(before)!=data['expected_revision']:raise WriteError('VERSION_CONFLICT','範本已在別處變更，請重新讀取；本次未覆寫')
        if action!='delete':
            reason=available(c,data['template'])
            if reason:w._invalid('template',reason)
            if any(x['id']!=data['id'] and unicodedata.normalize('NFC',x['name'])==data['name'] for x in snapshot(c)['rows']):w._invalid('name','已有相同名稱的範本')
            after={'id':data['id'],'name':data['name'],'template':data['template'],'deleted':False,'updated_at':stamp}
        else:after={**before,'deleted':True,'updated_at':stamp}
        c.execute('INSERT INTO meta(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',(PREFIX+data['id'],w._canonical_json(after),stamp))
        w._insert_raw_event(c,key=auditkey,source=org.source,event_type='finance_template',stamp=stamp,payload={'operation':'template','request':request,'before':before,'after':after,'actor':org.actor,'client':org.client,'request_id':org.request_id})
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        check_enabled();c.commit();return {'status':'created' if action=='create' else action+'d','id':data['id']}
    except BaseException as exc:
        w._rollback(c);mapped=w._map_failure(exc)
        if mapped is exc:raise
        raise mapped from exc
