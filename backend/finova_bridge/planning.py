"""Owner budget, project, and savings writes on schema 2."""
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
import json
import re

from finance_core import accounts_write as a, write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import KEY, name
from finova_v1.store import FIELD, visible_text
from ledger_api.money import divide_minor, format_minor
from ledger_api.reporting import effective_project_status
from ledger_api.service import LedgerService

from .fx import listing as account_options
from .web_transaction import choices

PROJECT_STATUSES=('planned','active','closed','archived')
GOAL_STATUSES=('active','achieved','archived')
MAX_ITEMS=200
MAX_BUDGET_LINES=50
MAX_MINOR=a.CAP
ROLLOVER_MONTHS=60
EXPENSE_SQL="""(t.transaction_type IN ('expense','loan_interest_payment') OR
    (t.transaction_type='adjustment' AND r.event_type='finance_card_refund'))"""
USED_SQL="""SUM((CASE WHEN t.transaction_type='adjustment' THEN -1 ELSE 1 END)
    * ledger_minor(t.amount_minor,t.amount,t.currency))"""


def iso_day(value,field):
    try:
        result=date.fromisoformat(value)
        if result.isoformat()==value and 1900<=result.year<=2199:
            return result
    except (TypeError,ValueError):
        pass
    w._invalid(field,'請輸入有效日期')


def iso_month(value):
    if not isinstance(value,str) or not re.fullmatch(r'(?:19|20|21)[0-9]{2}-(?:0[1-9]|1[0-2])',value):
        w._invalid('month','請輸入有效月份')
    return value


def shift_month(value,delta):
    year,month=map(int,value.split('-'))
    index=year*12+month-1+delta
    return f'{index//12:04d}-{index%12+1:02d}'


def as_minor(value,exp,field='amount',*,signed=False):
    pattern=(r'-?' if signed else '')+r'(?:0|[1-9][0-9]{0,13})(?:\.[0-9]{1,8})?'
    if not isinstance(value,str) or not re.fullmatch(pattern,value):
        w._invalid(field,'請輸入十進位金額')
    exact=Decimal(value).scaleb(exp)
    minor=int(exact)
    if exact!=minor or abs(minor)>MAX_MINOR:
        w._invalid(field,'金額超過範圍或幣別小數位數')
    return minor


def exponent(c,currency):
    if isinstance(currency,str):
        row=c.execute('SELECT minor_exponent FROM currencies WHERE code=?',(currency,)).fetchone()
        if row:return row[0]
    w._invalid('currency','請選擇帳本已設定的幣別')


def expense_categories(c):
    _,allowed=choices(c)
    return {key:label for key,label in c.execute("SELECT category_key,display_name FROM categories WHERE kind='expense' ORDER BY sort_order,category_key") if key in allowed}


def check_category(c,key):
    if key is not None and (not isinstance(key,str) or key not in expense_categories(c)):
        w._invalid('category','請選擇啟用的支出分類')


def membership(c,project_id,occurred):
    """Check a new project assignment inside the transaction's write lock."""
    if project_id is None:return
    row=c.execute('SELECT start_date,end_date,status FROM projects WHERE project_id=?',(project_id,)).fetchone()
    if not row:
        raise WriteError('UNKNOWN_PROJECT','找不到這個專案')
    if row[2] in ('closed','archived') or not row[0]<=occurred[:10]<=row[1]:
        w._invalid('project_id','須選擇可記帳的專案，並使用專案期間內的日期')


def settings(c,table,keycol,key):
    found=a.rows(c,f'SELECT * FROM {table} WHERE {keycol}=?',(key,))
    if not found:raise WriteError('NOT_FOUND','找不到此設定')
    return found[0]


def check_rev(expected,current):
    if expected!=current:
        raise WriteError('VERSION_CONFLICT','設定已有變動，請重新讀取後再操作')


def budget_def(c,currency,key,month):
    vals=a.rows(c,"""SELECT * FROM budgets WHERE currency=? AND category_key IS ? AND effective_from<=?
                     ORDER BY effective_from DESC,created_at DESC,budget_id DESC LIMIT 1""",(currency,key,month))
    return vals[0] if vals else None


