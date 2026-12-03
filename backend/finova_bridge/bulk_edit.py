"""Versioned owner-only operations on selected ordinary income and expenses."""
from datetime import timedelta
import json
import re

from finance_core import accounts_write as a, write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import KEY
from finova_v1.store import SAFE_ID_MAX
from ledger_api.money import format_minor

from . import account_delete, account_merge
from .card_book import protect_lifecycle
from .account_cleanup import limited
from .lifecycle import subject
from .web_transaction import choices

LIMIT = 50
FIELDS = {'ids', 'action', 'value'}
FINANCIAL = ('move', 'delete', 'restore')
ACTIONS = ('category', 'add-tag', 'remove-tag', 'project', 'clear-project') + FINANCIAL


def balances(rows,precisions):
    totals={}
    for row in rows:
        currency,kind=row['currency'],row['transaction_type']
        sums=totals.setdefault(currency,{'income':0,'expense':0})
        sums[kind]+=account_merge.amount(row,'amount',precisions[currency])
    return {currency:{kind:format_minor(total,precisions[currency]) for kind,total in sums.items()}
            for currency,sums in totals.items()}


def prepare(c, body, *, now, stamp=None):
    if (type(body) is not dict or set(body) != FIELDS or body['action'] not in ACTIONS
            or not isinstance(body['value'], str)
            or bool(body['value']) != (body['action'] not in ('delete', 'restore', 'clear-project'))
            or type(body['ids']) is not list or not 1 <= len(body['ids']) <= LIMIT
            or any(type(tx_id) is not int or not 1 <= tx_id <= SAFE_ID_MAX for tx_id in body['ids'])
            or len(set(body['ids'])) != len(body['ids'])):
        w._invalid('request', '請選擇 1 至 50 筆不同的紀錄，以及一項批次操作')
    action, key = body['action'], body['value']
    financial = action in FINANCIAL
    active_accounts, available_categories = choices(c,foreign=True)
    precisions=dict(c.execute('SELECT code,minor_exponent FROM currencies')) if financial else {}
    if action == 'category':
        if key not in available_categories:
            w._invalid('category', '請選擇目前開放的分類')
        item = a.rows(c, 'SELECT * FROM categories WHERE category_key=?', (key,))[0]
    elif action in ('add-tag', 'remove-tag'):
        matches = a.rows(c, 'SELECT * FROM tags WHERE tag_id=?', (key,))
        if not matches:
            w._invalid('tag', '找不到這個標籤')
        item = matches[0]
    elif action == 'move':
        if key not in active_accounts:
            w._invalid('account', '請選擇可記帳的同幣別目標帳戶')
        item = a.rows(c,'SELECT * FROM accounts WHERE account_key=?',(key,))[0]
    elif action == 'project':
        matches=a.rows(c,'SELECT * FROM projects WHERE project_id=?',(key,))
        if not matches:w._invalid('project','找不到目標專案')
        item=matches[0]
    else:
        item = {}
    planned, evidence, changes, records, trash = [], [], [], [], []
    for tx_id in body['ids']:
        row = subject(c, tx_id, trash=action == 'restore', now=now)
        if row['transaction_type'] not in ('income', 'expense') or row['fee_of_transaction_id'] is not None:
            w._invalid('id', '批次整理只支援已確認的一般收支，轉帳、卡費與手續費請整組處理')
        patch={'category_key':key} if action=='category' else {'project_id':key or None} if action in ('project','clear-project') else {}
        protect_lifecycle(c,row,'delete' if action=='delete' else 'update',patch)
        tags = w._fetch_tags(c, tx_id)
        if financial:
            if row['account_key'] not in active_accounts:
                w._invalid('account', '有紀錄的原帳戶已封存或無法使用，請先核對帳戶')
            if row['currency'] not in precisions:
                w._invalid('currency','所選紀錄的幣別無法核對')
            account_merge.eligible(row,precisions[row['currency']])
            records.append(row)
        if action == 'restore':
            trash.append(w._fetch_trash_row(c, tx_id))
        after, after_tags = dict(row), tags
        if action == 'category':
            if row['transaction_type'] != item['kind']:
                w._invalid('category', '選取的每筆收支都須符合新分類類型')
            after['category_key'] = key
        elif action == 'add-tag' and key not in tags:
            after_tags = (*tags, key)
            if len(after_tags) > w.TAG_LIMIT:
                w._invalid('tag', '有紀錄加入後會超過標籤上限，整批未更新')
        elif action == 'remove-tag':
            after_tags = tuple(tag for tag in tags if tag != key)
        elif action == 'move':
            if row['currency']!=item['currency']:
                w._invalid('account','所選紀錄須與目標帳戶同幣別')
            after['account_key'] = key
        elif action in ('project','clear-project'):
            if row['transaction_type']!='expense' or row['recurring_rule_id'] is not None:
                w._invalid('project','只有不帶週期關聯的支出可批次調整專案')
            from .planning import membership
            membership(c,key or None,row['timestamp'])
            after['project_id']=key or None
        category = c.execute('SELECT display_name FROM categories WHERE category_key=?', (row['category_key'],)).fetchone()
        effective = action in ('delete', 'restore') or row != after or tags != after_tags
        if effective and action not in ('delete', 'restore'):
            after.update(version=w._version_of(row)+1, updated_at=stamp)
            changes.append(w._Change(before=row,before_tags=tags,after=after,after_tags=after_tags))
        planned.append({'id': tx_id, 'date': row['date'], 'name': row['merchant'] or '',
                        'category': category[0] if category else '', 'changes': effective,
                        **({'account':active_accounts[row['account_key']], 'currency':row['currency'],
                            'amount':format_minor(account_merge.amount(row,'amount',precisions[row['currency']]),precisions[row['currency']])}
                           if financial else {})})
        evidence.append({'row': row, 'tags': tags, 'category': category[0] if category else ''})
    linked = {}
    if financial:
        linked = account_delete.evidence(c, records, limited=limited)
        if action == 'restore':
            w._check_restore_conflicts(c, trash)
            if linked.get('rows') or any(linked.get('links', {}).values()) or len(linked.get('trash', [])) != len(trash):
                w._invalid('id', '紀錄或關聯已變更，無法整批復原')
            available_tags = {row['tag_id'] for row in linked.get('tags', [])}
            if any(set(row.get('tag_ids') or ()) - available_tags for row in records):
                w._invalid('tag', '有紀錄的原標籤已移除，無法整批復原')
        else:
            account_merge.validate_references(records, linked)
        if any(linked.get('balance_evidence', {}).values()):
            w._invalid('account', '涉及餘額快照或對帳的帳戶須個別核對')
        if action == 'move':
            for table in ('balance_snapshots','reconciliations'):
                if c.execute(f'SELECT 1 FROM {table} WHERE account_key=? LIMIT 1',(key,)).fetchone():
                    w._invalid('account', '目標帳戶有餘額快照或對帳，須個別核對')
    affected = len(records) if action in ('delete','restore') else len(changes)
    name = item.get('display_name',item.get('name',''))
    proof = {'inputs': body, 'item': item, 'records': evidence}
    if financial:
        proof['linked'] = linked
        proof['precisions'] = {row['currency']:precisions[row['currency']] for row in records}
    totals=balances(records if action != 'move' else [change.before for change in changes],precisions) if financial else {}
    return {
        'proof': a.digest(proof),
        'name': name,
        'affected': affected,
        'rows': planned,
        **({'totals_by_currency':totals} if financial else {}),
        **({'totals':totals.get('TWD',{'income':'0','expense':'0'})} if financial and set(totals)<={'TWD'} else {}),
    }, changes, records, trash


