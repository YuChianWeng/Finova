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

ACTIONS = ('category-merge','purge','purge-groups','bulk-undo')
BULK_ACTIONS = {'category':'批次分類','add-tag':'批次加入標籤','remove-tag':'批次移除標籤',
                'project':'批次歸入專案','clear-project':'批次移出專案'}
PURGE_CONFIRMATION = '永久清理'
FIELDS = {'action','source','target'}
BUDGET_POLICIES = ('','keep-target','use-source')
BUDGET_TABLES = {'budgets':'effective_from','project_budgets':'project_id'}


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
    from .trash_maintenance import schedule
    _,categories=choices(c)
    _,all_categories=choices(c,readable=True)
    events=[{'id':str(event_id),'date':created,'name':BULK_ACTIONS[data['request']['action']],
             'count':len(data['ids'])} for event_id,created,data in bulk_events(c,now)]
    return {'categories':[{'id':key,'name':name,'kind':kind,'parent':parent,'available':key in categories}
              for key,name,kind,parent in c.execute('SELECT category_key,display_name,kind,parent_category FROM categories ORDER BY sort_order,display_name,category_key')
              if key in all_categories],
            'batches':events,'schedule':schedule(c)}


def category_budgets(c, source, target, children, policy):
    scopes=[source,target,*(child['category_key'] for child in children)]
    placeholders=','.join('?' for _ in scopes)
    precisions=dict(c.execute('SELECT code,minor_exponent FROM currencies'))
    projects=dict(c.execute('SELECT project_id,name FROM projects'))
    evidence={}
    changes=[]
    labels=[]
    conflicts=0
    for table,dimension in BUDGET_TABLES.items():
        rows=limited(c,f'SELECT * FROM {table} WHERE category_key IN ({placeholders}) ORDER BY currency,{dimension},category_key',scopes)
        evidence[table]=rows
        involved_currencies={row['currency'] for row in rows if row['category_key']==source}
        targets={(row['currency'],row[dimension]):row for row in rows if row['category_key']==target}
        for row in rows:
            currency=row['currency']
            unit=row[dimension] if table=='budgets' else projects[row[dimension]]
            if row['category_key']!=source:
                if row['category_key']==target and currency in involved_currencies and table=='budgets':
                    labels.append({'type':'budget','name':f'目標原設定 · {unit} · {currency} {format_minor(row["amount_minor"],precisions[currency])}'})
                elif row['category_key']!=target:
                    child=next(child for child in children if child['category_key']==row['category_key'])
                    labels.append({'type':'budget','name':f'{child["display_name"]} · {unit} · {currency} {format_minor(row["amount_minor"],precisions[currency])} · 保留原子分類預算'})
                continue
            duplicate=targets.get((currency,row[dimension]))
            value=format_minor(row['amount_minor'],precisions[currency])
            if row.get('rollover'):value+='（結轉）'
            if duplicate:
                conflicts+=1
                existing=format_minor(duplicate['amount_minor'],precisions[currency])
                if duplicate.get('rollover'):existing+='（結轉）'
                labels.append({'type':'budget','name':f'{unit} · {currency} 來源 {value} ／目標 {existing} · 同一設定有兩筆'})
            else:
                labels.append({'type':'budget','name':f'{unit} · {currency} {value} · 搬到目標'})
            changes.append({'table':table,'source':row,'target':duplicate,'policy':policy})
    return changes,labels,conflicts,evidence


def apply_category_budgets(c, changes, target, stamp):
    for change in changes:
        table=change['table']
        dimension=BUDGET_TABLES[table]
        row=change['source']
        where=f'WHERE category_key=? AND currency=? AND {dimension}=?'
        scope=(row['currency'],row[dimension])
        if change['target']:
            drop=row['category_key'] if change['policy']=='keep-target' else target
            c.execute(f'DELETE FROM {table} {where}',(drop,*scope))
            if change['policy']=='keep-target':
                continue
        if table=='budgets':
            c.execute(f'UPDATE budgets SET category_key=?,updated_at=? {where}',(target,stamp,row['category_key'],*scope))
        else:
            c.execute(f'UPDATE project_budgets SET category_key=? {where}',(target,row['category_key'],*scope))


