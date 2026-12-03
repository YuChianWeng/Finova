"""Preview and atomically confirm owner data organization."""
from datetime import timedelta
import json
import re

from finance_core import accounts_write as a, write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import KEY
from finova_v1.errors import ApiError
from finova_v1.store import SAFE_ID_MAX
from ledger_api.money import format_minor

from . import account_merge, organization_refs
from .account_cleanup import limited
from .lifecycle import subject
from .web_transaction import choices
from .card_book import has_refund_history, matched

ACTIONS = ('category-merge','purge','bulk-undo')
BULK_ACTIONS = {'category':'批次分類','add-tag':'批次加入標籤','remove-tag':'批次移除標籤'}
PURGE_CONFIRMATION = '永久清理'
FIELDS = {'action','source','target'}


def bulk_events(c, now):
    cursor=c.execute("""SELECT id,created_at,payload_json FROM raw_events
                        WHERE idempotency_key LIKE 'bulk-edit:%' AND event_type=? ORDER BY id DESC LIMIT 100""",
                     (w.EVENT_TYPE_UPDATE,))
    for event_id,created,raw in cursor:
        data=json.loads(raw)
        action=data.get('request',{}).get('action')
        if data.get('operation')=='bulk_metadata' and action in BULK_ACTIONS and now<a.instant(created)+timedelta(days=30):
            yield event_id,created,data


def listing(c, now):
    _,categories=choices(c)
    _,all_categories=choices(c,readable=True)
    events=[{'id':str(event_id),'date':created,'name':BULK_ACTIONS[data['request']['action']],
             'count':len(data['ids'])} for event_id,created,data in bulk_events(c,now)]
    return {'categories':[{'id':key,'name':name,'kind':kind,'parent':parent,'available':key in categories}
              for key,name,kind,parent in c.execute('SELECT category_key,display_name,kind,parent_category FROM categories ORDER BY sort_order,display_name,category_key')
              if key in all_categories],
            'batches':events}


def category_plan(c, source, target):
    _,available=choices(c)
    _,readable=choices(c,readable=True)
    if source==target or source not in readable or target not in available:
        w._invalid('category','請選擇不同的來源與啟用目標分類')
    old,new=[a.rows(c,'SELECT * FROM categories WHERE category_key=?',(key,))[0] for key in (source,target)]
    if old['kind']!=new['kind'] or source==new['parent_category']:
        w._invalid('category','分類須屬相同收支類型，目標不能是來源的子分類')
    blockers=[]
    for table,column,label in [('categories','parent_category','子分類'),('category_aliases','category_key','分類別名'),
                               ('budgets','category_key','預算'),('project_budgets','category_key','專案預算')]:
        if c.execute(f'SELECT 1 FROM {table} WHERE {column}=? LIMIT 1',(source,)).fetchone():
            blockers.append('來源有'+label+'，請先處理該關聯')
    if c.execute("SELECT 1 FROM transactions_trash WHERE json_extract(row_json,'$.category_key')=? LIMIT 1",(source,)).fetchone():
        blockers.append('來源仍被最近刪除的交易使用')
    records=a.rows(c,'SELECT * FROM transactions WHERE category_key=? ORDER BY id LIMIT 501',(source,))
    if len(records)>500:
        w._invalid('category','來源超過 500 筆，無法完整預覽')
    refs=organization_refs.snapshot(c,'category_key',source,target)
    migrations,errors=organization_refs.plan(c,refs,'category_key',source,target)
    blockers.extend(errors)
    if old['is_hidden'] and not records and not migrations and not blockers:
        blockers.append('來源已隱藏，沒有交易或關聯需要搬移')
    changes=[]
    for row in records:
        if matched(c,row['id']) or has_refund_history(c,row['id']):
            blockers.append('來源有帳單配對或退款關聯，請先核對')
            break
        if (row['transaction_type']!=old['kind'] or row['status']!='confirmed' or row['currency']!='TWD'
                or row['fee_of_transaction_id'] is not None or row['transfer_group_id'] is not None
                or row['project_id'] is not None or row['recurring_rule_id'] is not None):
            blockers.append('來源含非一般已確認台幣收支，請先核對')
            break
        tags=w._fetch_tags(c,row['id'])
        changes.append((row,tags,target,tags))
    linked=account_merge.related(c,records,limited=limited)
    if any(linked.get('links',{}).values()):
        blockers.append('有交易被其他帳務功能引用，請先核對')
    evidence={'source':old,'target':new,'transactions':records,'refs':refs,'tags':[item[1] for item in changes]}
    return {'title':old['display_name']+' → '+new['display_name'],'confirm':old['display_name'],'rows':row_labels(c,records),
            'refs':reference_labels(migrations),'blockers':blockers,
            'notice':'交易與範本改用目標，之後的報表會按目標歸組。來源分類保留識別碼並隱藏。'}, evidence, (changes,migrations)


