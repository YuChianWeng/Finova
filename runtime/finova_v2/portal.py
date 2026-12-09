"""Explicit owner portal queries: complete period reports and scoped lifecycle."""
from datetime import date,datetime
from decimal import Decimal
import json
import re
from urllib.parse import parse_qsl

from finova_bridge.lifecycle import subject
from finova_v1.errors import ApiError,router_not_found
from finova_v1.store import TAIPEI,SAFE_ID_MAX
from ledger_api import reports
from ledger_api.errors import ApiError as ReadError
from ledger_api.params import QueryParams
from ledger_api.service import LedgerService
from ledger_api.money import format_minor

BASE='/api/ledger/portal/'
READS={'report','settings','trash','metadata','accounts','search','export','suggestions','templates','balance-series','account-operations','organization','cards','card-statement','fx','planning','budget','project-detail','reminders','record-extras','receipt-photo','obligations','trash-schedule','notification-drafts'}
PLANNING_ACTION=re.compile(BASE+r'planning/(budget|budget-remove|project|project-budget|project-budget-remove|goal|goal-entry|reminder-settings|rule|rule-confirm|rule-skip)\Z')
CARD_ACTION=re.compile(BASE+r'cards/(refund|preview|import|match|unmatch|ignore|finalize|reopen)\Z')
FX_ACTION=re.compile(BASE+r'fx/(preview|confirm|account)\Z')
ACCOUNTS=re.compile(BASE+r'(accounts/(?:create|update|archive)|opening/(?:preview|confirm)|reconcile/(?:preview|confirm))\Z')
TOOLS=re.compile(BASE+r'(opening-batch/(?:preview|confirm)|accounts/impact)\Z')
CLEANUP=re.compile(BASE+r'account-cleanup/(preview|confirm)\Z')
ORGANIZATION=re.compile(BASE+r'organization/(preview|confirm)\Z')
BULK_EDIT=re.compile(BASE+r'bulk-edit/(preview|confirm)\Z')
TEMPLATES=re.compile(BASE+r'templates/(create|update|delete)\Z')
MANAGE=re.compile(BASE+r'(categories|tags)/(create|update|delete)\Z')
MUTATION=re.compile(BASE+r'transactions/([1-9][0-9]{0,15})/(update|delete|restore)\Z')
RECORD_EXTRAS=re.compile(BASE+r'record-extras/(edit|attachment|remove-attachment)\Z')
OBLIGATIONS=re.compile(BASE+r'obligations/(open|settle|reverse)\Z')
NOTIFICATION_DRAFTS=re.compile(BASE+r'notification-drafts/(dismiss)\Z')
HISTORY=re.compile(BASE+r'transactions/([1-9][0-9]{0,15})/history\Z')
NOTICE='依帳本既有紀錄計算；已知缺漏月份、待分類資料及舊生活費重複收入尚未校正。未匯入或未記錄的收支不在統計內。'


def route(path,method,query):
    for prefix,pattern in (('cards',CARD_ACTION),('fx',FX_ACTION),('planning',PLANNING_ACTION),
                           ('record-extras',RECORD_EXTRAS),('obligations',OBLIGATIONS),
                           ('notification-drafts',NOTIFICATION_DRAFTS)):
        if match:=pattern.fullmatch(path):
            if query:return None
            if method!='POST':raise ApiError('METHOD_NOT_ALLOWED','此操作須明確送出',status=405)
            return ('write',prefix,match[1])
    if path==BASE+'organization/schedule' and not query:
        if method!='POST':raise ApiError('METHOD_NOT_ALLOWED','排程設定須明確送出',status=405)
        return ('write','organization','schedule')
    organization=ORGANIZATION.fullmatch(path)
    if organization and not query:
        if method!='POST':raise ApiError('METHOD_NOT_ALLOWED','帳務整理須明確送出',status=405)
        return ('write','organization',organization[1])
    bulk=BULK_EDIT.fullmatch(path)
    if bulk and not query:
        if method!='POST':raise ApiError('METHOD_NOT_ALLOWED','批次整理須明確送出',status=405)
        return ('write','bulk-edit',bulk[1])
    cleanup=CLEANUP.fullmatch(path)
    if cleanup and not query:
        if method!='POST':raise ApiError('METHOD_NOT_ALLOWED','帳戶整理須明確送出',status=405)
        return ('write','account-cleanup',cleanup[1])
    tools=TOOLS.fullmatch(path)
    if tools and not query:
        if method!='POST':raise ApiError('METHOD_NOT_ALLOWED','帳戶工具須明確送出',status=405)
        return ('write','account-tools',tools[1])
    template=TEMPLATES.fullmatch(path)
    if template and not query:
        if method!='POST':raise ApiError('METHOD_NOT_ALLOWED','範本管理須明確送出',status=405)
        return ('write','templates',template[1])
    accounts=ACCOUNTS.fullmatch(path)
    if accounts and not query:
        if method!='POST': raise ApiError('METHOD_NOT_ALLOWED','此操作須明確送出',status=405)
        return ('write','accounts',accounts[1])
    if path==BASE+'categories/structure' and not query:
        if method!='POST':raise ApiError('METHOD_NOT_ALLOWED','分類調整須明確送出',status=405)
        return ('write','metadata','categories','structure')
    manage=MANAGE.fullmatch(path)
    if path==BASE+'transfers' or manage:
        if query: return None
        if method!='POST': raise ApiError('METHOD_NOT_ALLOWED','此操作須明確送出',status=405)
        return ('write','metadata',manage[1],manage[2]) if manage else ('write','transfer',None)
    hit=MUTATION.fullmatch(path)
    if hit and not query:
        if method!='POST': raise ApiError('METHOD_NOT_ALLOWED','此操作須明確送出',status=405)
        if int(hit[1])>SAFE_ID_MAX: raise router_not_found()
        return ('write',hit[2],int(hit[1]))
    hit=HISTORY.fullmatch(path)
    name=path.removeprefix(BASE) if path.startswith(BASE) else ''
    if name in READS or hit:
        if method!='GET': raise router_not_found()
        if hit and int(hit[1])>SAFE_ID_MAX: raise router_not_found()
        return ('read','history' if hit else name,int(hit[1]) if hit else None)
    return None


