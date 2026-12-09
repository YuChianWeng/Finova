"""Cross-currency account choices and balances in original minor units."""
from datetime import date, datetime
from decimal import Decimal
import json
import re

from finance_core import accounts_write as a, write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import KEY, name, revision
from ledger_api.money import exact_minor, format_minor
from ledger_api.timeutil import TAIPEI
from .web_transaction import choices

LIMIT=20000


def balance_for(c,row,now):
    if not row['opening_date'] or row['opening_balance_minor'] is None:
        return None
    events=[]
    for event in c.execute("""SELECT timestamp,currency,status,signed_amount_minor,signed_amount
                              FROM transactions WHERE account_key=? ORDER BY id LIMIT ?""",(row['account_key'],LIMIT+1)):
        amount=exact_minor(event[3],event[4],row['minor_exponent'])
        if event[1]!=row['currency'] or event[2]!='confirmed' or amount is None:
            return None
        events.append((a.instant(event[0]),amount))
    return a.balance(row,events,now) if len(events)<=LIMIT else None


def listing(c,*,now=None,foreign_only=False,include_archived=False):
    now=now or datetime.now(TAIPEI)
    accounts,_=choices(c,foreign=True,readable=include_archived)
    rows=[]
    for row in a.rows(c,"""SELECT a.*,x.minor_exponent
                            FROM accounts a JOIN currencies x ON x.code=a.currency ORDER BY a.sort_order,a.account_key"""):
        key=row['account_key']
        if key not in accounts or foreign_only and row['currency']=='TWD':
            continue
        exponent=row['minor_exponent']
        try:balance=balance_for(c,row,now)
        except WriteError:balance=None
        item={'id':key,'name':row['display_name'],'currency':row['currency'],'decimals':exponent,
              'balance':format_minor(balance,exponent) if balance is not None else None}
        if include_archived:
            item.update(archived=not bool(row['is_active']),
                        revision=revision({field:value for field,value in row.items() if field!='minor_exponent'}))
        rows.append(item)
    return {'accounts':rows,'currencies':[{'code':code,'decimals':exponent} for code,exponent in c.execute(
        "SELECT code,minor_exponent FROM currencies WHERE code<>'TWD' ORDER BY code")]}


def create_account(c,body,*,now,origin,check_enabled):
    if (type(body) is not dict or set(body)!={'name','currency','opening_date','opening','idempotency_key'}
            or not isinstance(body['idempotency_key'],str) or not KEY.fullmatch(body['idempotency_key'])
            or not isinstance(body['currency'],str) or body['currency']=='TWD'):
        w._invalid('account','請輸入外幣帳戶名稱及幣別')
    label=name(body['name'])
    day,amount=body['opening_date'],body['opening']
    if (day is None)!=(amount is None):w._invalid('opening','期初日期及金額須一起填寫')
    if day is not None:
        try:
            parsed=date.fromisoformat(day)
            if parsed.isoformat()!=day or parsed>now.date():raise ValueError()
        except (TypeError,ValueError):w._invalid('opening','期初日期須有效且不可晚於今天')
        if not isinstance(amount,str) or not re.fullmatch(r'(?:0|[1-9][0-9]{0,10})(?:\.[0-9]{1,8})?',amount):
            w._invalid('opening','請輸入符合外幣精度的非負期初金額')
    stamp=w._stamp_now(now)
    key='fx-account:'+body['idempotency_key']
    account='webacct:'+body['idempotency_key'][4:]
    org=w._origin({'origin':origin})
    w._begin(c)
    try:
        check_enabled()
        old=c.execute('SELECT payload_json FROM raw_events WHERE idempotency_key=?',(key,)).fetchone()
        if old:
            if json.loads(old[0])['request']!=body:raise w._conflict(key)
            check_enabled();c.commit()
            return {'status':'duplicate','id':account}
        currency=c.execute('SELECT minor_exponent FROM currencies WHERE code=?',(body['currency'],)).fetchone()
        if not currency:w._invalid('currency','請選擇帳本已有的外幣')
        minor=None
        if amount is not None:
            exact=Decimal(amount).scaleb(currency[0])
            minor=int(exact)
            if minor!=exact or minor>a.CAP:w._invalid('opening','期初金額超過可儲存範圍或幣別精度')
        if (c.execute('SELECT 1 FROM accounts WHERE display_name=? OR account_key=?',(label,label)).fetchone()
                or c.execute('SELECT 1 FROM account_aliases WHERE alias=?',(label,)).fetchone()):
            w._invalid('name','這個帳戶名稱已使用')
        meta=w._metadata(c)
        w._refuse_if_unsupported(c,meta,request_id=org.request_id)
        c.execute("""INSERT INTO accounts(account_key,display_name,account_type,account_group,currency,bucket,
                                       opening_date,opening_balance_minor,created_at,updated_at)
                     VALUES(?,?,'other','bank',?,'living',?,?,?,?)""",
                  (account,label,body['currency'],day,minor,stamp,stamp))
        w._insert_raw_event(c,key=key,source=org.source,event_type='finance_fx_account',stamp=stamp,
                           payload={'request':body,'account':account,'request_id':org.request_id,'actor':org.actor})
        check_enabled();c.commit()
        return {'status':'created','id':account}
    except BaseException as error:
        w._rollback(c)
        mapped=w._map_failure(error)
        if mapped is error:raise
        raise mapped from error
