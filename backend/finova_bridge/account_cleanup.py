"""Explicit, reversible account cleanup using the shared core's row lifecycle."""
from datetime import datetime, timedelta
import json
import re

from finance_core import accounts_write as a, write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import KEY
from ledger_api.timeutil import TAIPEI
from ledger_api.money import exact_minor
from . import account_state as state
from .account_tools import dependency_counts

PREFIX = 'finova.account-operation.v1:'
OP = re.compile(r'webop:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')
MAX_MOVE = 500
MAX_CONTEXT = 20000
RETENTION = 30
DEPENDENCIES = ('transactions_trash','account_aliases','balance_snapshots','reconciliations','loans','loan_payments','savings_goals','templates','recurring_rules')


def limited(c, sql, args=()):
    values = a.rows(c,sql+' LIMIT ?',(*args,MAX_CONTEXT+1))
    if len(values)>MAX_CONTEXT:
        w._invalid('account','關聯超過本批可完整核對範圍，暫不處理；未截斷預覽')
    return values


def context(c, source, target):
    ids = list(dict.fromkeys([source]+([target] if target else [])))
    marks = ','.join('?' for _ in ids)
    result = {}
    for table,column,order in [('accounts','account_key','account_key'),('transactions','account_key','id'),
        ('transactions_trash','account_key','id'),('account_aliases','account_key','alias'),
        ('balance_snapshots','account_key','id'),('reconciliations','account_key','reconciliation_id'),
        ('loans','linked_account_key','loan_key'),('loan_payments','payment_account_key','id'),
        ('savings_goals','linked_account_key','goal_id')]:
        result[table]=limited(c,f'SELECT * FROM {table} WHERE {column} IN ({marks}) ORDER BY {order}',ids)
    txids=[row['id'] for row in result['transactions']]+[row['id'] for row in result['transactions_trash']]
    if len(txids)>MAX_CONTEXT:w._invalid('account','關聯交易超過本批可完整核對範圍')
    if txids:
        binds=','.join('?' for _ in txids)
        result['tags']=limited(c,f'SELECT * FROM transaction_tags WHERE transaction_id IN ({binds}) ORDER BY transaction_id,tag_id',txids)
        result['history']=limited(c,f'SELECT * FROM transaction_history WHERE transaction_id IN ({binds}) ORDER BY id',txids)
    else:result.update(tags=[],history=[])
    rawids=list({row['raw_event_id'] for row in result['transactions'] if row['raw_event_id'] is not None})
    result['raw']=limited(c,'SELECT * FROM raw_events WHERE id IN ('+','.join('?' for _ in rawids)+') ORDER BY id',rawids) if rawids else []
    # These references cannot move in this milestone. Bind full rows, not just
    # counts, so changing a value without changing the count invalidates proof.
    result['dependencies']={key:dependency_counts(c,key) for key in ids}
    result['states']=[value for key,value in sorted(state.states(c).items()) if key in ids]
    result['currencies']=a.rows(c,'SELECT * FROM currencies ORDER BY code')
    return result


def stored(c, operation_id):
    found=c.execute('SELECT value FROM meta WHERE key=?',(PREFIX+operation_id,)).fetchone()
    if not found:return None
    try:
        value=json.loads(found[0])
        required={'id','kind','source','target','source_before','source_name','target_name','transaction_ids','created_at','purge_after','restored_at','after_fingerprint'}
        if type(value) is not dict or set(value)!=required or value['id']!=operation_id or value['kind'] not in ('empty','merge'):
            raise ValueError()
        if (not isinstance(value['source'],str) or not isinstance(value['source_before'],dict)
                or value['source_before'].get('account_key')!=value['source']
                or type(value['transaction_ids']) is not list or any(type(v) is not int for v in value['transaction_ids'])
                or not isinstance(value['after_fingerprint'],str) or not re.fullmatch('[0-9a-f]{64}',value['after_fingerprint'])
                or not isinstance(value['source_name'],str) or value['target'] is not None and not isinstance(value['target'],str)
                or value['restored_at'] is not None and not isinstance(value['restored_at'],str)):
            raise ValueError()
        a.instant(value['created_at']);a.instant(value['purge_after'])
        return value
    except (ValueError,TypeError,KeyError):
        raise WriteError('VALIDATION_ERROR','帳戶整理紀錄需要核對，暫不提供不完整復原') from None


def listing(c, *, now=None):
    now=now or datetime.now(TAIPEI)
    result=[]
    for (key,) in c.execute('SELECT key FROM meta WHERE substr(key,1,?)=? ORDER BY key',(len(PREFIX),PREFIX)):
        op=stored(c,key[len(PREFIX):])
        if op['restored_at'] is not None:continue
        active=state.states(c).get(op['source'])
        eligible=bool(active and active['deleted'] and active['operation_id']==op['id'] and now<a.instant(op['purge_after']))
        result.append({key:op[key] for key in ('id','kind','source','target','source_name','target_name','created_at','purge_after')}|
                      {'transactions':len(op['transaction_ids']),'can_preview_restore':eligible})
    result.sort(key=lambda row:(row['created_at'],row['id']),reverse=True)
    if len(result)>100:w._invalid('account','最近整理超過 100 筆，請先由管理者核對；未截斷清單')
    return {'rows':result,'retention_days':RETENTION,'notice':'復原前仍會核對完整關聯；整理後若有後續變更，不能直接回復舊資料。'}


