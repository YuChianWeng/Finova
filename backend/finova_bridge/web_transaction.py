"""Owner web expense/income policy; all writes still belong to finance_core."""
from datetime import datetime
from dataclasses import dataclass, replace
from decimal import Decimal
import re

from finance_core import write
from finance_core.errors import WriteError
from finova_v1 import store as legacy
from finova_v1.errors import ApiError
from .legacy_expense import _replay

GROUPS = ('cash','bank','stored_value')
KINDS = ('expense','income')

@dataclass(frozen=True)
class Draft:
    kind: str
    expense: object
    tags: tuple
    project: str | None = None
    currency: str = 'TWD'
    foreign_amount: str | None = None

    def __iter__(self): return iter((self.kind,self.expense))


@dataclass(frozen=True)
class ForeignExpense(legacy.Expense):
    currency: str
    exponent: int

    @property
    def amount(self):
        return format(Decimal(self.minor).scaleb(-self.exponent),'f')


def parse(payload):
    if type(payload) is not dict or payload.get('type') not in KINDS:
        raise ApiError('VALIDATION_ERROR','目前只接受支出或收入')
    kind=payload['type']
    body=dict(payload)
    tags=body.get('tag_ids',[])
    if type(tags) is not list or len(tags)>10 or any(not isinstance(t,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}',t) for t in tags) or len(set(tags))!=len(tags):
        raise ApiError('VALIDATION_ERROR','最多選擇 10 個不同標籤')
    body['tag_ids']=[]
    project=body.get('project_id')
    if project is not None and (kind!='expense' or not isinstance(project,str) or not legacy.FIELD.fullmatch(project)):
        raise ApiError('VALIDATION_ERROR','支出須使用有效的專案識別碼')
    body['project_id']=None
    body['type']='expense'
    currency=body.get('currency')
    if not isinstance(currency,str) or not re.fullmatch('[A-Z]{3,8}',currency):
        raise ApiError('VALIDATION_ERROR','請選擇帳戶的原幣')
    foreign_amount=None
    if currency!='TWD':
        foreign_amount=body.get('amount')
        if not isinstance(foreign_amount,str) or not re.fullmatch(r'(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,8})?',foreign_amount):
            raise ApiError('VALIDATION_ERROR','請輸入十進位金額')
        body.update(currency='TWD',amount='1')
    if kind=='income' and not body.get('merchant'):
        body['merchant']='未命名收入'
    return Draft(kind,legacy.expense_from(body),tuple(sorted(tags)),project,currency,foreign_amount)


def resolve_expense(c,draft):
    if not isinstance(draft,Draft) or draft.foreign_amount is None:
        return draft
    from .planning import exponent
    precision=exponent(c,draft.currency)
    if len(draft.foreign_amount.partition('.')[2])>precision:
        raise WriteError('AMOUNT_PRECISION','金額小數位數不符合帳戶原幣')
    _,minor=write._parse_amount(draft.foreign_amount,'amount',precision)
    fields=vars(draft.expense)
    return replace(draft,expense=ForeignExpense(**(fields|{'minor':minor}),currency=draft.currency,exponent=precision),
                   foreign_amount=None)


def account_currency(c,key):
    row=c.execute('SELECT currency FROM accounts WHERE account_key=?',(key,)).fetchone()
    return row[0] if row else None


def choices(connection,*,readable=False,cards=False,foreign=False):
    accounts={}
    for key,name in connection.execute("""SELECT a.account_key,a.display_name FROM accounts a
        WHERE (:readable=1 OR a.is_active=1) AND (a.currency='TWD' OR (:foreign=1 AND a.account_group<>'credit_card'))
          AND EXISTS (SELECT 1 FROM currencies m WHERE m.code=a.currency)
          AND a.bucket='living' AND (a.is_debt=0 OR (:cards=1 AND a.account_group='credit_card' AND a.is_debt=1))
          AND (a.account_group IN ('cash','bank','stored_value') OR (:cards=1 AND a.account_group='credit_card'))
          AND NOT EXISTS (SELECT 1 FROM accounts b WHERE b.is_active=1 AND b.account_key<>a.account_key
            AND (b.display_name IN (a.account_key,a.display_name) OR b.account_key=a.display_name))
          AND NOT EXISTS (SELECT 1 FROM account_aliases x
            WHERE x.alias IN (a.account_key,a.display_name) AND x.account_key<>a.account_key)
        ORDER BY a.sort_order,a.display_name,a.account_key""",{"cards":int(cards),"readable":int(readable),"foreign":int(foreign)}):
        if isinstance(key,str) and legacy.FIELD.fullmatch(key) and legacy.label(name):
            accounts[key]=name
    from .account_state import deleted_keys
    try:hidden=deleted_keys(connection)
    except WriteError as error:raise ApiError(error.api_code,error.message,details=error.details) from None
    accounts={key:name for key,name in accounts.items() if key not in hidden}
    categories={key:name for key,name in connection.execute("""SELECT category_key,display_name FROM categories
        WHERE is_active=1 AND kind IN ('expense','income') AND (?=1 OR (is_hidden=0 AND NOT EXISTS (SELECT 1 FROM categories p WHERE p.category_key=categories.parent_category AND p.is_hidden=1))) ORDER BY sort_order,category_key""",(int(readable),))
        if isinstance(key,str) and legacy.FIELD.fullmatch(key) and legacy.label(name)}
    return accounts,categories


def create(connection, parsed, *, now:datetime, request_id:str, check_enabled, authorized, origin=None):
    parsed=resolve_expense(connection,parsed)
    kind,expense=parsed
    tags=getattr(parsed,'tags',())
    project=getattr(parsed,'project',None)
    currency=getattr(expense,'currency','TWD')
    key=expense.key.removeprefix('finova:')
    check_enabled()

    def guard(conn):
        check_enabled()
        prior=_replay(conn,expense,key,kind,tags,project)
        if prior is None:
            accounts,categories=choices(conn,cards=kind=='expense',foreign=True)
            if expense.account not in accounts:
                raise WriteError('UNKNOWN_ACCOUNT','請選擇此交易類型可用的帳戶')
            if account_currency(conn,expense.account)!=currency:
                write._invalid('currency','幣別須與帳戶原幣相同')
            if expense.category not in categories:
                raise WriteError('UNKNOWN_CATEGORY','請選擇已開放的收入或支出分類')
            if project is not None:
                from .planning import membership
                membership(conn,project,expense.timestamp)
        return prior

    body={'idempotency_key':key,'type':kind,'amount':expense.amount,'currency':currency,
          'account_key':expense.account,'category_key':expense.category,'occurred_at':expense.timestamp,
          'merchant':expense.merchant,'note':expense.note or None,'tag_ids':list(tags),'project_id':project,
          'origin':origin or {'source':'web','client':'wealth-dashboard','actor':'web:owner','request_id':request_id}}
    with authorized():
        check_enabled()
        return write.create_transaction(connection,body,now=now,replay_guard=guard,before_commit=check_enabled)