def report(c,query,*,now=None):
    core_fields={'from','to','exclude_projects'}
    try:
        pairs=parse_qsl(query,keep_blank_values=True,strict_parsing=True,max_num_fields=4)
        values=dict(pairs)
        if len(values)!=len(pairs) or not {'from','to'}<=values.keys()<=core_fields|{'currency'}:
            raise ValueError()
        a,b=date.fromisoformat(values['from']),date.fromisoformat(values['to'])
        if a.isoformat()!=values['from'] or b.isoformat()!=values['to'] or not 0<=(b-a).days<366:
            raise ValueError()
        currency=values.get('currency','TWD')
        if values.get('exclude_projects','false') not in ('true','false'):
            raise ValueError()
        excluded=values.get('exclude_projects')=='true'
    except (ValueError,TypeError):
        raise ApiError('VALIDATION_ERROR','請選擇有效日期區間及報表條件，最多 366 天') from None
    if c.execute("SELECT 1 FROM transactions t JOIN accounts a ON a.account_key=t.account_key WHERE t.date BETWEEN ? AND ? AND a.bucket<>'investment' AND t.status<>'confirmed' LIMIT 1",(values['from'],values['to'])).fetchone():
        raise ApiError('VALIDATION_ERROR','這段期間有未確認紀錄，請先確認帳本後再計算報表')
    service=LedgerService(c,now=now)
    precisions={str(row['code']):int(row['minor_exponent']) for row in service.meta.currencies}
    if currency not in precisions:
        raise ApiError('VALIDATION_ERROR','請選擇帳本幣別')
    exp=precisions[currency]
    try:
        from urllib.parse import urlencode
        data=reports.range_report(service,QueryParams.parse(urlencode([(key,value) for key,value in pairs if key in core_fields]),tuple(core_fields)))
        granularity='day' if (b-a).days<93 else 'month'
        series=[]
        for label,start,end in reports._periods(a,b,granularity):
            flows=reports._flow_rows(service,start,end,exclude_projects=excluded)
            income,expense=flows.get(currency,(0,0))
            series.append({'date':label.isoformat(),'income':format_minor(income,exp),'expense':format_minor(expense,exp)})
        grouped=reports._category_rows(service,a,b,exclude_projects=excluded,currency=currency)
        categories={item['category_key']:item for item in reports.category_slices(service,grouped,exponent=exp)}
    except ReadError as error:
        raise ApiError(error.code,error.message,details=error.details) from None

    values_sql=reports._expense_condition(excluded,budget_scope=False)
    merchants={name:{'merchant':name,'amount':format_minor(amount,exp),'count':count}
               for name,amount,count in c.execute(f"""SELECT trim(t.merchant),sum(ledger_minor(t.amount_minor,t.amount,t.currency)),count(*)
                   FROM transactions t JOIN accounts a ON a.account_key=t.account_key
                   WHERE t.date BETWEEN ? AND ? AND t.currency=? AND a.bucket<>'investment'
                   AND t.transaction_type IN {reports.EXPENSE_TYPES_SQL}
                   AND t.merchant IS NOT NULL AND trim(t.merchant)<>'' {values_sql}
                   GROUP BY trim(t.merchant)""",(a.isoformat(),b.isoformat(),currency))}
    total=Decimal(data['kpi']['expense'].get(currency,'0'))
    remainder=total-sum((Decimal(item['amount']) for item in categories.values()),Decimal(0))
    if remainder<0:
        raise ApiError('VALIDATION_ERROR','支出分類與總額不一致，請先核對帳本')
    if remainder:
        categories['__unclassified__']={'category_key':'__unclassified__','name':'未分類／待對應',
                                        'amount':format(remainder,'f'),'ratio':0}

    from finova_bridge.card_book import refund_rows
    span=7 if granularity=='month' else 10
    points={item['date'][:span]:item for item in series}
    for row in refund_rows(c,a.isoformat(),b.isoformat()):
        if excluded and row['project_id'] is not None:
            continue
        code=row['currency']
        refund_precision=precisions[code]
        amount=Decimal(format_minor(row['amount_minor'],refund_precision))
        kpi=data['kpi']
        net_expense=Decimal(kpi['expense'].get(code,'0'))-amount
        income=Decimal(kpi['income'].get(code,'0'))
        kpi['expense'][code]=format(net_expense,'f')
        kpi['net'][code]=format(income-net_expense,'f')
        if code=='TWD':kpi['savings_rate']=round(float((income-net_expense)/income),6) if income else None
        if code!=currency:
            continue
        total-=amount
        key=service.meta.main_key(row['category_key']) if row['category_key'] in service.meta.categories else None
        key=key or '__unclassified__'
        item=categories.setdefault(key,{'category_key':key,'name':service.meta.categories[key].name if key in service.meta.categories else '未分類／待對應','amount':'0'})
        item['amount']=format(Decimal(item['amount'])-amount,'f')
        point=points.get(row['date'][:span])
        if point is not None:point['expense']=format(Decimal(point['expense'])-amount,'f')
        if name:=(row['merchant'] or '').strip():
            merchant=merchants.setdefault(name,{'merchant':name,'amount':'0','count':0})
            merchant['amount']=format(Decimal(merchant['amount'])-amount,'f')
            merchant['count']+=1
    for item in categories.values():
        item['ratio']=float(Decimal(item['amount'])/total) if total>0 else 0
    data.update(currency=currency,currency_decimals=precisions,exclude_projects=excluded,
                series=series,granularity=granularity,
                categories=sorted(categories.values(),key=lambda item:(-Decimal(item['amount']),item['category_key'])),
                merchants=sorted(merchants.values(),key=lambda item:(-Decimal(item['amount']),item['merchant']))[:10])
    data['coverage']={'scope':'recorded-non-investment-income-expenses','complete_query':True,
                      'as_of':service.now.isoformat(),'notice':NOTICE,
                      'rules':'收入及支出（含借款利息）。信用卡退款沖減支出。轉帳、繳卡費及其他餘額調整不列入收支。'}
    return data