def row_labels(c, rows):
    accounts=dict(c.execute('SELECT account_key,display_name FROM accounts'))
    return [{'id':row['id'],'date':row['date'],'name':row['merchant'] or '未命名紀錄',
             'account':accounts.get(row['account_key'],row['account_key']),
             'amount':format_minor(row['amount_minor'],2) if row['currency']=='TWD' and type(row['amount_minor']) is int else None,
             'kind':row['transaction_type']} for row in rows]


def reference_labels(rows):
    return [{'type':row['type'],'name':row['name']} for row in rows]


def purge_plan(c, now):
    expired=[]
    blocked=0
    unchecked=0
    for row in limited(c,'SELECT * FROM transactions_trash ORDER BY id'):
        if now<a.instant(row['purge_after']):
            continue
        if len(expired)==50:
            unchecked+=1
            continue
        original=w._decode_trash(row)
        if (original['transaction_type'] not in ('income','expense') or original['currency']!='TWD'
                or original['status']!='confirmed' or original['transfer_group_id'] is not None
                or original['fee_of_transaction_id'] is not None or original['project_id'] is not None
                or original['recurring_rule_id'] is not None
                or (row['delete_reason'] or '').startswith('account-cleanup:')
                or matched(c,row['id']) or has_refund_history(c,row['id'])
                or not KEY.fullmatch(original['idempotency_key'].removeprefix('finova:'))):
            blocked+=1
            continue
        raw=c.execute("SELECT id FROM raw_events WHERE id=? AND idempotency_key=? AND event_type=? AND source='web'",
                      (original['raw_event_id'],original['idempotency_key'],w.EVENT_TYPE_CREATE)).fetchone()
        evidence=account_merge.related(c,[original],limited=limited)
        if not raw or evidence['rows'] or any(evidence['links'].values()) or len(evidence['trash'])!=1:
            blocked+=1
            continue
        expired.append((row,original))
    return {'title':'清理已到期的一般收支','confirm':PURGE_CONFIRMATION,'rows':row_labels(c,(original for _,original in expired)),
            'refs':[],'blockers':[] if expired else ['目前沒有符合條件的到期交易'],
            'notice':f'本次最多清理 50 筆。另有 {unchecked} 筆到期資料留待下一次核對，{blocked} 筆因關聯或缺少防重送紀錄保留。清理後無法復原，原稽核與識別碼保留。'}, expired, expired


def undo_plan(c, source, now):
    if not re.fullmatch('[1-9][0-9]{0,15}',source) or int(source)>SAFE_ID_MAX:
        w._invalid('batch','請選擇批次操作')
    event=next((entry for entry in bulk_events(c,now) if str(entry[0])==source),None)
    if event is None:
        w._invalid('batch','找不到可預覽的批次操作或已超過 30 天')
    event_id,_,data=event
    changes=[]
    blockers=[]
    evidence=[]
    descriptions=[]
    _,available_categories=choices(c)
    _,readable_categories=choices(c,readable=True)
    tag_names=dict(c.execute('SELECT tag_id,name FROM tags'))
    ids=data['ids']
    if type(ids) is not list or not 1<=len(ids)<=50 or len(set(ids))!=len(ids):
        w._invalid('batch','批次操作紀錄不完整')
    for tx_id in ids:
        row=w._fetch_transaction(c,tx_id)
        revisions=a.rows(c,"SELECT before_json,after_json FROM transaction_history WHERE transaction_id=? AND request_id=? AND action='update'",(tx_id,data['request_id']))
        if row is None or len(revisions)!=1:
            blockers.append('有交易已刪除或缺少修改紀錄')
            continue
        if matched(c,tx_id) or has_refund_history(c,tx_id):
            blockers.append('有交易帶帳單或退款關聯，請先核對')
            continue
        try:
            subject(c,tx_id)
        except ApiError as error:
            blockers.append(error.message)
            continue
        tags=w._fetch_tags(c,tx_id)
        current=w._record(row,tags)
        before=json.loads(revisions[0]['before_json'])
        after=json.loads(revisions[0]['after_json'])
        after['tag_ids'].sort()
        if current!=after:
            blockers.append('有交易在批次修改後已變更，整批略過')
            continue
        old_category=before['category_key']
        old_tags=tuple(sorted(before['tag_ids']))
        original_category=c.execute('SELECT 1 FROM categories WHERE category_key=? AND is_active=1 AND kind=?',(old_category,row['transaction_type'])).fetchone()
        if not original_category or old_category not in available_categories or set(old_tags)-tag_names.keys():
            blockers.append('原分類或標籤已無法使用')
            continue
        detail=[]
        if row['category_key']!=old_category:
            detail.append(readable_categories[row['category_key']]+' → '+available_categories[old_category])
        for tag_ids,label in ((set(old_tags)-set(tags),'加回標籤'),(set(tags)-set(old_tags),'移除標籤')):
            if tag_ids:
                detail.append(label+'「'+'、'.join(tag_names[tag] for tag in sorted(tag_ids))+'」')
        descriptions.append('，'.join(detail))
        changes.append((row,tags,old_category,old_tags))
        evidence.append((current,revisions[0]))
    rows=row_labels(c,(change[0] for change in changes))
    for row,description in zip(rows,descriptions):
        row['change']=description
    return {'title':BULK_ACTIONS[data['request']['action']],'confirm':'復原批次',
            'rows':rows,'refs':[],'blockers':list(dict.fromkeys(blockers)),
            'notice':'只回復原分類或標籤。交易金額、日期與帳戶沿用目前紀錄。'}, (event_id,evidence), changes


