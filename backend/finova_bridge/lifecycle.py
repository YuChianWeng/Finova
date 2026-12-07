"""Owner-scoped lifecycle adapter. The shared core owns mutations and audit."""
from datetime import datetime
import json

from finance_core import write
from finova_v1.errors import ApiError,router_not_found
from finova_v1.store import SAFE_ID_MAX,TAIPEI
from .web_transaction import choices,parse,resolve_expense,account_currency
from . import card_book


def subject(c,tx_id,*,trash=False,now=None,allow_fee=False):
    if type(tx_id) is not int or not 1<=tx_id<=SAFE_ID_MAX: raise router_not_found()
    if trash:
        found=c.execute('SELECT row_json,purge_after,delete_reason FROM transactions_trash WHERE id=?',(tx_id,)).fetchone()
        if found is None: raise ApiError('NOT_FOUND','找不到這筆已刪除紀錄')
        from .account_delete import REASON_PREFIX
        if (found['delete_reason'] or '').startswith(REASON_PREFIX):
            raise ApiError('VALIDATION_ERROR','這筆紀錄須從最近帳戶整理整組復原')
        row=json.loads(found['row_json'])
        if datetime.fromisoformat(found['purge_after']) <= (now or datetime.now(TAIPEI)):
            raise ApiError('NOT_FOUND','這筆紀錄已超過可復原期限')
    else:
        found=c.execute('SELECT * FROM transactions WHERE id=?',(tx_id,)).fetchone()
        if found is None: raise ApiError('NOT_FOUND','找不到這筆紀錄')
        row=dict(found)
    accounts,categories=choices(c,readable=True,cards=True,foreign=True)
    if row['account_key'] not in accounts or row['status']!='confirmed':
        raise ApiError('VALIDATION_ERROR','只可修正已開放帳戶的已確認紀錄')
    if row['fee_of_transaction_id'] is not None and not allow_fee:
        raise ApiError('VALIDATION_ERROR','手續費請從原轉帳整組修改、刪除或復原')
    if row['transaction_type'] in ('transfer','credit_card_payment'):
        from .obligations import posting
        obligation=posting(c,row)
        if not row['transfer_group_id']:raise ApiError('VALIDATION_ERROR','舊轉帳未有完整配對，請先核對')
        if trash:
            legs=[json.loads(r[0]) for r in c.execute('SELECT row_json FROM transactions_trash WHERE transfer_group_id=?',(row['transfer_group_id'],))]
        else:legs=[dict(r) for r in c.execute('SELECT * FROM transactions WHERE transfer_group_id=?',(row['transfer_group_id'],))]
        if len(legs)!=2 or {r['transfer_leg'] for r in legs}!={'out','in'} or any(
                (r['account_key'] not in accounts and not (obligation and r['account_key']=='webdue:'+obligation))
                or r['status']!='confirmed' or r['transaction_type']!=row['transaction_type'] for r in legs):
            raise ApiError('VALIDATION_ERROR','轉帳配對不完整或包含未開放帳戶')
        if trash:
            out=next(r for r in legs if r['transfer_leg']=='out')
            targets=c.execute("SELECT purge_after FROM transactions_trash WHERE transfer_group_id=? OR json_extract(row_json,'$.fee_of_transaction_id')=?",(row['transfer_group_id'],out['id']))
            if any(datetime.fromisoformat(r[0]) <= (now or datetime.now(TAIPEI)) for r in targets):
                raise ApiError('NOT_FOUND','這組紀錄已超過可復原期限')
    elif card_book.refund_of(c,row) is not None:
        card_book.card_account(c,row['account_key'],archived=True)
    elif (row['transaction_type'] not in ('income','expense') or row['category_key'] not in categories or row['transfer_group_id'] is not None
          or row['account_key'] not in choices(c,readable=True,cards=row['transaction_type']=='expense',foreign=True)[0]
          or account_currency(c,row['account_key'])!=row['currency']):
        raise ApiError('VALIDATION_ERROR','只可修正已開放帳戶的收支或完整轉帳')
    return row