def read(c,matched,query):
    _,name,tx_id=matched
    if name in ('record-extras','receipt-photo'):
        from finova_bridge import record_extras
        from finance_core.errors import WriteError
        try:
            pairs=parse_qsl(query,keep_blank_values=False,strict_parsing=True,max_num_fields=2)
            values=dict(pairs)
            expected={'id','photo'} if name=='receipt-photo' else {'id'}
            if len(pairs)!=len(values) or values.keys()!=expected or not re.fullmatch('[1-9][0-9]{0,15}',values['id']):
                raise ValueError()
            key=int(values['id'])
            return record_extras.photo(c,key,values['photo']) if name=='receipt-photo' else record_extras.snapshot(c,key)
        except ValueError:raise ApiError('VALIDATION_ERROR','請選擇一筆紀錄') from None
        except WriteError as error:raise ApiError(error.api_code,error.message,details=error.details) from None
    if name=='trash-schedule' and not query:
        from finova_bridge.trash_maintenance import schedule
        return schedule(c)
    if name=='notification-drafts' and not query:
        from finova_bridge.notification_drafts import listing
        from finance_core.errors import WriteError
        try:return listing(c)
        except WriteError as error:raise ApiError(error.api_code,error.message,details=error.details) from None
    if name=='obligations' and not query:
        from finova_bridge.obligations import listing
        return listing(c)
    if name=='project-detail':
        from finova_bridge.planning import project_detail
        from finance_core.errors import WriteError
        try:
            values=parse_qsl(query,keep_blank_values=False,strict_parsing=True,max_num_fields=1)
            if len(values)!=1 or values[0][0]!='id' or len(values[0][1])>100:raise ValueError()
            return project_detail(c,values[0][1],datetime.now(TAIPEI))
        except ValueError:raise ApiError('VALIDATION_ERROR','請選擇專案') from None
        except WriteError as error:raise ApiError(error.api_code,error.message,details=error.details) from None
    if name=='reminders' and not query:
        from finova_bridge.reminders import listing
        from finance_core.errors import WriteError
        try:return listing(c,datetime.now(TAIPEI))
        except WriteError as error:raise ApiError(error.api_code,error.message,details=error.details) from None
    if name=='budget':
        from finova_bridge.planning import budget_snapshot
        from finance_core.errors import WriteError
        try:
            values=parse_qsl(query,keep_blank_values=False,strict_parsing=True,max_num_fields=2)
            if len(values)!=2 or dict(values).keys()!={'month','currency'}:raise ValueError()
            return budget_snapshot(c,**dict(values),now=datetime.now(TAIPEI))
        except ValueError:
            raise ApiError('VALIDATION_ERROR','請選擇預算月份與幣別') from None
        except WriteError as error:
            raise ApiError(error.api_code,error.message,details=error.details) from None
    if name=='card-statement':
        from finova_bridge.card_statements import detail
        from finance_core.errors import WriteError
        try:
            values=parse_qsl(query,keep_blank_values=False,strict_parsing=True,max_num_fields=2)
            if len(values)!=2 or dict(values).keys()!={'account','month'}:
                raise ValueError()
            return detail(c,**dict(values),now=datetime.now(TAIPEI))
        except ValueError:
            raise ApiError('VALIDATION_ERROR','請選擇信用卡與帳單月份') from None
        except WriteError as error:
            raise ApiError(error.api_code,error.message,details=error.details) from None
    if name=='report': return report(c,query)
    if name=='balance-series':
        from finova_bridge.account_tools import series
        from finance_core.errors import WriteError
        try:return series(c,query)
        except WriteError as error:raise ApiError(error.api_code,error.message,details=error.details) from None
    if name=='suggestions':
        from .suggestions import suggestions
        return suggestions(c,query)
    if name in ('search','export'):
        from .search import search
        return search(c,query,export=name=='export')
    if query: raise ApiError('VALIDATION_ERROR','此查詢不接受篩選參數')
    if name=='planning':
        from finova_bridge.planning import listing
        from finance_core.errors import WriteError
        try:return listing(c,datetime.now(TAIPEI))
        except WriteError as error:raise ApiError(error.api_code,error.message,details=error.details) from None
    if name in ('cards','fx'):
        from finova_bridge import card_statements,fx
        from finance_core.errors import WriteError
        try:return (card_statements if name=='cards' else fx).listing(c)
        except WriteError as error:raise ApiError(error.api_code,error.message,details=error.details) from None
    if name=='organization':
        from finova_bridge.organization import listing
        from finance_core.errors import WriteError
        try:return listing(c,datetime.now(TAIPEI))
        except WriteError as error:raise ApiError(error.api_code,error.message,details=error.details) from None
    if name=='account-operations':
        from finova_bridge.account_cleanup import listing
        from finance_core.errors import WriteError
        try:return listing(c)
        except WriteError as error:raise ApiError(error.api_code,error.message,details=error.details) from None
    if name=='templates':
        from finova_bridge.templates import snapshot
        from finance_core.errors import WriteError
        try:return snapshot(c)
        except WriteError as error:raise ApiError(error.api_code,error.message,details=error.details) from None
    if name=='accounts':
        from finova_bridge.account_state import snapshot
        from finance_core.errors import WriteError
        try:return snapshot(c)
        except WriteError as error:raise ApiError(error.api_code,error.message,details=error.details) from None
    if name=='metadata':
        from finance_core.metadata_write import snapshot
        return {'categories':snapshot(c,'categories'),'tags':snapshot(c,'tags')}
    if name=='history':
        subject(c,tx_id,allow_fee=True)
        return {'history':[{'action':r['action'],'actor':r['actor'],'at':r['created_at'],'changed_fields':json.loads(r['changed_fields'] or '[]')} for r in c.execute('SELECT action,actor,created_at,changed_fields FROM transaction_history WHERE transaction_id=? ORDER BY id',(tx_id,))]}
    if name=='settings':
        return {'schema_version':2,'timezone':'Asia/Taipei','currency':'TWD',
                'records':c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0],
                'data_notice':NOTICE,'balances_available':True}
    rows=[]
    for item in c.execute('SELECT id,deleted_at,purge_after FROM transactions_trash ORDER BY deleted_at DESC,id DESC'):
        try: data=subject(c,item['id'],trash=True)
        except ApiError: continue
        if data['transfer_leg']=='in' or data['fee_of_transaction_id'] is not None: continue
        rows.append({'id':item['id'],'merchant':data['merchant'],'amount':str(data['amount']),
                     'currency':data['currency'],'type':data['transaction_type'],'date':data['date'],
                     'deleted_at':item['deleted_at'],'purge_after':item['purge_after']})
    return {'rows':rows,'retention_days':30,'scope':'supported-owner-transactions'}