def budget_line(key,name,monthly,carry,used,projected,exp,rev,configured_month=None,rollover=False):
    limit=monthly+carry
    status='over' if used>=limit and (limit>0 or used>0) else 'warning' if limit>0 and used*5>=limit*4 else 'ok'
    return {'category':key,'name':name,'base':format_minor(monthly,exp),'carry':format_minor(carry,exp),
            'limit':format_minor(limit,exp),'used':format_minor(used,exp),'remaining':format_minor(limit-used,exp),
            'projected':projected,'status':status,'revision':rev,'effective_month':configured_month,
            'rollover':rollover}


def budget_snapshot(c,month,currency,now):
    month=iso_month(month)
    exp=exponent(c,currency)
    service=LedgerService(c,now=now)
    configured={}
    for row in a.rows(c,"""SELECT * FROM budgets WHERE currency=? AND effective_from<=?
                           ORDER BY effective_from DESC,created_at DESC,budget_id DESC""",(currency,month)):
        configured.setdefault(row['category_key'],{}).setdefault(row['effective_from'],row)
    start_month=shift_month(month,-ROLLOVER_MONTHS)
    end_date=min(now.date().isoformat(),month+'-'+str(monthrange(*map(int,month.split('-')))[1]))
    used={}
    for at,key,amount in c.execute(f"""SELECT substr(t.date,1,7),t.category_key,{USED_SQL}
        FROM transactions t JOIN accounts acc ON acc.account_key=t.account_key
        LEFT JOIN projects p ON p.project_id=t.project_id LEFT JOIN raw_events r ON r.id=t.raw_event_id
        WHERE {EXPENSE_SQL} AND t.currency=? AND t.status='confirmed' AND acc.bucket<>'investment'
          AND COALESCE(p.count_in_monthly_budget,1)=1 AND t.date BETWEEN ? AND ?
          AND ledger_instant(t.timestamp)<=?
        GROUP BY substr(t.date,1,7),t.category_key""",(currency,start_month+'-01',end_date,service.now_instant)):
        dim=used.setdefault(at,{})
        for bucket in {None,key,service.meta.main_key(key) if key in service.meta.categories else None}:
            dim[bucket]=dim.get(bucket,0)+int(amount)
    year,num=map(int,month.split('-'))
    days=monthrange(year,num)[1]
    elapsed=days if end_date==month+f'-{days:02d}' else now.day if now.strftime('%Y-%m')==month else 0
    totals=[]
    for key,defs in configured.items():
        months=sorted(defs)
        edge=0
        prior=None
        carry=0
        for offset in range(-ROLLOVER_MONTHS,1):
            step=shift_month(month,offset)
            while edge<len(months) and months[edge]<=step:
                prior=defs[months[edge]]
                edge+=1
            if prior is None:
                continue
            carry=carry if prior['rollover'] else 0
            spent=used.get(step,{}).get(key,0)
            if offset==0:
                label=service.meta.categories[key].name if key in service.meta.categories else '月總預算' if key is None else key
                projected=divide_minor(spent*days,elapsed,exp) if elapsed else format_minor(spent,exp)
                totals.append(budget_line(key,label,prior['amount_minor'],carry,spent,projected,exp,
                                          a.digest(prior),prior['effective_from'],bool(prior['rollover'])))
            else:
                carry=max(0,prior['amount_minor']+carry-spent)
    totals.sort(key=lambda item:(item['category'] is not None,item['name'],item['category'] or ''))
    return {'month':month,'currency':currency,'lines':totals,
            'total_used':format_minor(used.get(month,{}).get(None,0),exp)}


def budget_write(c,action,body,stamp):
    month=iso_month(body['month'])
    exp=exponent(c,body['currency'])
    key=body['category']
    if key is not None and not isinstance(key,str):
        w._invalid('category','分類格式不符')
    current=budget_def(c,body['currency'],key,month)
    exact=current is not None and current['effective_from']==month
    # An explicit add only checks for an existing definition for its own month.
    if action!='budget' or exact or body['expected_revision'] is not None:
        check_rev(body['expected_revision'],a.digest(current) if current else None)
    if action=='budget-remove':
        if not exact:w._invalid('month','此月使用前期設定，請選擇其生效月份')
        c.execute('DELETE FROM budgets WHERE currency=? AND category_key IS ? AND effective_from=?',(body['currency'],key,month))
    else:
        if not exact:check_category(c,key)
        if type(body['rollover']) is not bool:w._invalid('rollover','結轉格式錯誤')
        amount=as_minor(body['amount'],exp)
        if exact:
            c.execute('UPDATE budgets SET amount_minor=?,rollover=?,updated_at=? WHERE budget_id=?',
                      (amount,int(body['rollover']),stamp,current['budget_id']))
        else:
            c.execute("""INSERT INTO budgets(budget_id,category_key,currency,amount_minor,effective_from,rollover,created_at,updated_at)
                         VALUES(?,?,?,?,?,?,?,?)""",(body['idempotency_key'][4:],key,body['currency'],amount,month,int(body['rollover']),stamp,stamp))
    return month


