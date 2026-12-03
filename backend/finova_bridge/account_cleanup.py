"""Explicit, reversible account cleanup using the shared core's row lifecycle."""
from datetime import datetime, timedelta
import json
import re

from finance_core import accounts_write as a, write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import KEY
from ledger_api.timeutil import TAIPEI
from ledger_api.money import exact_minor,format_minor
from . import account_delete, account_merge, account_state as state, organization_refs
from finova_v1.errors import ApiError
from .account_tools import dependency_counts

PREFIX = 'finova.account-operation.v1:'
OP = re.compile(r'webop:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')
MAX_MOVE = 500
MAX_CONTEXT = 20000
RETENTION = 30
LINKED_MERGES = ('merge-linked','merge-aligned','merge-single','merge-references','merge-complex')
REFERENCE_MERGES=('merge-references','merge-complex')
INPUT_FIELDS = {'kind','id','target','operation_id'}
CONFIRM_FIELDS = {'expected_preview','confirm_name','idempotency_key'}


def input_fields(kind):
    return INPUT_FIELDS | {'missing_amount'} if kind in ('merge-single','merge-complex') else INPUT_FIELDS
MAX_PENDING = 100
MAX_EXPIRED_SHOWN = 20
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
        if type(value) is not dict or value.get('kind') not in ('empty','merge','delete-linked') + LINKED_MERGES:
            raise ValueError()
        linked = value['kind'] in LINKED_MERGES
        aligned = value['kind']=='merge-aligned'
        single = value['kind']=='merge-single'
        complex_links=value['kind']=='merge-complex'
        if linked:required |= {'moved_ids','target_opening_before'}
        if aligned:required.add('aligned_opening')
        if single:required.add('supplied_opening')
        if value['kind'] in REFERENCE_MERGES:required.add('reference_changes')
        if complex_links:required.add('complex_opening')
        if set(value)!=required or value['id']!=operation_id:
            raise ValueError()
        if (not isinstance(value['source'],str) or not isinstance(value['source_before'],dict)
                or value['source_before'].get('account_key')!=value['source']
                or type(value['transaction_ids']) is not list or any(type(v) is not int for v in value['transaction_ids'])
                or not isinstance(value['after_fingerprint'],str) or not re.fullmatch('[0-9a-f]{64}',value['after_fingerprint'])
                or not isinstance(value['source_name'],str) or value['target'] is not None and not isinstance(value['target'],str)
                or value['restored_at'] is not None and not isinstance(value['restored_at'],str)):
            raise ValueError()
        a.instant(value['created_at']);a.instant(value['purge_after'])
        if linked:
            moved, opening = value['moved_ids'], value['target_opening_before']
            if (not isinstance(value['target'],str) or not isinstance(moved,list)
                    or any(type(txid) is not int for txid in moved)
                    or not set(moved) <= set(value['transaction_ids'])
                    or type(opening) is not list or len(opening)!=2):
                raise ValueError()
            day, target_amount = opening
            source_amount = value['source_before']['opening_balance_minor']
            source_day = value['source_before']['opening_date']
            if not (aligned or single or complex_links) and day != source_day:
                raise ValueError()
            if single:
                plan = value['supplied_opening']
                missing = 'source' if source_day is None else 'target'
                missing_date, missing_value = (source_day,source_amount) if missing=='source' else (day,target_amount)
                known_date, known_value = (day,target_amount) if missing=='source' else (source_day,source_amount)
                known_side = 'target' if missing=='source' else 'source'
                if (missing_date is not None or missing_value is not None or not isinstance(known_date,str)
                        or type(known_value) is not int or type(plan) is not dict
                        or set(plan)!={'date','source','target','combined','provided_for'}
                        or any(not isinstance(v,str) for v in plan.values())
                        or plan['date']!=known_date or plan['provided_for']!=missing or plan[known_side]!=a.text(known_value)):
                    raise ValueError()
            elif not complex_links and day is None and (source_amount is not None or target_amount is not None):
                raise ValueError()
            elif not complex_links and day is not None and (not isinstance(day,str) or type(source_amount) is not int or type(target_amount) is not int):
                raise ValueError()
            if complex_links and value['complex_opening'] is not None and (
                    type(value['complex_opening']) is not dict or any(not isinstance(item,str) for item in value['complex_opening'].values())
                    or not {'date','source','target','combined'}<=value['complex_opening'].keys()):
                raise ValueError()
            if aligned:
                plan = value['aligned_opening']
                keys = {'date','source','target','source_date','target_date','source_movement','target_movement','combined'}
                if (type(plan) is not dict or set(plan)!=keys
                        or any(not isinstance(v,str) for v in plan.values())
                        or not isinstance(source_day,str) or not isinstance(day,str) or source_day==day
                        or plan['source_date']!=source_day or plan['target_date']!=day
                        or plan['date']!=max(source_day,day)
                        or plan['source']!=a.text(source_amount) or plan['target']!=a.text(target_amount)):
                    raise ValueError()
        if value['kind'] in REFERENCE_MERGES and not organization_refs.valid_changes(value['reference_changes']):
            raise ValueError()
        return value
    except (ValueError,TypeError,KeyError):
        raise WriteError('VALIDATION_ERROR','帳戶整理紀錄需要核對，暫不提供不完整復原') from None