def category_plan(c, source, target, policy=''):
    _,available=choices(c)
    _,readable=choices(c,readable=True)
    if source==target or source not in readable or target not in available:
        w._invalid('category','請選擇不同的來源與啟用目標分類')
    old,new=[a.rows(c,'SELECT * FROM categories WHERE category_key=?',(key,))[0] for key in (source,target)]
    if old['kind']!=new['kind'] or source==new['parent_category']:
        w._invalid('category','分類須屬相同收支類型，目標不能是來源的子分類')
    blockers=[]
    children=limited(c,'SELECT * FROM categories WHERE parent_category=? ORDER BY category_key',(source,))
    target_children=limited(c,'SELECT * FROM categories WHERE parent_category=? ORDER BY category_key',(target,))
    aliases=limited(c,'SELECT * FROM category_aliases WHERE category_key=? ORDER BY alias',(source,))
    if children and new['parent_category'] is not None:
        blockers.append('來源有子分類，目標須選主分類')
    target_names={row['display_name'] for row in target_children if row['is_active']}
    for child in children:
        if child['kind']!=new['kind'] or c.execute('SELECT 1 FROM categories WHERE parent_category=?',(child['category_key'],)).fetchone():
            blockers.append('子分類層級或收支類型須先核對')
            break
        if child['is_active'] and child['display_name'] in target_names:
            blockers.append('目標已有同名子分類「'+child['display_name']+'」，請先核對')
    budget_changes,budget_labels,conflicts,budget_evidence=category_budgets(c,source,target,children,policy)
    if conflicts and not policy:
        blockers.append('請選擇如何處理重複預算，再重新預覽')
    if c.execute("SELECT 1 FROM transactions_trash WHERE json_extract(row_json,'$.category_key')=? LIMIT 1",(source,)).fetchone():
        blockers.append('來源仍被最近刪除的交易使用')
    records=a.rows(c,'SELECT * FROM transactions WHERE category_key=? ORDER BY id LIMIT 501',(source,))
    if len(records)>500:
        w._invalid('category','來源超過 500 筆，無法完整預覽')
    refs=organization_refs.snapshot(c,'category_key',source,target)
    migrations,errors=organization_refs.plan(c,refs,'category_key',source,target)
    blockers.extend(errors)
    if old['is_hidden'] and not (records or migrations or children or aliases or budget_changes or blockers):
        blockers.append('來源已隱藏，沒有交易或關聯需要搬移')
    changes=[]
    for row in records:
        if matched(c,row['id']) or has_refund_history(c,row['id']):
            blockers.append('來源有帳單配對或退款關聯，請先核對')
            break
        if (row['transaction_type']!=old['kind'] or row['status']!='confirmed'
                or row['fee_of_transaction_id'] is not None or row['transfer_group_id'] is not None
                or row['recurring_rule_id'] is not None):
            blockers.append('來源含關聯交易或未確認收支，請先核對')
            break
        tags=w._fetch_tags(c,row['id'])
        changes.append((row,tags,target,tags))
    linked=account_merge.related(c,records,limited=limited)
    if any(linked.get('links',{}).values()):
        blockers.append('有交易被其他帳務功能引用，請先核對')
    related={'children':children,'target_children':target_children,'aliases':aliases,'budgets':budget_evidence}
    evidence={'source':old,'target':new,'transactions':records,'refs':refs,'linked':linked,'related':related,'tags':[item[1] for item in changes]}
    labels=reference_labels(migrations)+budget_labels
    labels.extend({'type':'child','name':row['display_name']} for row in children)
    labels.extend({'type':'alias','name':row['alias']} for row in aliases)
    return {'title':old['display_name']+' → '+new['display_name'],'confirm':old['display_name'],'rows':row_labels(c,records),
            'refs':labels,'blockers':list(dict.fromkeys(blockers)),'budget_conflicts':conflicts,
            'notice':'來源交易改用目標。子分類保留原交易及預算，移入目標後按新主分類統計。月度預算仍按生效月份沿用。來源分類保留識別碼並隱藏。'}, evidence, (changes,migrations,related,budget_changes)