def project_config(c,row):
    budgets=a.rows(c,'SELECT currency,category_key,amount_minor FROM project_budgets WHERE project_id=? ORDER BY currency,category_key,amount_minor',(row['project_id'],))
    return a.digest({'project':row,'budgets':budgets}),budgets


def projects(c,service,now):
    output=[]
    for row in a.rows(c,'SELECT * FROM projects ORDER BY start_date DESC,project_id'):
        key=row['project_id']
        rev,limits=project_config(c,row)
        usage={}
        for currency,category,used in c.execute(f"""SELECT t.currency,t.category_key,{USED_SQL}
            FROM transactions t LEFT JOIN raw_events r ON r.id=t.raw_event_id
            JOIN accounts acc ON acc.account_key=t.account_key
            WHERE {EXPENSE_SQL} AND t.project_id=? AND t.status='confirmed'
              AND acc.bucket<>'investment' AND ledger_instant(t.timestamp)<=?
            GROUP BY t.currency,t.category_key""",(key,service.now_instant)):
            dims=usage.setdefault(currency,{})
            for bucket in {None,category,service.meta.main_key(category) if category in service.meta.categories else None}:
                dims[bucket]=dims.get(bucket,0)+used
        lines=[]
        for limit in limits:
            currency,category=limit['currency'],limit['category_key']
            exp=service.meta.exponent(currency)
            used=usage.get(currency,{}).get(category,0)
            label=service.meta.categories[category].name if category in service.meta.categories else '專案總預算' if category is None else category
            lines.append(dict(budget_line(category,label,limit['amount_minor'],0,used,None,exp,rev),currency=currency))
        start,end=iso_day(row['start_date'],'start_date'),iso_day(row['end_date'],'end_date')
        days_left=max(0,(end-max(start,now.date())).days+1)
        daily={}
        if days_left and row['status'] not in ('closed','archived'):
            for line in lines:
                if line['category'] is None:
                    code=line['currency']
                    exp=service.meta.exponent(code)
                    remaining=int(Decimal(line['remaining']).scaleb(exp))
                    daily[code]=divide_minor(max(0,remaining),days_left,exp)
        output.append({'id':key,'name':row['name'],'start':start.isoformat(),'end':end.isoformat(),'note':row['note'],
                       'status':effective_project_status(row['status'],start,end,now.date()),'stored_status':row['status'],
                       'count_monthly':bool(row['count_in_monthly_budget']),'revision':rev,'lines':lines,
                       'days_left':days_left,'daily_available':daily,
                       'spent':{currency:format_minor(dims.get(None,0),service.meta.exponent(currency)) for currency,dims in usage.items()}})
    return output


def project_detail(c,key,now):
    row=settings(c,'projects','project_id',key)
    if row is None:w._invalid('project','找不到專案')
    service=LedgerService(c,now=now)
    daily={}
    categories={}
    for day,currency,category,used in c.execute(f"""SELECT t.date,t.currency,t.category_key,{USED_SQL}
        FROM transactions t LEFT JOIN raw_events r ON r.id=t.raw_event_id JOIN accounts acc ON acc.account_key=t.account_key
        WHERE {EXPENSE_SQL} AND t.project_id=? AND t.status='confirmed' AND acc.bucket<>'investment'
        AND ledger_instant(t.timestamp)<=? GROUP BY t.date,t.currency,t.category_key ORDER BY t.date""",(key,service.now_instant)):
        point=daily.setdefault(day,{})
        point[currency]=point.get(currency,0)+used
        main=service.meta.main_key(category) if category in service.meta.categories else None
        bucket=categories.setdefault(currency,{})
        bucket[main]=bucket.get(main,0)+used
    return {'id':key,'days':len(daily),
            'daily':[{'date':day,'amount':{code:format_minor(value,service.meta.exponent(code)) for code,value in points.items()}}
                     for day,points in list(daily.items())[-90:]],
            'categories':{code:[{'category':key,'name':service.meta.categories[key].name if key else '未分類／待對應',
                                 'amount':format_minor(value,service.meta.exponent(code))}
                                for key,value in sorted(dims.items(),key=lambda item:(-item[1],item[0] or ''))]
                          for code,dims in categories.items()}}


