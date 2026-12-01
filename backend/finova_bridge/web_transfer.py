"""Canonical, scoped TWD transfers; the shared core owns all three rows."""
from finance_core import write
from finova_v1 import store as legacy
from finova_v1.errors import ApiError
from .web_transaction import choices


def parse(body):
    allowed={'idempotency_key','type','from_account_key','to_account_key','amount_out','amount_in','occurred_at','note','fee'}
    if type(body) is not dict or set(body)-allowed or not {'idempotency_key','type','from_account_key','to_account_key','amount_out','occurred_at'}<=body.keys():
        raise ApiError('VALIDATION_ERROR','轉帳欄位錯誤')
    if body['type'] not in ('transfer','credit_card_payment'):raise ApiError('VALIDATION_ERROR','請選轉帳或繳卡費')
    # Reuse frozen web amount/time/text/key validation without weakening it.
    dummy={'idempotency_key':body['idempotency_key'],'type':'expense','amount':body['amount_out'],
           'currency':'TWD','occurred_at':body['occurred_at'],'account_key':body['from_account_key'],
           'category_key':'food','merchant':'轉帳','note':body.get('note'),'tag_ids':[],'project_id':None}
    expense=legacy.expense_from(dummy)
    if not isinstance(body['to_account_key'],str) or not legacy.FIELD.fullmatch(body['to_account_key']):raise ApiError('VALIDATION_ERROR','轉入帳戶錯誤')
    if 'amount_in' in body:
        dummy['amount']=body['amount_in'];incoming=legacy.expense_from(dummy)
        if incoming.minor!=expense.minor:raise ApiError('VALIDATION_ERROR','台幣轉出與轉入金額須相同；手續費另列')
    fee=body.get('fee')
    if fee is not None:
        if type(fee) is not dict or set(fee)!={'amount','category_key'}:raise ApiError('VALIDATION_ERROR','請選擇手續費金額及分類')
        dummy.update(amount=fee['amount'],category_key=fee['category_key']);parsed=legacy.expense_from(dummy)
        fee={'amount':parsed.amount,'category_key':parsed.category}
    return dict(body,idempotency_key=expense.key.removeprefix('finova:'),amount_out=expense.amount,
                amount_in=expense.amount,occurred_at=expense.timestamp,note=expense.note or None,fee=fee)


def guard(c,body,check_enabled,*,replay=True):
    check_enabled()
    prior=replay and c.execute('SELECT 1 FROM transactions WHERE idempotency_key IN (?,?,?)',(body['idempotency_key']+'#out',body['idempotency_key']+'#in',body['idempotency_key']+'#fee')).fetchone() is not None
    accounts,categories=choices(c,cards=True,readable=bool(prior))
    source=body['from_account_key'];target=body['to_account_key']
    groups={r[0]:r[1] for r in c.execute('SELECT account_key,account_group FROM accounts')}
    if source not in accounts or target not in accounts or groups.get(source)=='credit_card':
        raise ApiError('VALIDATION_ERROR','請從已開放的現金、銀行或儲值帳戶轉出')
    card=groups.get(target)=='credit_card'
    if card!=(body['type']=='credit_card_payment'):raise ApiError('VALIDATION_ERROR','轉入信用卡須使用繳卡費；一般轉帳請選非信用卡帳戶')
    fee=body.get('fee')
    if fee and (fee['category_key'] not in categories or c.execute('SELECT kind FROM categories WHERE category_key=?',(fee['category_key'],)).fetchone()[0]!='expense'):
        raise ApiError('VALIDATION_ERROR','請選擇可用的手續費支出分類')
    # No late create may replay through an edited group or unrelated fee.
    rows=c.execute('SELECT version FROM transactions WHERE idempotency_key IN (?,?,?)',(body['idempotency_key']+'#out',body['idempotency_key']+'#in',body['idempotency_key']+'#fee')).fetchall()
    if replay and (any(r[0]!=1 for r in rows) or c.execute('SELECT 1 FROM raw_events WHERE idempotency_key=?',('finova:'+body['idempotency_key'],)).fetchone()):raise write._conflict(body['idempotency_key'])


def create(c,body,*,now,request_id,check_enabled,authorized):
    body=parse(body)
    with authorized():
        check_enabled()
        return write.create_transfer(c,dict(body,origin={'source':'web','client':'wealth-dashboard','actor':'web:owner','request_id':request_id}),
                  now=now,allow_fee=True,allow_inactive_replay=True,locked_guard=lambda conn:guard(conn,body,check_enabled),before_commit=check_enabled)