def listing(c, *, now=None):
    now=now or datetime.now(TAIPEI)
    pending=[];history=[]
    states=state.states(c)
    for (key,) in c.execute('SELECT key FROM meta WHERE substr(key,1,?)=? ORDER BY key',(len(PREFIX),PREFIX)):
        op=stored(c,key[len(PREFIX):])
        if op['restored_at'] is not None:continue
        active=states.get(op['source'])
        expired=now>=a.instant(op['purge_after'])
        eligible=bool(active and active['deleted'] and active['operation_id']==op['id'] and not expired)
        row={key:op[key] for key in ('id','kind','source','target','source_name','target_name','created_at','purge_after')} | {
            'transactions':len(op['transaction_ids']),'can_preview_restore':eligible,'expired':expired}
        (history if expired else pending).append(row)
    if len(pending)>MAX_PENDING:w._invalid('account','復原期限內的帳戶整理超過 100 筆，請先核對')
    def sorted_recent(rows):
        return sorted(rows,key=lambda row:(row['created_at'],row['id']),reverse=True)
    return {'rows':sorted_recent(pending)+sorted_recent(history)[:MAX_EXPIRED_SHOWN],
            'pending_count':len(pending),'expired_count':len(history),'retention_days':RETENTION,
            'notice':'逾期自動移至到期紀錄，不占待復原名額。復原會再次核對帳戶、交易及關聯。'}