def project_write(c,action,body,stamp):
    key=body['id']
    if key is not None and (not isinstance(key,str) or not FIELD.fullmatch(key)):
        w._invalid('id','專案識別碼錯誤')
    old=settings(c,'projects','project_id',key) if key else None
    check_rev(body['expected_revision'],project_config(c,old)[0] if old else None)
    if action in ('project-budget','project-budget-remove'):
        if old is None:w._invalid('project','請先建立專案')
        category=body['category']
        if category is not None and not isinstance(category,str):w._invalid('category','分類格式錯誤')
        exp=exponent(c,body['currency'])
        existing=c.execute('SELECT 1 FROM project_budgets WHERE project_id=? AND currency=? AND category_key IS ?',(key,body['currency'],category)).fetchone()
        if action=='project-budget-remove' and not existing:w._invalid('category','此預算已不存在')
        if not existing:
            check_category(c,category)
            count=c.execute('SELECT count(*) FROM project_budgets WHERE project_id=?',(key,)).fetchone()[0]
            if count>=MAX_BUDGET_LINES:w._invalid('project','每個專案最多 50 個預算項目')
        c.execute('DELETE FROM project_budgets WHERE project_id=? AND currency=? AND category_key IS ?',(key,body['currency'],category))
        if action=='project-budget':
            c.execute('INSERT INTO project_budgets(project_id,currency,category_key,amount_minor) VALUES(?,?,?,?)',
                      (key,body['currency'],category,as_minor(body['amount'],exp)))
        return key
    begin,end=iso_day(body['start'],'start_date'),iso_day(body['end'],'end_date')
    if end<begin or type(body['count_monthly']) is not bool or body['status'] not in PROJECT_STATUSES:
        w._invalid('project','請核對專案起訖、狀態與預算設定')
    label,note=name(body['name']),clean_note(body['note'])
    values=(label,begin.isoformat(),end.isoformat(),body['status'],int(body['count_monthly']),note)
    if old:
        c.execute('UPDATE projects SET name=?,start_date=?,end_date=?,status=?,count_in_monthly_budget=?,note=?,updated_at=? WHERE project_id=?',
                  (*values,stamp,key))
    else:
        if c.execute('SELECT count(*) FROM projects').fetchone()[0]>=MAX_ITEMS:w._invalid('project','最多 200 個專案')
        key=body['idempotency_key'][4:]
        c.execute('INSERT INTO projects(name,start_date,end_date,status,count_in_monthly_budget,note,created_at,updated_at,project_id) VALUES(?,?,?,?,?,?,?,?,?)',
                  (*values,stamp,stamp,key))
    return key


def clean_note(value):
    if value is None:return None
    if not visible_text(value,500):w._invalid('note','備註最多 500 個可見字元')
    return value.strip() or None


def goal_entries(c,key):
    return a.rows(c,'SELECT * FROM savings_goal_entries WHERE goal_id=? ORDER BY entry_date,created_at,entry_id',(key,))


def goal_revision(row,entries):
    return a.digest({'goal':row,'entries':entries})


