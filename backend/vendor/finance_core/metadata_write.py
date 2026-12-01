"""Schema-2 metadata operations sharing core locking, invariant and audit rules.

No account/category remapping or deletion of ledger history. Metadata revisions
are hashes of the complete current record, so legacy writers cannot evade a
stale-edit check by omitting an updated_at bump. Request keys are durable audit
keys; a lost response is retried with the exact same body.
"""
import hashlib
import json
import re
import unicodedata

from . import write as w
from .errors import WriteError

KEY = re.compile(r'web:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')
ID = re.compile(r'(?:webcat|webtag):[0-9a-f-]{36}\Z')


def revision(row):
    return hashlib.sha256(w._canonical_json(dict(row)).encode()).hexdigest()


def snapshot(c,kind):
    table='categories' if kind=='categories' else 'tags'
    idcol='category_key' if kind=='categories' else 'tag_id'
    cur=c.execute('SELECT * FROM '+table+' ORDER BY sort_order,'+idcol)
    names=[d[0] for d in cur.description]
    result=[]
    for values in cur:
        row=dict(zip(names,values))
        if kind=='categories' and (row['kind'] not in ('expense','income') or not row['is_active']): continue
        item={'id':row[idcol],'name':row['display_name'] if kind=='categories' else row['name'],
              'revision':revision(row),'sort_order':row['sort_order']}
        if kind=='categories': item.update(kind=row['kind'],parent_key=row['parent_category'],is_hidden=bool(row['is_hidden']))
        result.append(item)
    return result


def name(value):
    if not isinstance(value,str): w._invalid('name','請輸入名稱')
    value=unicodedata.normalize('NFC',value.strip())
    if not 1<=len(value)<=40 or any(unicodedata.category(ch).startswith('C') for ch in value):
        w._invalid('name','名稱須為 1–40 個可見字元')
    return value