def preview(c, body, *, now=None):
    now=now or datetime.now(TAIPEI)
    if (type(body) is not dict or set(body)!=input_fields(body.get('kind'))
            or body.get('kind') in ('merge-single','merge-complex') and not isinstance(body['missing_amount'],str)
            or body['kind'] not in ('empty','merge','delete-linked','restore') + LINKED_MERGES or not isinstance(body['id'],str)
            or body['target'] is not None and not isinstance(body['target'],str)
            or not isinstance(body['operation_id'],str) or not OP.fullmatch(body['operation_id'])):
        w._invalid('request','帳戶整理預覽格式錯誤')
    kind=body['kind'];source=a.account(c,body['id']);target=a.account(c,body['target']) if body['target'] else None
    blockers=[];tx=[];op=None
    linked = kind in LINKED_MERGES
    deleting = kind=='delete-linked'
    if kind=='restore':
        op=stored(c,body['operation_id'])
        if not op or op['source']!=body['id'] or op['target']!=body['target'] or op['restored_at']:
            w._invalid('operation_id','找不到可復原的帳戶整理紀錄')
        current=state.states(c).get(source['account_key'])
        if not current or not current['deleted'] or current['operation_id']!=op['id']:
            blockers.append('帳戶整理狀態已變更，不能直接復原')
        if now>=a.instant(op['purge_after']):blockers.append('已超過 30 天復原期限；稽核與帳戶識別碼仍保留')
        linked = op['kind'] in LINKED_MERGES
        deleting = op['kind']=='delete-linked'
        if deleting:
            trash=account_delete.trashed(c,op)
            tx=[w._decode_trash(row) for row in trash]
            if len(tx)!=len(op['transaction_ids']):
                blockers.append('待復原交易已變更，不能只復原其中一部分')
            try:
                w._check_restore_conflicts(c,trash)
            except WriteError as error:
                blockers.append(error.message)
        else:
            tx=[row for txid in op['transaction_ids'] if (row:=w._fetch_transaction(c,txid)) is not None]
    else:
        state.ensure_visible(c,body['id'])
        if stored(c,body['operation_id']) is not None:w._invalid('operation_id','整理識別碼已使用，請重新預覽')
        source_counts=dependency_counts(c,body['id'])
        dependencies = [key for key in DEPENDENCIES if not (linked or deleting) or key!='account_aliases']
        if kind in REFERENCE_MERGES:
            dependencies = [key for key in dependencies if key not in ('templates','recurring_rules')]
        if kind=='merge-complex':
            dependencies.remove('savings_goals')
        if any(source_counts[k] for k in dependencies):blockers.append('來源有待復原或其他不能處理的關聯' if linked or deleting else '來源有別名、待復原或其他關聯，本批不自動搬移或刪除')
        if not (linked or deleting) and (source['opening_date'] is not None or source['opening_balance_minor'] is not None):blockers.append('來源已有期初，須另核對期初與歷史遷移方式')
        if kind=='empty' or deleting:
            if body['target'] is not None:w._invalid('target','刪除帳戶不可指定合併目標')
            if kind=='empty' and source_counts['transactions']:blockers.append('帳戶已有交易，不能使用空帳戶刪除')
            if deleting and not source_counts['transactions']:blockers.append('此帳戶沒有交易，請使用刪除空帳戶')
        else:
            if not target:w._invalid('target','請選擇合併目標')
            state.ensure_visible(c,body['target'])
            if target['account_key']==source['account_key']:blockers.append('來源與目標不能相同')
            if source['account_group']!=target['account_group'] or source['currency']!=target['currency']:blockers.append('來源與目標須為同類型台幣帳戶')
            if not target['is_active']:blockers.append('目標已封存，請先恢復目標帳戶')
            if not linked and (target['opening_date'] is not None or target['opening_balance_minor'] is not None):blockers.append('目標已有期初，須另核對合併起點，不能直接相加')
            target_counts=dependency_counts(c,body['target'])
            if any(target_counts[k] for k in dependencies):blockers.append('目標有待復原或其他不能搬移的關聯' if linked else '目標有別名、待復原或其他關聯，本批不自動遷移')
            if source_counts['transactions']>MAX_MOVE:blockers.append('來源超過 500 筆，本批不截斷或分批搬移')
            elif not linked and source_counts['transactions']:
                moved_ids=[r['id'] for r in a.rows(c,'SELECT id FROM transactions WHERE account_key=? ORDER BY id',(body['id'],))]
                marks=','.join('?' for _ in moved_ids)
                for table,column in [('loan_payments','transaction_id'),('reconciliations','adjustment_transaction_id'),('savings_goal_entries','linked_transaction_id'),('recurring_occurrences','transaction_id')]:
                    if c.execute(f'SELECT 1 FROM {table} WHERE {column} IN ({marks}) LIMIT 1',moved_ids).fetchone():
                        blockers.append('來源交易被其他功能連結，本批不搬移此類紀錄')
                        break
                from .lifecycle import subject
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
    from .card_book import matched,refund_of,has_refund_history
    from .card_statements import PREFIX as STATEMENT_PREFIX
    for account in (body['id'],body['target']):
        if account is None:continue
        prefix=STATEMENT_PREFIX+account+':'
        if c.execute('SELECT 1 FROM meta WHERE substr(key,1,?)=? LIMIT 1',(len(prefix),prefix)).fetchone():
            blockers.append('帳戶已有電子帳單，請先核對帳單關聯')
            break
    if any(matched(c,row['id']) or refund_of(c,row) is not None or has_refund_history(c,row['id']) for row in ctx['transactions']):
        blockers.append('帳戶已有帳單配對或退款關聯，無法整組整理')
    reference_changes=[]
    complex_links=kind=='merge-complex' or kind=='restore' and op['kind']=='merge-complex'
    with_references=kind in REFERENCE_MERGES or kind=='restore' and op['kind'] in REFERENCE_MERGES
    if with_references:
        ctx['references']=organization_refs.snapshot(c,'account_key',body['id'],body['target'],goals=complex_links)
        if kind=='restore':
            reference_changes=op['reference_changes']
        else:
            reference_changes,reference_blockers=organization_refs.plan(c,ctx['references'],'account_key',body['id'],body['target'])
            blockers.extend(reference_blockers)
    opening = None
    aliases = []
    moved = {row['id'] for row in tx}
    if deleting:
        if kind=='restore':
            ctx['deleted_transactions']=account_delete.evidence(c,tx,limited=limited)
        elif not blockers:
            try:
                tx=account_merge.plan_rows(c,ctx['transactions'],body['id'],None)
                evidence=account_delete.evidence(c,tx,limited=limited)
                ctx['deleted_transactions']=evidence
                account_merge.validate_references(tx,evidence)
                if any(evidence.get('balance_evidence',{}).values()):
                    blockers.append('交易涉及已有餘額快照或對帳的帳戶，須先核對相關紀錄')
            except (WriteError,ApiError) as error:
                tx=[]
                blockers.append(error.message)
    if linked:
        source_rows = [row for row in ctx['transactions'] if row['account_key']==body['id']]
        target_rows = [row for row in ctx['transactions'] if row['account_key']==body['target']]
        aliases = [row['alias'] for row in ctx['account_aliases'] if row['account_key']==body['id']]
        if kind=='restore':
            ctx['linked'] = account_merge.related(c,tx,limited=limited)
            moved = set(op['moved_ids'])
            before_date, before_amount = op['target_opening_before']
            if complex_links:
                opening=op['complex_opening']
            elif op['kind']=='merge-single':
                opening = op['supplied_opening']
            elif op['kind']=='merge-aligned':
                opening = op['aligned_opening']
            elif before_date is not None:
                source_amount = op['source_before']['opening_balance_minor']
                opening = {'date':before_date,'source':a.text(source_amount),
                           'target':a.text(before_amount),'combined':a.text(source_amount+before_amount)}
        elif not blockers:
            align=kind=='merge-aligned' or complex_links and bool(source['opening_date'] and target['opening_date'] and source['opening_date']!=target['opening_date'])
            needs_opening=complex_links and bool(source['opening_date'])!=bool(target['opening_date'])
            missing=body.get('missing_amount') if kind=='merge-single' or needs_opening else None
            tx,ctx['linked'],opening,extra = account_merge.preview(
                c,source,target,source_rows,target_rows,now,limited=limited,align=align,
                missing_amount=missing,complex_links=complex_links)
            blockers.extend(extra)
            moved = {row['id'] for row in tx if row['account_key']==body['id']}
    if not complex_links and any(row['currency']!='TWD' for row in tx):
        blockers.append('涉及跨幣別轉帳，請從交易明細整組處理')
        tx=[]
    if kind=='restore' and a.digest(ctx)!=op['after_fingerprint']:
        blockers.append('整理後帳戶、交易或關聯已有後續變更，不能覆寫；請先核對')
    account_names = {r['account_key']:r['display_name'] for r in ctx.get('deleted_transactions',{}).get('affected_accounts',[])}
    precisions={row['code']:row['minor_exponent'] for row in ctx['currencies']}
    def display_amount(row):
        exp=precisions.get(row['currency'],2)
        minor=exact_minor(row['amount_minor'],row['amount'],exp)
        return None if minor is None else format_minor(minor,exp)
    return {'proof':a.digest({'body':body,'context':ctx,'operation':op}), 'kind':kind,
            'id':body['id'],'operation_id':body['operation_id'],'source_name':source['display_name'],
            'target_name':target['display_name'] if target else None,'can_confirm':not blockers,'blockers':blockers,
            'transactions':len(tx),'rows':[{'id':r['id'],'date':r['date'],'type':r['transaction_type'],
                 'merchant':r['merchant'] or '', 'amount':display_amount(r)} |
                 ({'currency':r['currency']} if complex_links else {}) |
                 ({'leg':r['transfer_leg'],'fee':r['fee_of_transaction_id'] is not None} if linked or deleting else {}) |
                 ({'moves':r['id'] in moved} if linked else {}) |
                 ({'account_name':account_names.get(r['account_key'],r['account_key'])} if deleting else {}) for r in tx],
            'purge_after':op['purge_after'] if op else None,
            'notice':('刪除會同時移除對手帳戶的轉帳腿及相關手續費。請核對所有受影響的帳戶；30 天內可整批復原。' if deleting else
                      '保留原紀錄識別碼、金額與日期。兩腿及手續費一起更新版本，30 天內可預覽復原。'
                      if linked else '空帳戶刪除與合併保留原識別碼及稽核，30 天內可預覽復原。合併只搬移一般收支的帳戶歸屬，原金額、日期與紀錄識別碼保留；不自動計算新期初。'),
            **({'opening':opening,'aliases':aliases,'moved_transactions':len(moved)} if linked else {}),
            **({'references':[{k:row[k] for k in ('type','name')} for row in reference_changes]} if with_references else {}),
            **({'deleted_totals':account_delete.balances(tx)} if deleting else {})}