def mutate(c, body, *, now, origin, check_enabled):
    if (type(body) is not dict or set(body) != FIELDS | {'expected_preview', 'idempotency_key'}
            or not isinstance(body['idempotency_key'],str) or not KEY.fullmatch(body['idempotency_key'])
            or not isinstance(body['expected_preview'],str) or not re.fullmatch('[a-f0-9]{64}',body['expected_preview'])):
        w._invalid('request','請先預覽後再確認批次整理')
    key = 'bulk-edit:' + body['idempotency_key']
    stamp = w._stamp_now(now)
    org = w._origin({'origin':origin})
    w._begin(c)
    try:
        check_enabled()
        prior = c.execute('SELECT payload_json FROM raw_events WHERE idempotency_key=?',(key,)).fetchall()
        if prior:
            saved = json.loads(prior[0][0])
            if len(prior)!=1 or saved.get('request') != body:
                raise w._conflict(key)
            check_enabled()
            c.commit()
            return {'status':'duplicate', 'ids':saved['ids']}
        meta = w._metadata(c)
        w._refuse_if_unsupported(c,meta,request_id=org.request_id)
        plan, changes, records, trash = prepare(c,{field:body[field] for field in FIELDS},now=now,stamp=stamp)
        if plan['proof'] != body['expected_preview']:
            raise WriteError('VERSION_CONFLICT','預覽的紀錄或關聯已有變更，整批未更新')
        if not plan['affected']:
            w._invalid('request','所選紀錄已符合設定，沒有變更')
        action = body['action']
        if action == 'delete':
            ids, _ = w._trash_rows(c,records,origin=org,reason=None,stamp=stamp,
                                   purge_after=w._stamp_now(now+timedelta(days=30)))
            event_type = w.EVENT_TYPE_DELETE
        elif action == 'restore':
            account_delete.restore(c,trash,origin=org,stamp=stamp)
            ids = [row['id'] for row in records]
            event_type = w.EVENT_TYPE_RESTORE
        else:
            ids = [row_id for row_id,_ in w._apply_changes(c,changes,action=w.ACTION_UPDATE,origin=org,stamp=stamp)]
            event_type = w.EVENT_TYPE_UPDATE
        ids = list(ids)
        w._insert_raw_event(c,key=key,source=org.source,event_type=event_type,stamp=stamp,
                            payload={'operation':'bulk_financial' if action in FINANCIAL else 'bulk_metadata','request':body,'ids':ids,
                                     'actor':org.actor,'client':org.client,'request_id':org.request_id})
        w._refuse_if_unsupported(c,meta,ids=ids,request_id=org.request_id)
        check_enabled()
        c.commit()
        return {'status':'updated','ids':ids}
    except BaseException as error:
        w._rollback(c)
        mapped = w._map_failure(error)
        if mapped is error:
            raise
        raise mapped from error