def mutate(c,kind,action,body,*,now,origin,check_enabled):
    if kind not in ('categories','tags') or action not in ('create','update','delete') or type(body) is not dict:
        w._invalid('request','不支援的管理操作')
    if kind=='categories' and action=='delete': w._invalid('action','分類請使用隱藏，保留歷史對應')
    keys={'idempotency_key','id','name'}
    if kind=='categories':keys|=({'kind','parent_key'} if action=='create' else {'is_hidden'})
    if action!='create':keys.add('expected_revision')
    if action=='delete':keys-={'name'}
    if set(body)!=keys or not isinstance(body.get('idempotency_key'),str) or not KEY.fullmatch(body['idempotency_key']):
        w._invalid('request','請求欄位或識別碼錯誤')
    item_id=body.get('id')
    if not isinstance(item_id,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}',item_id): w._invalid('id','識別碼錯誤')
    if action=='create' and (not ID.fullmatch(item_id) or not item_id.startswith('webcat:' if kind=='categories' else 'webtag:')):
        w._invalid('id','請使用本表單產生的識別碼')
    data=dict(body)
    if action!='delete':data['name']=name(body['name'])
    if kind=='categories':
        if action=='create' and (body['kind'] not in ('expense','income') or body['parent_key'] is not None and not isinstance(body['parent_key'],str)):
            w._invalid('kind','請選收入或支出及有效主分類')
        if action=='update' and type(body['is_hidden']) is not bool:w._invalid('is_hidden','隱藏狀態錯誤')
    if action!='create' and (not isinstance(body['expected_revision'],str) or not re.fullmatch('[a-f0-9]{64}',body['expected_revision'])):
        w._invalid('expected_revision','請重新讀取後再修改')
    request={'kind':kind,'action':action,'body':data}
    stamp=w._stamp_now(now);org=w._origin({'origin':origin})
    table='categories' if kind=='categories' else 'tags';idcol='category_key' if kind=='categories' else 'tag_id'
    auditkey='metadata:'+data['idempotency_key']
    w._begin(c)
    try:
        check_enabled()
        prior=c.execute("SELECT payload_json FROM raw_events WHERE idempotency_key=?",(auditkey,)).fetchall()
        if prior:
            if len(prior)!=1 or json.loads(prior[0][0]).get('request')!=request:raise w._conflict(auditkey)
            check_enabled();c.commit();return {'status':'duplicate','id':item_id}
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        cur=c.execute('SELECT * FROM '+table+' WHERE '+idcol+'=?',(item_id,));row=cur.fetchone()
        before=dict(zip([d[0] for d in cur.description],row)) if row else None
        if action=='create':
            if before is not None:raise WriteError('VALIDATION_ERROR','這個識別碼已存在，請重新讀取')
        elif before is None:raise WriteError('NOT_FOUND','找不到這個項目，請重新讀取')
        elif revision(before)!=data['expected_revision']:raise WriteError('VERSION_CONFLICT','內容已在別處變更，請重新讀取；本次未覆寫')
        if kind=='categories':
            if action=='update' and (before['kind'] not in ('expense','income') or not before['is_active']):w._invalid('id','此分類不開放修改')
            catkind=data['kind'] if action=='create' else before['kind']
            parent=data['parent_key'] if action=='create' else before['parent_category']
            if parent:
                p=c.execute('SELECT kind,parent_category,is_active,is_hidden FROM categories WHERE category_key=?',(parent,)).fetchone()
                if not p or p[0]!=catkind or p[1] or not p[2] or p[3] and (action=='create' or not data['is_hidden']):
                    w._invalid('parent_key','主分類必須啟用、同類型且最多兩層；請先恢復主分類')
            duplicate=c.execute('SELECT 1 FROM categories WHERE category_key<>? AND kind=? AND parent_category IS ? AND is_active=1 AND display_name=?',(item_id,catkind,parent,data['name'])).fetchone()
            if duplicate:w._invalid('name','同一層已有相同名稱的分類')
            if action=='create':
                c.execute('INSERT INTO categories(category_key,display_name,parent_category,kind,created_at,updated_at) VALUES(?,?,?,?,?,?)',(item_id,data['name'],parent,catkind,stamp,stamp))
            else:
                c.execute('UPDATE categories SET display_name=?,is_hidden=?,updated_at=? WHERE category_key=?',(data['name'],int(data['is_hidden']),stamp,item_id))
        else:
            if action=='delete':
                # Trash and templates are references too, even without an FK.
                linked=c.execute('SELECT 1 FROM transaction_tags WHERE tag_id=? LIMIT 1',(item_id,)).fetchone()
                trash=any(item_id in json.loads(r[0]).get('tag_ids',[]) for r in c.execute('SELECT row_json FROM transactions_trash'))
                rules=any(item_id in json.loads(r[0]).get('tag_ids',[]) for r in c.execute('SELECT template_json FROM recurring_rules'))
                if linked or trash or rules:w._invalid('id','標籤仍被紀錄、最近刪除或週期範本使用，請保留或改名')
                c.execute('DELETE FROM tags WHERE tag_id=?',(item_id,))
            else:
                if c.execute('SELECT 1 FROM tags WHERE tag_id<>? AND name=?',(item_id,data['name'])).fetchone():w._invalid('name','已有相同名稱的標籤')
                if action=='create':c.execute('INSERT INTO tags(tag_id,name,created_at,updated_at) VALUES(?,?,?,?)',(item_id,data['name'],stamp,stamp))
                else:c.execute('UPDATE tags SET name=?,updated_at=? WHERE tag_id=?',(data['name'],stamp,item_id))
        after=next((r for r in snapshot(c,kind) if r['id']==item_id),None)
        w._insert_raw_event(c,key=auditkey,source=org.source,event_type='finance_metadata',stamp=stamp,
                            payload={'operation':'metadata','request':request,'before':before,'after':after,
                                     'actor':org.actor,'client':org.client,'request_id':org.request_id})
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        check_enabled();c.commit();return {'status':'created' if action=='create' else action+'d','id':item_id}
    except BaseException as exc:
        w._rollback(c)
        mapped=w._map_failure(exc)
        if mapped is exc:raise
        raise mapped from exc