def _save(c, key, value, stamp):
    c.execute('INSERT INTO meta(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at',
              (key,w._canonical_json(value),stamp))


def mutate(c, body, *, now, origin, check_enabled):
    if (type(body) is not dict or set(body)!=input_fields(body.get('kind')) | CONFIRM_FIELDS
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
        inputs={key:body[key] for key in input_fields(body['kind'])}
        plan=preview(c,inputs,now=now)
        if plan['proof']!=body['expected_preview']:raise WriteError('VERSION_CONFLICT','預覽後資料已變更，整批未處理，請重新預覽')
        if body['kind']!='restore' and listing(c,now=now)['pending_count']>=MAX_PENDING:w._invalid('account','復原期限內的整理已達 100 筆，請先核對既有操作')
        if not plan['can_confirm']:w._invalid('account','；'.join(plan['blockers']))
        if body['confirm_name']!=plan['source_name']:w._invalid('confirm_name','請完整輸入來源帳戶名稱')
        restore=body['kind']=='restore'
        op=stored(c,body['operation_id']) if restore else None
        linked=body['kind'] in LINKED_MERGES or restore and op['kind'] in LINKED_MERGES
        deleting=body['kind']=='delete-linked' or restore and op['kind']=='delete-linked'
        original=op['source_before'] if restore else a.account(c,body['id'])
        deadline=w._stamp_now(now+timedelta(days=RETENTION))
        rows=[];changes=[]
        if deleting and restore:
            account_delete.restore(c,account_delete.trashed(c,op),origin=org,stamp=stamp)
        else:
            rows=[w._fetch_transaction(c,row['id']) for row in plan['rows']]
            if deleting:
                w._trash_rows(c,rows,origin=org,reason=account_delete.REASON_PREFIX+body['operation_id'],
                              stamp=stamp,purge_after=deadline)
            else:
                destination=body['id'] if restore else body['target']
                for item,row in zip(plan['rows'],rows):
                    tags=w._fetch_tags(c,row['id'])
                    after=dict(row,account_key=destination if item.get('moves',True) else row['account_key'],
                               version=w._version_of(row)+1,updated_at=stamp)
                    changes.append(w._Change(before=row,before_tags=tags,after=after,after_tags=tags))
                if changes:w._apply_changes(c,changes,action='update',origin=org,stamp=stamp)
        if linked:
            target_before=a.account(c,body['target'])
            if plan['opening'] is not None:
                day, amount = (op['target_opening_before'] if restore else
                               (plan['opening']['date'],a.money(plan['opening']['combined'])))
                c.execute('UPDATE accounts SET opening_date=?,opening_balance_minor=?,updated_at=? WHERE account_key=?',
                          (day,amount,stamp,body['target']))
        c.execute('UPDATE accounts SET is_active=?,updated_at=? WHERE account_key=?',(original['is_active'] if restore else 0,stamp,body['id']))
        _save(c,state.PREFIX+body['id'],{'id':body['id'],'deleted':not restore,'operation_id':body['operation_id'],'updated_at':stamp},stamp)
        if restore:
            if op['kind'] in REFERENCE_MERGES:
                organization_refs.apply(c,op['reference_changes'],stamp,restore=True)
            op=dict(op,restored_at=stamp)
        else:
            op={'id':body['operation_id'],'kind':body['kind'],'source':body['id'],'target':body['target'],
                'source_before':original,'source_name':plan['source_name'],'target_name':plan['target_name'],
                'transaction_ids':[r['id'] for r in rows],'created_at':stamp,'purge_after':deadline,
                'restored_at':None}
            if body['kind'] in REFERENCE_MERGES:
                refs=organization_refs.snapshot(c,'account_key',body['id'],body['target'],goals=body['kind']=='merge-complex')
                op['reference_changes'],errors=organization_refs.plan(c,refs,'account_key',body['id'],body['target'])
                if errors:w._invalid('references','；'.join(errors))
                organization_refs.apply(c,op['reference_changes'],stamp)
            after=context(c,body['id'],body['target'])
            if linked:
                op['moved_ids']=[row['id'] for row in plan['rows'] if row['moves']]
                op['target_opening_before']=[target_before['opening_date'],target_before['opening_balance_minor']]
                if body['kind']=='merge-aligned':
                    op['aligned_opening']=plan['opening']
                if body['kind']=='merge-single':
                    op['supplied_opening']=plan['opening']
                if body['kind']=='merge-complex':
                    op['complex_opening']=plan['opening']
                after['linked']=account_merge.related(c,[change.after for change in changes],limited=limited)
                if body['kind'] in REFERENCE_MERGES:
                    after['references']=organization_refs.snapshot(c,'account_key',body['id'],body['target'],goals=body['kind']=='merge-complex')
            if deleting:
                after['deleted_transactions']=account_delete.evidence(c,rows,limited=limited)
            op['after_fingerprint']=a.digest(after)
        _save(c,PREFIX+op['id'],op,stamp)
        w._insert_raw_event(c,key=key,source=org.source,event_type='finance_account',stamp=stamp,
            payload={'request':request,'operation':op,'actor':org.actor,'client':org.client,'request_id':org.request_id})
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        check_enabled();c.commit();return {'status':'restored' if restore else 'updated','id':body['id']}
    except BaseException as exc:
        w._rollback(c);mapped=w._map_failure(exc)
        if mapped is exc:raise
        raise mapped from exc