def savings(c,now,accounts):
    visible={row['id']:row for row in accounts}
    result=[]
    for row in a.rows(c,'SELECT * FROM savings_goals ORDER BY start_date DESC,goal_id'):
        entries=goal_entries(c,row['goal_id'])
        exp=exponent(c,row['currency'])
        linked=visible.get(row['linked_account_key'])
        if row['progress_mode']=='manual':
            current=row['start_minor']+sum(x['amount_minor'] for x in entries if x['entry_date']<=now.date().isoformat())
        else:
            current=int(Decimal(linked['balance']).scaleb(exp)) if linked and linked['currency']==row['currency'] and linked['balance'] is not None else None
        monthly=None
        projected=None
        behind=False
        start=iso_day(row['start_date'],'start')
        progress=[]
        if row['progress_mode']=='manual':
            value=row['start_minor']
            for item in entries:
                value+=item['amount_minor']
                progress.append({'date':item['entry_date'],'amount':format_minor(value,exp)})
        if current is not None and now.date()>=start:
            if current>=row['target_minor']:
                projected=now.date()
            elif row['progress_mode']=='manual' and current>row['start_minor'] and now.date()>start:
                gained=current-row['start_minor']
                days=(now.date()-start).days
                wait=((row['target_minor']-current)*days+gained-1)//gained
                if wait<=(date(2199,12,31)-now.date()).days:
                    projected=now.date()+timedelta(days=wait)
        if current is not None and row['deadline']:
            end=iso_day(row['deadline'],'deadline')
            if end>=now.date():
                left=(end.year-now.year)*12+end.month-now.month+1
                monthly=(max(0,row['target_minor']-current)+left-1)//left
            behind=current<row['target_minor'] and (end<=now.date() or projected is not None and projected>end)
        result.append({'id':row['goal_id'],'name':row['name'],'currency':row['currency'],'target':format_minor(row['target_minor'],exp),
                       'start_amount':format_minor(row['start_minor'],exp),'start':row['start_date'],'deadline':row['deadline'],
                       'mode':row['progress_mode'],'account':row['linked_account_key'],'status':row['status'],'note':row['note'],
                       'current':format_minor(current,exp) if current is not None else None,
                       'remaining':format_minor(max(0,row['target_minor']-current),exp) if current is not None else None,
                       'monthly':format_minor(monthly,exp) if monthly is not None else None,
                       'projected_date':projected.isoformat() if projected else None,'behind':behind,
                       'progress':progress[-30:],
                       'revision':goal_revision(row,entries),
                       'entries':[{'date':item['entry_date'],'amount':format_minor(item['amount_minor'],exp),'note':item['note']} for item in reversed(entries[-30:])]})
    return result


