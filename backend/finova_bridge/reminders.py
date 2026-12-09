"""Current owner reminders derived from confirmed ledger state."""
from datetime import date,timedelta
from decimal import Decimal
import json

from finance_core import accounts_write as a,write as w

from . import card_statements,planning,recurring
from .fx import listing as account_options
from .web_transaction import choices

SETTINGS_KEY='finova.reminders.v1'
DEFAULT={'reconcile_days':30,'card_days':3}


def settings(c):
    row=c.execute('SELECT value FROM meta WHERE key=?',(SETTINGS_KEY,)).fetchone()
    return json.loads(row[0]) if row else dict(DEFAULT)


def save(c,body,stamp):
    current=settings(c)
    planning.check_rev(body['expected_revision'],a.digest(current))
    value={field:body[field] for field in DEFAULT}
    if type(value['reconcile_days']) is not int or not 1<=value['reconcile_days']<=365:
        w._invalid('reconcile_days','對帳提醒須為 1 至 365 天')
    if type(value['card_days']) is not int or not 0<=value['card_days']<=14:
        w._invalid('card_days','卡費提醒須為到期前 0 至 14 天')
    c.execute("""INSERT INTO meta(key,value,updated_at) VALUES(?,?,?)
                 ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
              (SETTINGS_KEY,w._canonical_json(value),stamp))
    return 'reminders'


def listing(c,now):
    config=settings(c)
    today=now.date()
    result=[]
    def add(kind,name,detail):
        result.append({'kind':kind,'name':name,'detail':detail})
    for rule in recurring.listing(c,now):
        template=rule['template']
        if template and rule['due']:
            add('recurring',rule['name'],rule['next']+' · '+template['currency']+' '+template['amount']+
                (' · '+rule['message'] if rule['message'] else ' · 待確認'))
    month=today.isoformat()[:7]
    currencies=[r[0] for r in c.execute('SELECT DISTINCT currency FROM budgets WHERE effective_from<=? ORDER BY currency',(month,))]
    for currency in currencies:
        for line in planning.budget_snapshot(c,month,currency,now)['lines']:
            if line['status'] in ('warning','over'):
                title='已達上限' if line['status']=='over' else '已用至少 80%'
                add('budget',line['name']+' · '+title,currency+' '+line['used']+' ／ '+line['limit'])
    missing=0
    allowed,_=choices(c,cards=True)
    for key,name,opening in c.execute("SELECT account_key,display_name,opening_date FROM accounts WHERE currency='TWD'"):
        if key not in allowed:continue
        if not opening:
            missing+=1
            continue
        recent=c.execute('SELECT as_of FROM reconciliations WHERE account_key=? ORDER BY julianday(as_of) DESC LIMIT 1',(key,)).fetchone()
        reference=a.instant(recent[0]).date() if recent else date.fromisoformat(opening)
        days=(today-reference).days
        if days>=config['reconcile_days']:
            add('reconcile',name+'待對帳',f'距上次核對 {days} 天')
    if missing:add('opening',f'{missing} 個帳戶待設定期初','設定後可計算帳面餘額')
    start=(today-timedelta(days=29)).isoformat()
    count=c.execute("""SELECT count(*) FROM transactions t JOIN accounts a ON a.account_key=t.account_key
                       WHERE t.date BETWEEN ? AND ? AND t.status='confirmed' AND a.bucket='living'
                       AND t.transaction_type IN ('income','expense')
                       AND (t.category_key IS NULL OR t.category_key='other')""",(start,today.isoformat())).fetchone()[0]
    if count:add('category',f'{count} 筆收支待確認分類','最近 30 天')
    for goal in planning.savings(c,now,account_options(c,now=now)['accounts']):
        if goal['status']=='active' and goal['behind']:
            add('goal',goal['name']+'進度落後','期限 '+goal['deadline'])
    from .notification_drafts import waiting as notices
    waiting=notices(c)
    if waiting:add('notification',f'{waiting} 筆通知草稿待確認','iPhone 刷卡通知')
    from .obligations import listing as obligations
    for item in obligations(c)['rows']:
        if item['outstanding'] and item['due'] and item['due']<=(today+timedelta(days=7)).isoformat():
            add('obligation',item['name']+'待結清','期限 '+item['due']+' · '+item['currency']+' '+item['remaining'])
    for card in card_statements.listing(c)['cards']:
        if card['close_day'] is None:continue
        for offset in (0,-1):
            bill=card_statements.detail(c,card['id'],planning.shift_month(month,offset),now)
            remaining=bill['summary']['remaining']
            if bill['summary']['open']:continue
            if remaining is not None and Decimal(remaining)>0 and bill['due']:
                if (date.fromisoformat(bill['due'])-today).days<=config['card_days']:
                    add('card',card['name']+'待繳卡費','到期 '+bill['due']+' · TWD '+remaining)
            break
    return {'settings':config,'revision':a.digest(config),'rows':result}