def prepare(c, body, now):
    if (type(body) is not dict or set(body)!=FIELDS or body['action'] not in ACTIONS
            or not isinstance(body['source'],str) or not isinstance(body['target'],str)
            or len(body['source'])>100 or len(body['target'])>100):
        w._invalid('request','請選擇整理操作')
    action=body['action']
    if action=='category-merge':
        plan,evidence,changes=category_plan(c,body['source'],body['target'])
    elif action=='purge' and body['source']==body['target']=='':
        plan,evidence,changes=purge_plan(c,now)
    elif action=='bulk-undo' and body['target']=='':
        plan,evidence,changes=undo_plan(c,body['source'],now)
    else:
        w._invalid('request','整理操作欄位不符')
    plan['proof']=a.digest({'inputs':body,'evidence':evidence,'preview':plan})
    return plan, changes


def mutate(c, body, *, now, origin, check_enabled):
    if (type(body) is not dict or set(body)!=FIELDS | {'expected_preview','confirmation','idempotency_key'}
            or not isinstance(body['idempotency_key'],str) or not KEY.fullmatch(body['idempotency_key'])
            or not isinstance(body['expected_preview'],str) or not re.fullmatch('[a-f0-9]{64}',body['expected_preview'])
            or not isinstance(body['confirmation'],str)):
        w._invalid('request','請先預覽後再確認')
    key='organization:'+body['idempotency_key']
    stamp=w._stamp_now(now)
    org=w._origin({'origin':origin})
    w._begin(c)
    try:
        check_enabled()
        prior=c.execute('SELECT payload_json FROM raw_events WHERE idempotency_key=?',(key,)).fetchall()
        if prior:
            saved=json.loads(prior[0][0])
            if len(prior)!=1 or saved['request']!=body:
                raise w._conflict(key)
            check_enabled()
            c.commit()
            return {'status':'duplicate','count':len(saved['ids'])}
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        plan, changes=prepare(c,{field:body[field] for field in FIELDS},now)
        if plan['proof']!=body['expected_preview']:
            raise WriteError('VERSION_CONFLICT','預覽已變更，請重新核對')
        if plan['blockers'] or body['confirmation']!=plan['confirm']:
            w._invalid('confirmation','請先排除阻擋原因並輸入確認文字')
        action=body['action']
        migrated=[]
        if action=='purge':
            ids=[row['id'] for row,_ in changes]
            for row,_ in changes:
                c.execute('DELETE FROM transactions_trash WHERE id=?',(row['id'],))
                w._insert_history(c,row['id'],action='purge',actor=org.actor,request_id=org.request_id,
                                  before=None,after=None,changed=None,stamp=stamp)
        else:
            if action=='category-merge':
                changes,migrated=changes
                organization_refs.apply(c,migrated,stamp)
                c.execute('UPDATE categories SET is_hidden=1,updated_at=? WHERE category_key=?',(stamp,body['source']))
            records=[w._Change(before=row,before_tags=tags,after=dict(row,category_key=category,version=w._version_of(row)+1,updated_at=stamp),after_tags=after_tags)
                     for row,tags,category,after_tags in changes]
            ids=[tx_id for tx_id,_ in w._apply_changes(c,records,action=w.ACTION_UPDATE,origin=org,stamp=stamp)]
        w._insert_raw_event(c,key=key,source=org.source,event_type='finance_organization',stamp=stamp,
                            payload={'request':body,'ids':ids,'references':migrated,'actor':org.actor,'request_id':org.request_id})
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        check_enabled()
        c.commit()
        return {'status':'updated','count':len(ids)}
    except BaseException as error:
        w._rollback(c)
        mapped=w._map_failure(error)
        if mapped is error:
            raise
        raise mapped from error
