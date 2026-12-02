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

BASE='/api/ledger/portal/'
READS={'report','settings','trash','metadata','accounts','search','export','suggestions','templates','balance-series','account-operations'}
ACCOUNTS=re.compile(BASE+r'(accounts/(?:create|update)|opening/(?:preview|confirm)|reconcile/(?:preview|confirm))\Z')
TOOLS=re.compile(BASE+r'(opening-batch/(?:preview|confirm)|accounts/impact)\Z')
CLEANUP=re.compile(BASE+r'account-cleanup/(preview|confirm)\Z')
BULK_EDIT=re.compile(BASE+r'bulk-edit/(preview|confirm)\Z')
TEMPLATES=re.compile(BASE+r'templates/(create|update|delete)\Z')
MANAGE=re.compile(BASE+r'(categories|tags)/(create|update|delete)\Z')
MUTATION=re.compile(BASE+r'transactions/([1-9][0-9]{0,15})/(update|delete|restore)\Z')
HISTORY=re.compile(BASE+r'transactions/([1-9][0-9]{0,15})/history\Z')
NOTICE='依帳本既有紀錄計算；已知缺漏月份、待分類資料及舊生活費重複收入尚未校正。未匯入或未記錄的收支不在統計內。'


def route(path,method,query):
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
    try:
        pairs=parse_qsl(query,keep_blank_values=True,strict_parsing=True,max_num_fields=3)
        if len(pairs)!=2 or {k for k,v in pairs}!={'from','to'}: raise ValueError()
        values=dict(pairs)
        a,b=date.fromisoformat(values['from']),date.fromisoformat(values['to'])
        if a.isoformat()!=values['from'] or b.isoformat()!=values['to'] or not 0<=(b-a).days<366:
            raise ValueError()
    except (ValueError,TypeError):
        raise ApiError('VALIDATION_ERROR','請選擇有效日期區間，最多 366 天') from None
    if c.execute("SELECT COUNT(*) FROM transactions t JOIN accounts a ON a.account_key=t.account_key WHERE t.date BETWEEN ? AND ? AND a.bucket<>'investment' AND t.status<>'confirmed'",(values['from'],values['to'])).fetchone()[0]:
        raise ApiError('VALIDATION_ERROR','這段期間有未確認紀錄，請先確認帳本後再計算報表')
    s=LedgerService(c,now=now)
    try:
        data=reports.range_report(s,QueryParams.parse(query,("from","to")))
        granularity='day' if (b-a).days<93 else 'month'
        data['series']=reports._series(s,reports._periods(a,b,granularity),exclude_projects=False)
        data['granularity']=granularity
        data['categories']=reports._slices(s,a,b,exclude_projects=False)
        data['merchants']=reports._merchant_ranks(s,a,b,limit=10,exclude_projects=False)
    except ReadError as error:
        raise ApiError(error.code,error.message,details=error.details) from None
    # The core groups known category trees. Keep unmatched legacy expenses
    # visible as a presentation bucket, without inventing a category mapping.
    total=Decimal(data['kpi']['expense'].get('TWD','0'))
    grouped=sum((Decimal(item['amount']) for item in data['categories']),Decimal(0))
    remainder=total-grouped
    if remainder<0: raise ApiError('VALIDATION_ERROR','支出分類與總額不一致，請先核對帳本')
    if remainder:
        data['categories'].append({'category_key':'__unclassified__','name':'未分類／待對應',
                                   'amount':format(remainder,'f'),'ratio':0})
    for item in data['categories']:
        item['ratio']=float(Decimal(item['amount'])/total) if total else 0
    data['currency_decimals']={str(row['code']):int(row['minor_exponent']) for row in s.meta.currencies}
    data['coverage']={'scope' :'recorded-non-investment-income-expenses','complete_query':True,
                      'as_of':s.now.isoformat(),'notice':NOTICE,
                      'rules':'收入及支出（含借款利息）；排除投資帳戶、轉帳、繳卡費、借款本金與餘額調整。分類與趨勢為 TWD，其他幣別收支分開列示。'}
    return data


def read(c,matched,query):
    _,name,tx_id=matched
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
    return {'rows':rows,'retention_days':30,'scope':'supported-twd-owner-transactions'}
