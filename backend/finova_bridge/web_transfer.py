"""Owner transfer adapter. The shared core owns both legs and the fee."""
from decimal import Decimal, localcontext

from finance_core import accounts_write as a, write
from finova_v1 import store as legacy
from finova_v1.errors import ApiError
from ledger_api.money import format_minor
from .web_transaction import choices


def invalid(message):
    raise ApiError('VALIDATION_ERROR',message)


def parse(body):
    allowed={'idempotency_key','type','from_account_key','to_account_key','amount_out','amount_in','occurred_at','note','fee'}
    required=allowed-{'amount_in','note','fee'}
    if type(body) is not dict or set(body)-allowed or not required<=body.keys():
        invalid('轉帳欄位錯誤')
    if body['type'] not in ('transfer','credit_card_payment'):
        invalid('請選轉帳或繳卡費')
    dummy={'idempotency_key':body['idempotency_key'],'type':'expense','amount':'1',
           'currency':'TWD','occurred_at':body['occurred_at'],'account_key':body['from_account_key'],
           'category_key':'food','merchant':'轉帳','note':body.get('note'),'tag_ids':[],'project_id':None}
    expense=legacy.expense_from(dummy)
    if not isinstance(body['to_account_key'],str) or not legacy.FIELD.fullmatch(body['to_account_key']):
        invalid('轉入帳戶錯誤')
    fee=body.get('fee')
    if fee is not None and (type(fee) is not dict or set(fee)!={'amount','category_key'}
                            or not isinstance(fee['category_key'],str) or not legacy.FIELD.fullmatch(fee['category_key'])):
        invalid('請選擇手續費金額及分類')
    amounts=[body['amount_out']]+([body['amount_in']] if 'amount_in' in body else [])+([fee['amount']] if fee else [])
    if any(not isinstance(amount,str) for amount in amounts):
        invalid('請輸入十進位金額')
    return dict(body,idempotency_key=expense.key.removeprefix('finova:'),occurred_at=expense.timestamp,
                note=expense.note or None,fee=fee)


def rows_for_key(c,key):
    return c.execute('SELECT version FROM transactions WHERE idempotency_key IN (?,?,?)',
                     (key+'#out',key+'#in',key+'#fee')).fetchall()


def prepare(c,body,*,readable=False,replay=False,unchanged_fee=None):
    accounts,categories=choices(c,cards=True,readable=readable,foreign=True)
    source,target=body['from_account_key'],body['to_account_key']
    if source==target or source not in accounts or target not in accounts:
        invalid('請選擇兩個不同且已開放的帳戶')
    sides={row['account_key']:row for row in a.rows(c,
        'SELECT a.account_key,a.account_group,a.currency,c.minor_exponent FROM accounts a JOIN currencies c ON c.code=a.currency WHERE a.account_key IN (?,?)',
        (source,target))}
    if len(sides)!=2:
        invalid('帳戶幣別設定需要核對')
    debit,credit=sides[source],sides[target]
    card=credit['account_group']=='credit_card'
    if debit['account_group']=='credit_card' or card!=(body['type']=='credit_card_payment'):
        invalid('信用卡只可作為繳卡費的收款帳戶')
    currencies=(debit['currency'],credit['currency'])
    foreign=currencies[0]!=currencies[1]
    if card and currencies!=('TWD','TWD'):
        invalid('繳卡費請選擇台幣帳戶')
    if foreign and 'amount_in' not in body:
        invalid('跨幣別轉帳須填寫實際轉入金額')
    amounts=[]
    for key,item,value in (('amount_out',debit,body['amount_out']),('amount_in',credit,body.get('amount_in',body['amount_out']))):
        _,minor=write._parse_amount(value,key,item['minor_exponent'])
        amounts.append(format_minor(minor,item['minor_exponent']))
    if not foreign and amounts[0]!=amounts[1]:
        invalid('同幣別轉出與轉入金額須相同；手續費另列')
    fee=body.get('fee')
    if fee:
        category=fee['category_key']
        kind=c.execute('SELECT kind FROM categories WHERE category_key=?',(category,)).fetchone()
        if (category not in categories and category!=unchanged_fee) or not kind or kind[0]!='expense':
            invalid('請選擇可用的手續費支出分類')
        _,minor=write._parse_amount(fee['amount'],'fee',debit['minor_exponent'])
        fee=dict(fee,amount=format_minor(minor,debit['minor_exponent']))
    if replay:
        key=body['idempotency_key']
        if any(r[0]!=1 for r in rows_for_key(c,key)) or c.execute(
            'SELECT 1 FROM raw_events WHERE idempotency_key=?',('finova:'+key,)).fetchone():
            raise write._conflict(key)
    normalized=dict(body,amount_out=amounts[0],amount_in=amounts[1],fee=fee,
                    currency_out=currencies[0],currency_in=currencies[1])
    if foreign:
        with localcontext() as context:
            context.prec=30
            ratio=format(Decimal(amounts[1])/Decimal(amounts[0]),'.10g')
    else:
        ratio='1'
    proof=a.digest({'body':normalized,'sides':sides,'names':[accounts[source],accounts[target]]})
    return normalized,{'proof':proof,'from':accounts[source],'to':accounts[target],
                       'currency_out':currencies[0],'currency_in':currencies[1],'amount_out':amounts[0],
                       'amount_in':amounts[1],'fee':fee['amount'] if fee else None,'rate':ratio}


def create(c,body,*,now,request_id,check_enabled,authorized,proof=None,origin=None):
    parsed=parse(body)
    with authorized():
        check_enabled()
        prior=bool(rows_for_key(c,parsed['idempotency_key']))
        normalized,quote=prepare(c,parsed,readable=prior)
        if proof is not None and normalized['currency_out']==normalized['currency_in']:
            invalid('請選擇不同幣別的兩個帳戶')
        if (normalized['currency_out'],normalized['currency_in'])!=('TWD','TWD') and proof is None:
            invalid('請先預覽跨幣別轉帳')
        def guard(conn):
            check_enabled()
            known=bool(rows_for_key(conn,parsed['idempotency_key']))
            current,fresh=prepare(conn,parsed,readable=known,replay=True)
            if current!=normalized or (proof is not None and not known and fresh['proof']!=proof):
                raise write.errors.WriteError('VERSION_CONFLICT','帳戶或預覽已變更，請重新核對')
        return write.create_transfer(c,dict(normalized,origin=origin or {'source':'web','client':'wealth-dashboard','actor':'web:owner','request_id':request_id}),
                  now=now,allow_fee=True,allow_inactive_replay=True,locked_guard=guard,before_commit=check_enabled)