def preview(c, body, *, now=None):
    now=now or datetime.now(TAIPEI)
    if (type(body) is not dict or set(body)!={'kind','id','target','operation_id'}
            or body['kind'] not in ('empty','merge','restore') or not isinstance(body['id'],str)
            or body['target'] is not None and not isinstance(body['target'],str)
            or not isinstance(body['operation_id'],str) or not OP.fullmatch(body['operation_id'])):
        w._invalid('request','帳戶整理預覽格式錯誤')
    kind=body['kind'];source=a.account(c,body['id']);target=a.account(c,body['target']) if body['target'] else None
    blockers=[];tx=[];op=None
    if kind=='restore':
        op=stored(c,body['operation_id'])
        if not op or op['source']!=body['id'] or op['target']!=body['target'] or op['restored_at']:
            w._invalid('operation_id','找不到可復原的帳戶整理紀錄')
        current=state.states(c).get(source['account_key'])
        if not current or not current['deleted'] or current['operation_id']!=op['id']:
            blockers.append('帳戶整理狀態已變更，不能直接復原')
        if now>=a.instant(op['purge_after']):blockers.append('已超過 30 天復原期限；稽核與帳戶識別碼仍保留')
        for txid in op['transaction_ids']:
            row=w._fetch_transaction(c,txid)
            if row is not None:tx.append(row)
    else:
        state.ensure_visible(c,body['id'])
        if stored(c,body['operation_id']) is not None:w._invalid('operation_id','整理識別碼已使用，請重新預覽')
        source_counts=dependency_counts(c,body['id'])
        if any(source_counts[k] for k in DEPENDENCIES):blockers.append('來源有別名、待復原或其他關聯，本批不自動搬移或刪除')
        if source['opening_date'] is not None or source['opening_balance_minor'] is not None:blockers.append('來源已有期初，須另核對期初與歷史遷移方式')
        if kind=='empty':
            if body['target'] is not None:w._invalid('target','空帳戶刪除不可指定合併目標')
            if source_counts['transactions']:blockers.append('帳戶已有交易，不能使用空帳戶刪除')
        else:
            if not target:w._invalid('target','請選擇合併目標')
            state.ensure_visible(c,body['target'])
            if target['account_key']==source['account_key']:blockers.append('來源與目標不能相同')
            if source['account_group']!=target['account_group'] or source['currency']!=target['currency']:blockers.append('來源與目標須為同類型台幣帳戶')
            if not target['is_active']:blockers.append('目標已封存，請先恢復目標帳戶')
            if target['opening_date'] is not None or target['opening_balance_minor'] is not None:blockers.append('目標已有期初，須另核對合併起點，不能直接相加')
            target_counts=dependency_counts(c,body['target'])
            if any(target_counts[k] for k in DEPENDENCIES):blockers.append('目標有別名、待復原或其他關聯，本批不自動遷移')
            if source_counts['transactions']>MAX_MOVE:blockers.append('來源超過 500 筆，本批不截斷或分批搬移')
            elif source_counts['transactions']:
                moved_ids=[r['id'] for r in a.rows(c,'SELECT id FROM transactions WHERE account_key=? ORDER BY id',(body['id'],))]
                marks=','.join('?' for _ in moved_ids)
                for table,column in [('loan_payments','transaction_id'),('reconciliations','adjustment_transaction_id'),('savings_goal_entries','linked_transaction_id'),('recurring_occurrences','transaction_id')]:
                    if c.execute(f'SELECT 1 FROM {table} WHERE {column} IN ({marks}) LIMIT 1',moved_ids).fetchone():
                        blockers.append('來源交易被其他功能連結，本批不搬移此類紀錄')
                        break
                from .lifecycle import subject
                from finova_v1.errors import ApiError
                for row in a.rows(c,'SELECT * FROM transactions WHERE account_key=? ORDER BY id',(body['id'],)):
                    try:
                        subject(c,row['id'])
                        if (row['transaction_type'] not in ('income','expense') or row['transfer_group_id'] is not None
                                or row['fee_of_transaction_id'] is not None or row['project_id'] is not None or row['recurring_rule_id'] is not None):
                            raise ValueError()
                    except (ApiError,ValueError):
                        blockers.append('來源包含轉帳、費用、未確認或其他不支援紀錄；整批不搬移');break
                    tx.append(row)
    ctx=context(c,body['id'],body['target'])
    if kind=='restore' and a.digest(ctx)!=op['after_fingerprint']:
        blockers.append('整理後帳戶、交易或關聯已有後續變更，不能覆寫；請先核對')
    return {'proof':a.digest({'body':body,'context':ctx,'operation':op}), 'kind':kind,
            'id':body['id'],'operation_id':body['operation_id'],'source_name':source['display_name'],
            'target_name':target['display_name'] if target else None,'can_confirm':not blockers,'blockers':blockers,
            'transactions':len(tx),'rows':[{'id':r['id'],'date':r['date'],'type':r['transaction_type'],
                 'merchant':r['merchant'] or '', 'amount':a.text(exact_minor(r['amount_minor'],r['amount'],2))} for r in tx],
            'purge_after':op['purge_after'] if op else None,
            'notice':'空帳戶刪除與合併保留原識別碼及稽核，30 天內可預覽復原。合併只搬移一般收支的帳戶歸屬，原金額、日期與紀錄識別碼保留；不自動計算新期初。'}