def mutate(c,action,tx_id,payload,*,now,check_enabled,authorized,request_id,origin=None):
    if type(payload) is not dict: raise ApiError('VALIDATION_ERROR','請求格式錯誤')
    allowed={'update':{'expected_version','patch'},'delete':{'expected_version'},'restore':set()}
    if action not in allowed or set(payload)!=allowed[action]:
        raise ApiError('VALIDATION_ERROR','請求欄位錯誤')
    if action!='restore' and (type(payload['expected_version']) is not int or payload['expected_version']<1):
        raise ApiError('VALIDATION_ERROR','缺少有效紀錄版本，請重新開啟明細')
    if action=='update':
        patch=payload['patch']
        if (type(patch) is not dict or not patch or
                set(patch)-{'amount','occurred_at','account_key','category_key','merchant','note','tag_ids','project_id','amount_out','amount_in','from_account_key','to_account_key','fee_amount','fee_category_key'}):
            raise ApiError('VALIDATION_ERROR','只能修改金額、日期、帳戶、分類、名稱及備註')
    def guard(conn):
        check_enabled()
        row=subject(conn,tx_id,trash=action=='restore',now=now)
        from .obligations import posting
        if posting(conn,row):
            raise ApiError('VALIDATION_ERROR','請從應收應付頁核對或沖回款項')
        card_book.protect_lifecycle(conn,row,action,payload.get('patch',{}))
        if action=='update' and row['transaction_type'] not in ('transfer','credit_card_payment'):
            # Apply the original field validation to the resulting full body;
            # the core independently validates the patch and category kind.
            data={'idempotency_key':'web:00000000-0000-4000-8000-000000000000',
                  'type':row['transaction_type'],'currency':row['currency'],'amount':str(row['amount']),
                  'occurred_at':row['timestamp'],'account_key':row['account_key'],
                  'category_key':row['category_key'],'merchant':row['merchant'],'note':row['note'],'project_id':row['project_id'] if row['transaction_type']=='expense' else None}
            data.update(payload['patch'])
            if row['currency']!='TWD' and 'amount' not in payload['patch']:
                from ledger_api.money import exact_minor,format_minor
                from .planning import exponent
                precision=exponent(conn,row['currency'])
                minor=exact_minor(row['amount_minor'],row['amount'],precision)
                if minor is None:
                    raise ApiError('VALIDATION_ERROR','原紀錄金額無法核對')
                data['amount']=format_minor(minor,precision)
            draft=resolve_expense(conn,parse(data))
            if set(payload['patch'])=={'project_id'} and draft.project==row['project_id']:
                raise ApiError('VALIDATION_ERROR','專案歸屬沒有變更')
            if draft.project is not None and (draft.project!=row['project_id'] or draft.expense.timestamp!=row['timestamp']):
                from .planning import membership
                membership(conn,draft.project,draft.expense.timestamp)
            accounts,categories=choices(conn,cards=row['transaction_type']=='expense',foreign=True)
            if data['account_key'] not in accounts or data['category_key'] not in categories and data['category_key']!=row['category_key']:
                raise ApiError('VALIDATION_ERROR','請選擇本版已開放的帳戶與分類')
            if account_currency(conn,data['account_key'])!=row['currency']:
                raise ApiError('VALIDATION_ERROR','請選擇同幣別帳戶，保留原幣金額')
        elif action=='update':
            from .web_transfer import prepare as transfer_prepare,parse as transfer_parse
            legs=[dict(r) for r in conn.execute('SELECT * FROM transactions WHERE transfer_group_id=?',(row['transfer_group_id'],))]
            out=next(r for r in legs if r['transfer_leg']=='out');incoming=next(r for r in legs if r['transfer_leg']=='in')
            patch=payload['patch']
            data={'idempotency_key':'web:00000000-0000-4000-8000-000000000000','type':row['transaction_type'],
                  'from_account_key':patch.get('from_account_key',out['account_key']),
                  'to_account_key':patch.get('to_account_key',incoming['account_key']),
                  'amount_out':patch.get('amount_out',str(out['amount'])),
                  'amount_in':patch.get('amount_in',patch.get('amount_out',str(incoming['amount'])) if out['currency']==incoming['currency'] else str(incoming['amount'])),
                  'occurred_at':patch.get('occurred_at',out['timestamp']),'note':patch.get('note',out['note'])}
            fee=conn.execute('SELECT * FROM transactions WHERE fee_of_transaction_id=?',(out['id'],)).fetchone()
            if fee:
                data['fee']={'amount':patch.get('fee_amount',str(fee['amount'])),'category_key':patch.get('fee_category_key',fee['category_key'])}
            prepared,_=transfer_prepare(conn,transfer_parse(data),unchanged_fee=fee['category_key'] if fee else None)
            if (prepared['currency_out'],prepared['currency_in'])!=(out['currency'],incoming['currency']):
                raise ApiError('VALIDATION_ERROR','修改轉帳時須保留兩端原幣')
    origin=origin or {'source':'web','client':'wealth-dashboard','actor':'web:owner','request_id':request_id}
    with authorized():
        check_enabled()
        if action=='update':
            return write.update_transaction(c,tx_id,payload,now=now,origin=origin,locked_guard=guard,before_commit=check_enabled)
        if action=='delete':
            return write.delete_transaction(c,tx_id,expected_version=payload['expected_version'],now=now,origin=origin,locked_guard=guard,before_commit=check_enabled)
        return write.restore_transaction(c,tx_id,now=now,origin=origin,locked_guard=guard,before_commit=check_enabled)