def goal_write(c,action,body,stamp,now):
    key=body['id']
    if key is not None and (not isinstance(key,str) or not FIELD.fullmatch(key)):
        w._invalid('id','目標識別碼錯誤')
    old=settings(c,'savings_goals','goal_id',key) if key else None
    entries=goal_entries(c,key) if old else []
    check_rev(body['expected_revision'],goal_revision(old,entries) if old else None)
    if action=='goal-entry':
        if not old or old['progress_mode']!='manual' or old['status']!='active':
            w._invalid('goal','只可調整使用手動模式且啟用中的目標')
        day=iso_day(body['date'],'date')
        amount=as_minor(body['amount'],exponent(c,old['currency']),signed=True)
        if not amount or not old['start_date']<=day.isoformat()<=now.date().isoformat():
            w._invalid('entry','請輸入非零金額並使用目標開始日至今天的日期')
        daily={day.isoformat():amount}
        for item in entries:
            daily[item['entry_date']]=daily.get(item['entry_date'],0)+item['amount_minor']
        balance=old['start_minor']
        for d in sorted(daily):
            balance+=daily[d]
            if not 0<=balance<=MAX_MINOR:w._invalid('amount','目標餘額不可為負或超出範圍')
        c.execute('INSERT INTO savings_goal_entries(entry_id,goal_id,entry_date,amount_minor,note,created_at) VALUES(?,?,?,?,?,?)',
                  (body['idempotency_key'][4:],key,day.isoformat(),amount,clean_note(body['note']),stamp))
        return key
    currency=body['currency']
    exp=exponent(c,currency)
    label=name(body['name'])
    target=as_minor(body['target'],exp,'target')
    start=iso_day(body['start'],'start')
    due=iso_day(body['deadline'],'deadline') if body['deadline'] is not None else None
    mode,account,status=body['mode'],body['account'],body['status']
    opening=as_minor(body['start_amount'],exp,'start_amount')
    if not target or due and due<start or mode not in ('manual','linked_account') or status not in GOAL_STATUSES:
        w._invalid('goal','請核對目標金額、日期與進度模式')
    if mode=='manual' and account is not None or mode=='linked_account' and (not isinstance(account,str) or opening!=0):
        w._invalid('account','連結模式請選擇帳戶，手動模式請填起始金額')
    fixed=(currency,mode,account,start.isoformat(),opening)
    if old:
        before=tuple(old[field] for field in ('currency','progress_mode','linked_account_key','start_date','start_minor'))
        if fixed!=before:w._invalid('goal','既有目標沿用原幣別、起始資料及進度模式')
        c.execute('UPDATE savings_goals SET name=?,target_minor=?,deadline=?,status=?,note=?,updated_at=? WHERE goal_id=?',
                  (label,target,due.isoformat() if due else None,status,clean_note(body['note']),stamp,key))
    else:
        if c.execute('SELECT count(*) FROM savings_goals').fetchone()[0]>=MAX_ITEMS:w._invalid('goal','最多 200 個目標')
        if mode=='linked_account' and not any(x['id']==account and x['currency']==currency and x['balance'] is not None for x in account_options(c,now=now)['accounts']):
            w._invalid('account','請選擇同幣別且已有可核對餘額的帳戶')
        key=body['idempotency_key'][4:]
        c.execute("""INSERT INTO savings_goals(goal_id,name,currency,target_minor,start_minor,start_date,deadline,
                         progress_mode,linked_account_key,status,note,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (key,label,currency,target,opening,start.isoformat(),due.isoformat() if due else None,
                   mode,account,status,clean_note(body['note']),stamp,stamp))
    return key


FIELDS={
 'budget':{'month','currency','category','amount','rollover'},
 'budget-remove':{'month','currency','category'},
 'project':{'id','name','start','end','status','count_monthly','note'},
 'project-budget':{'id','currency','category','amount'},
 'project-budget-remove':{'id','currency','category'},
 'goal':{'id','name','currency','target','start_amount','start','deadline','mode','account','status','note'},
 'goal-entry':{'id','date','amount','note'},
 'reminder-settings':{'reconcile_days','card_days'},
 'rule':{'id','name','kind','account','category','amount','frequency','interval','start','end','time','active','note'},
 'rule-confirm':{'id','due'},
 'rule-skip':{'id','due'},
}


def mutate(c,action,body,*,now,origin,check_enabled):
    required=FIELDS.get(action,set())|{'expected_revision','idempotency_key'}
    allowed=(required,required|{'weekday','monthday'}) if action=='rule' else (required,)
    if (action not in FIELDS or type(body) is not dict or set(body) not in allowed
            or not isinstance(body['idempotency_key'],str) or not KEY.fullmatch(body['idempotency_key'])
            or body['expected_revision'] is not None and (not isinstance(body['expected_revision'],str)
                or not re.fullmatch('[a-f0-9]{64}',body['expected_revision']))):
        w._invalid('request','規劃設定欄位不完整')
    org=w._origin({'origin':origin})
    stamp=w._stamp_now(now)
    event_key='planning:'+body['idempotency_key']
    fingerprint=a.digest({'action':action,'body':body})
    w._begin(c)
    try:
        check_enabled()
        previous=c.execute('SELECT payload_json FROM raw_events WHERE idempotency_key=?',(event_key,)).fetchone()
        if previous:
            saved=json.loads(previous[0])
            if saved['fingerprint']!=fingerprint:raise w._conflict(event_key)
            check_enabled()
            c.commit()
            return {'status':'duplicate','id':saved['id']}
        if action.startswith('budget'):
            result=budget_write(c,action,body,stamp)
        elif action.startswith('project'):
            result=project_write(c,action,body,stamp)
        elif action.startswith('goal'):
            result=goal_write(c,action,body,stamp,now)
        elif action=='reminder-settings':
            from .reminders import save
            result=save(c,body,stamp)
        else:
            from .recurring import write_rule
            result=write_rule(c,action,body,stamp,now,org)
        w._insert_raw_event(c,key=event_key,source=org.source,event_type='finance_planning',stamp=stamp,
                            payload={'operation':action,'id':result,'fingerprint':fingerprint,
                                     'request':body,'request_id':org.request_id,'actor':org.actor})
        check_enabled()
        c.commit()
        return {'status':'updated','id':result}
    except BaseException as error:
        w._rollback(c)
        mapped=w._map_failure(error)
        if mapped is error:raise
        raise mapped from error


def listing(c,now):
    from .recurring import listing as rules
    options=account_options(c,now=now)
    _,categories=choices(c)
    return {'accounts':options['accounts'],
            'categories':[{'id':key,'name':categories[key],'kind':kind} for key,kind in c.execute('SELECT category_key,kind FROM categories ORDER BY sort_order,category_key') if key in categories],
            'currencies':[{'code':code,'decimals':exp} for code,exp in c.execute('SELECT code,minor_exponent FROM currencies ORDER BY code')],
            'projects':projects(c,LedgerService(c,now=now),now),'goals':savings(c,now,options['accounts']),
            'rules':rules(c,now)}