def row_labels(c, rows):
    accounts=dict(c.execute('SELECT account_key,display_name FROM accounts'))
    precisions=dict(c.execute('SELECT code,minor_exponent FROM currencies'))
    return [{'id':row['id'],'date':row['date'],'name':row['merchant'] or '未命名紀錄',
             'account':accounts.get(row['account_key'],row['account_key']),
             'currency':row['currency'],
             'amount':format_minor(row['amount_minor'],precisions[row['currency']]) if row['currency'] in precisions and type(row['amount_minor']) is int else None,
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
        old_project=before.get('project_id')
        if row['project_id']!=old_project:
            project=c.execute('SELECT name,status FROM projects WHERE project_id=?',(old_project,)).fetchone() if old_project else None
            if old_project and not project:
                blockers.append('原專案已不存在')
                continue
            detail.append('回復至'+project[0] if project else '移出專案')
        if row['category_key']!=old_category:
            detail.append(readable_categories[row['category_key']]+' → '+available_categories[old_category])
        for tag_ids,label in ((set(old_tags)-set(tags),'加回標籤'),(set(tags)-set(old_tags),'移除標籤')):
            if tag_ids:
                detail.append(label+'「'+'、'.join(tag_names[tag] for tag in sorted(tag_ids))+'」')
        descriptions.append('，'.join(detail))
        changes.append((row,tags,{'category_key':old_category,'project_id':old_project},old_tags))
        evidence.append((current,revisions[0]))
    rows=row_labels(c,(change[0] for change in changes))
    for row,description in zip(rows,descriptions):
        row['change']=description
    return {'title':BULK_ACTIONS[data['request']['action']],'confirm':'復原批次',
            'rows':rows,'refs':[],'blockers':list(dict.fromkeys(blockers)),
            'notice':'回復修改前的分類、標籤或專案。交易金額、日期與帳戶沿用目前紀錄。'}, (event_id,evidence), changes


def prepare(c, body, now):
    if (type(body) is not dict or set(body) not in (FIELDS,FIELDS|{'budget_policy'}) or body['action'] not in ACTIONS
            or 'budget_policy' in body and (body['action']!='category-merge' or body['budget_policy'] not in BUDGET_POLICIES)
            or not isinstance(body['source'],str) or not isinstance(body['target'],str)
            or len(body['source'])>100 or len(body['target'])>100):
        w._invalid('request','請選擇整理操作')
    action=body['action']
    if action=='category-merge':
        plan,evidence,changes=category_plan(c,body['source'],body['target'],body.get('budget_policy',''))
    elif action=='purge' and body['source']==body['target']=='':
        plan,evidence,changes=purge_plan(c,now)
    elif action=='purge-groups' and body['source']==body['target']=='':
        from .trash_maintenance import groups
        changes,blocked,deferred=groups(c,now)
        evidence=changes
        rows=[]
        refs=[]
        for index,(kind,_,items) in enumerate(changes,1):
            name='整戶刪除' if kind=='account' else '轉帳／繳卡費'
            refs.append({'type':'group','name':f'{name} {index} · {len(items)} 筆'})
            rows.extend(dict(row,change=f'第 {index} 組 · {name}') for row in row_labels(c,(original for _,original in items)))
        plan={'title':'清理到期整組交易','confirm':PURGE_CONFIRMATION,'rows':rows,'refs':refs,
              'blockers':[] if rows else ['目前沒有可清理的完整到期組合'],
              'notice':f'確認後永久清理所列垃圾桶資料，原交易識別碼與稽核保留。{blocked} 組需核對，{deferred} 組留待下一批。'}
    elif action=='bulk-undo' and body['target']=='':
        plan,evidence,changes=undo_plan(c,body['source'],now)
    else:
        w._invalid('request','整理操作欄位不符')
    plan['proof']=a.digest({'inputs':body,'evidence':evidence,'preview':plan})
    return plan, changes


def mutate(c, body, *, now, origin, check_enabled):
    required=FIELDS|{'expected_preview','confirmation','idempotency_key'}
    if (type(body) is not dict or set(body) not in (required,required|{'budget_policy'})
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
        plan, changes=prepare(c,{field:body[field] for field in FIELDS|{'budget_policy'} if field in body},now)
        if plan['proof']!=body['expected_preview']:
            raise WriteError('VERSION_CONFLICT','預覽已變更，請重新核對')
        if plan['blockers'] or body['confirmation']!=plan['confirm']:
            w._invalid('confirmation','請先排除阻擋原因並輸入確認文字')
        action=body['action']
        migrated=[]
        category_evidence=None
        if action=='purge-groups':
            from .trash_maintenance import apply
            ids=apply(c,changes,org=org,stamp=stamp)
        elif action=='purge':
            from .record_extras import purge
            ids=[row['id'] for row,_ in changes]
            for row,_ in changes:
                c.execute('DELETE FROM transactions_trash WHERE id=?',(row['id'],))
                purge(c,row['id'])
                w._insert_history(c,row['id'],action='purge',actor=org.actor,request_id=org.request_id,
                                  before=None,after=None,changed=None,stamp=stamp)
        else:
            if action=='category-merge':
                changes,migrated,related,budget_changes=changes
                organization_refs.apply(c,migrated,stamp)
                apply_category_budgets(c,budget_changes,body['target'],stamp)
                c.execute('UPDATE categories SET parent_category=?,updated_at=? WHERE parent_category=?',
                          (body['target'],stamp,body['source']))
                c.execute('UPDATE category_aliases SET category_key=? WHERE category_key=?',(body['target'],body['source']))
                c.execute('UPDATE categories SET is_hidden=1,updated_at=? WHERE category_key=?',(stamp,body['source']))
                category_evidence={'children':related['children'],'aliases':related['aliases'],'budget_changes':budget_changes}
            records=[w._Change(before=row,before_tags=tags,
                               after=row|({'category_key':value} if action=='category-merge' else value)|
                                     {'version':w._version_of(row)+1,'updated_at':stamp},after_tags=after_tags)
                     for row,tags,value,after_tags in changes]
            ids=[tx_id for tx_id,_ in w._apply_changes(c,records,action=w.ACTION_UPDATE,origin=org,stamp=stamp)]
        w._insert_raw_event(c,key=key,source=org.source,event_type='finance_organization',stamp=stamp,
                            payload={'request':body,'ids':ids,'references':migrated,'category_changes':category_evidence,
                                     'actor':org.actor,'request_id':org.request_id})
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