def _save(c, key, value, stamp):
    c.execute('INSERT INTO meta(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',
              (key,w._canonical_json(value),stamp))


def mutate(c, body, *, now, origin, check_enabled):
    if (type(body) is not dict or set(body)!={'kind','id','target','operation_id','expected_preview','confirm_name','idempotency_key'}
            or not isinstance(body.get('idempotency_key'),str) or not KEY.fullmatch(body['idempotency_key'])
            or not isinstance(body.get('expected_preview'),str) or not re.fullmatch('[0-9a-f]{64}',body['expected_preview'])
            or not isinstance(body.get('confirm_name'),str)):
        w._invalid('request','請先預覽並輸入來源帳戶名稱後確認')
    request={'action':'account-cleanup','body':body};key='account-cleanup:'+body['idempotency_key']
    stamp=w._stamp_now(now);org=w._origin({'origin':origin});w._begin(c)
    try:
        check_enabled()
        prior=c.execute('SELECT payload_json FROM raw_events WHERE idempotency_key=?',(key,)).fetchall()
        if prior:
            if len(prior)!=1 or json.loads(prior[0][0]).get('request')!=request:raise w._conflict(key)
            check_enabled();c.commit();return {'status':'duplicate','id':body['id']}
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        inputs={key:body[key] for key in ('kind','id','target','operation_id')}
        plan=preview(c,inputs,now=now)
        if plan['proof']!=body['expected_preview']:raise WriteError('VERSION_CONFLICT','預覽後資料已變更，整批未處理，請重新預覽')
        if body['kind']!='restore' and len(listing(c,now=now)['rows'])>=100:w._invalid('account','最近整理已達 100 筆，請先核對及整理既有操作')
        if not plan['can_confirm']:w._invalid('account','；'.join(plan['blockers']))
        if body['confirm_name']!=plan['source_name']:w._invalid('confirm_name','請完整輸入來源帳戶名稱')
        restore=body['kind']=='restore'
        op=stored(c,body['operation_id']) if restore else None
        original=op['source_before'] if restore else a.account(c,body['id'])
        rows=[w._fetch_transaction(c,row['id']) for row in plan['rows']]
        changes=[]
        destination=body['id'] if restore else body['target']
        for row in rows:
            tags=w._fetch_tags(c,row['id'])
            after=dict(row,account_key=destination,version=w._version_of(row)+1,updated_at=stamp)
            changes.append(w._Change(before=row,before_tags=tags,after=after,after_tags=tags))
        if changes:w._apply_changes(c,changes,action='update',origin=org,stamp=stamp)
        c.execute('UPDATE accounts SET is_active=?,updated_at=? WHERE account_key=?',(original['is_active'] if restore else 0,stamp,body['id']))
        _save(c,state.PREFIX+body['id'],{'id':body['id'],'deleted':not restore,'operation_id':body['operation_id'],'updated_at':stamp},stamp)
        if restore:
            op=dict(op,restored_at=stamp)
        else:
            op={'id':body['operation_id'],'kind':body['kind'],'source':body['id'],'target':body['target'],
                'source_before':original,'source_name':plan['source_name'],'target_name':plan['target_name'],
                'transaction_ids':[r['id'] for r in rows],'created_at':stamp,'purge_after':w._stamp_now(now+timedelta(days=RETENTION)),
                'restored_at':None,'after_fingerprint':a.digest(context(c,body['id'],body['target']))}
        _save(c,PREFIX+op['id'],op,stamp)
        w._insert_raw_event(c,key=key,source=org.source,event_type='finance_account',stamp=stamp,
            payload={'request':request,'operation':op,'actor':org.actor,'client':org.client,'request_id':org.request_id})
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        check_enabled();c.commit();return {'status':'restored' if restore else 'updated','id':body['id']}
    except BaseException as exc:
        w._rollback(c);mapped=w._map_failure(exc)
        if mapped is exc:raise
        raise mapped from exc
