"""Owner query snapshots and bounded, complete CSV exports. No write access."""
import base64
import csv
from datetime import date,datetime
from decimal import Decimal
import hashlib
import hmac
import io
import json
import re
import secrets
import time
from urllib.parse import parse_qsl

from finova_v1.errors import ApiError
from finova_v1.store import TAIPEI
from ledger_api.money import exact_minor,format_minor
from ledger_api.service import LedgerService
from ledger_api.serialize import serialize_transaction

SECRET=secrets.token_bytes(32)
MAX_ROWS=20000
MAX_EXPORT=5000
KEYS={'from','to','account','category','tag','type','q','min','max','sort','mode','currency','merchant','project','limit','cursor','snapshot','exclude_projects'}

def fail(message='請檢查查詢條件；期間最多 366 天'):
    raise ApiError('VALIDATION_ERROR',message)

def packed(value):return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def digest(value):return hashlib.sha256(packed(value).encode()).hexdigest()

def token(value):
    body=base64.urlsafe_b64encode(packed(value).encode()).decode().rstrip('=')
    return body+'.'+hmac.new(SECRET,body.encode(),hashlib.sha256).hexdigest()

def decode(value):
    try:
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,700}\.[a-f0-9]{64}',value):raise ValueError()
        body,signature=value.split('.')
        if not hmac.compare_digest(signature,hmac.new(SECRET,body.encode(),hashlib.sha256).hexdigest()):raise ValueError()
        data=json.loads(base64.urlsafe_b64decode(body+'='*(-len(body)%4)))
        if not 0<=time.time()-data['issued']<=900:raise ValueError()
        if type(data['offset']) is not int or not 0<data['offset']<=MAX_ROWS:raise ValueError()
        return data
    except (ValueError,TypeError,KeyError):fail('分頁已失效，請重新查詢')

def query_values(query,export,now):
    try:
        if len(query)>3000:raise ValueError()
        pairs=parse_qsl(query,keep_blank_values=True,strict_parsing=True,max_num_fields=len(KEYS))
        values=dict(pairs)
        if len(values)!=len(pairs) or set(values)-KEYS:raise ValueError()
        if any(not v or any(ord(ch)<32 or ord(ch)==127 for ch in v) for v in values.values()):raise ValueError()
        a,b=date.fromisoformat(values['from']),date.fromisoformat(values['to'])
        if a.isoformat()!=values['from'] or b.isoformat()!=values['to'] or not 0<=(b-a).days<366 or b>now.date():raise ValueError()
        if values.get('mode','owner') not in ('owner','report'):raise ValueError()
        if 'exclude_projects' in values and (values.get('mode')!='report' or values['exclude_projects']!='true'):
            raise ValueError()
        if values.get('sort','newest') not in ('newest','oldest','amount_desc','amount_asc'):raise ValueError()
        limit=values.get('limit','25')
        if not re.fullmatch(r'[1-9][0-9]{0,2}',limit) or int(limit)>100:raise ValueError()
        if export and ('cursor' in values or 'snapshot' not in values):raise ValueError()
        if not export and 'snapshot' in values:raise ValueError()
        if any(len(values.get(k,''))>200 for k in ('account','category','tag','q','merchant','project')):raise ValueError()
        return values,int(limit)
    except (ValueError,TypeError,KeyError):fail()

def safe_cell(value):
    """Text fields cannot become spreadsheet formulae, even after whitespace."""
    value=str(value or '')
    if value.lstrip().startswith(('=','+','-','@')) or any(ch in value for ch in ('\t','\r','\n')):
        return "'"+value
    return value

def search(c,query,*,export=False,now=None):
    from .projection import read_choices,view,SCOPE
    from finova_bridge.card_book import refund_of
    now=now or datetime.now(TAIPEI)
    v,limit=query_values(query,export,now)
    mode=v.get('mode','owner');currency=v.get('currency','TWD')
    service=LedgerService(c,now=now);meta=service.meta
    accounts,categories=read_choices(c)
    tags=[dict(r) for r in c.execute('SELECT tag_id,name FROM tags ORDER BY name,tag_id')]
    projects=dict(c.execute('SELECT project_id,name FROM projects ORDER BY name,project_id'))
    if 'project' in v and v['project'] not in projects:fail('找不到此專案')
    from finova_bridge.account_state import deleted_keys
    hidden=deleted_keys(c)
    eligible_accounts=accounts if mode=='owner' else {k:a for k,a in meta.accounts.items() if a.bucket!='investment' and k not in hidden}
    supported_currencies=[str(r['code']) for r in meta.currencies if mode=='report' or r['code']=='TWD' or any(meta.accounts[key].currency==r['code'] for key in accounts)]
    if currency not in supported_currencies:fail('請選擇此查詢支援的幣別')
    if 'account' in v and v['account'] not in eligible_accounts:fail('帳戶不在此查詢範圍')
    if 'category' in v and v['category'] not in meta.categories and v['category']!='__unclassified__':fail('分類不存在')
    if 'tag' in v and v['tag'] not in {r['tag_id'] for r in tags}:fail('標籤不存在')
    types=('income','expense','transfer','credit_card_payment') if mode=='owner' else ('income','expense','loan_interest_payment')
    if 'type' in v and v['type'] not in types:fail('類型不在此查詢範圍')
    exponent=meta.exponent(currency)
    def bound(key):
        if key not in v:return None
        if not re.fullmatch(r'\d{1,15}(?:\.\d{1,8})?',v[key]):fail('金額須為非負數，且符合幣別小數位數')
        scaled=Decimal(v[key]).scaleb(exponent)
        result=int(scaled)
        if scaled!=result:fail('金額小數位數不符合幣別')
        return result
    low,high=bound('min'),bound('max')
    if low is not None and high is not None and low>high:fail('最低金額不能大於最高金額')
    if mode=='report' and c.execute("SELECT 1 FROM transactions t JOIN accounts a ON a.account_key=t.account_key WHERE t.date BETWEEN ? AND ? AND a.bucket<>'investment' AND t.status<>'confirmed' LIMIT 1",(v['from'],v['to'])).fetchone():fail('這段期間有未確認紀錄，請先確認帳本後再查詢報表明細')
    raw=c.execute("SELECT t.* FROM transactions t JOIN accounts a ON a.account_key=t.account_key WHERE t.date BETWEEN ? AND ? AND t.currency=? AND t.status='confirmed' AND a.bucket<>'investment' ORDER BY t.date DESC,t.timestamp DESC,t.id DESC LIMIT ?",(v['from'],v['to'],currency,MAX_ROWS+1)).fetchall()
    if len(raw)>MAX_ROWS:fail('查詢範圍超過 20,000 筆，請縮短日期區間')
    result=[];excluded=0;income=expense=0
    for row in raw:
        refund=refund_of(c,row)
        kind='expense' if refund is not None else row['transaction_type']
        if v.get('exclude_projects') and row['project_id'] and kind in ('expense','loan_interest_payment'):continue
        if kind not in types or row['account_key'] not in eligible_accounts:continue
        if mode=='owner' and row['category_key'] not in categories and not (row['category_key'] is None and row['transfer_group_id'] and row['transaction_type'] in ('transfer','credit_card_payment')):continue
        if v.get('account') and row['account_key']!=v['account']:continue
        if v.get('project') and row['project_id']!=v['project']:continue
        if v.get('type') and kind!=v['type'] and not (mode=='report' and v['type']=='expense' and kind=='loan_interest_payment'):continue
        main=meta.main_key(row['category_key']) if row['category_key'] in meta.categories else None
        if v.get('category') and not (main is None if v['category']=='__unclassified__' else row['category_key']==v['category'] or main==v['category']):continue
        rowtags=[dict(r) for r in c.execute('SELECT t.tag_id,t.name FROM tags t JOIN transaction_tags x ON x.tag_id=t.tag_id WHERE x.transaction_id=? ORDER BY t.tag_id',(row['id'],))]
        if v.get('tag') and not any(t['tag_id']==v['tag'] for t in rowtags):continue
        if v.get('merchant') and (row['merchant'] or '').strip(' ')!=v['merchant']:continue
        if v.get('q') and v['q'].casefold() not in ((row['merchant'] or '')+'\n'+(row['note'] or '')).casefold():continue
        amount=exact_minor(row['amount_minor'],row['amount'],exponent)
        if amount is None or amount<=0:fail('結果中有無法精確計算的金額，請先核對帳本')
        if low is not None and amount<low or high is not None and amount>high:continue
        try:item=view(row,(c,meta)) if mode=='owner' or refund is not None else serialize_transaction(dict(row,project_name=projects.get(row['project_id'])),meta,tags=rowtags)
        except (ValueError,TypeError,OverflowError):excluded+=1;continue
        result.append((item,amount))
        if kind=='income':income+=amount
        if kind in ('expense','loan_interest_payment'):expense+=-amount if refund is not None else amount
    # The serialized instant is normalized by the shared ledger reader.
    sort=v.get('sort','newest')
    result.sort(key=lambda p:(p[1] if sort.startswith('amount') else p[0]['occurred_at'],p[0]['id']),reverse=sort in ('newest','amount_desc'))
    rows=[item for item,amount in result]
    filters={k:val for k,val in v.items() if k not in ('cursor','snapshot','limit')}
    facets={'accounts':[{'key':k,'name':meta.accounts[k].name} for k in eligible_accounts],
            'categories':[{'key':k,'name':info.name,'parent':info.parent_key} for k,info in meta.categories.items()],
            'tags':tags,'currencies':supported_currencies,
            'projects':[{'key':key,'name':label} for key,label in projects.items()]}
    summary={'count':len(rows),'income':format_minor(income,exponent),'expense':format_minor(expense,exponent),'net':format_minor(income-expense,exponent),'currency':currency,'decimals':exponent}
    snapshot=digest({'rows':rows,'filters':filters,'summary':summary,'facets':facets,'excluded':excluded})
    coverage={'scope':SCOPE if mode=='owner' else 'recorded-non-investment-income-expenses','from':v['from'],'to':v['to'],'account_key':v.get('account'),'snapshot':snapshot,'excluded_invalid':excluded,'complete':excluded==0,'as_of':now.isoformat()}
    if export:
        if v['snapshot']!=snapshot:fail('資料已變更，請重新查詢後再匯出')
        if excluded:fail('結果包含無法列出的紀錄，請先核對帳本再匯出')
        if len(rows)>MAX_EXPORT:fail('CSV 每次最多 5,000 筆，請縮短日期或增加篩選條件')
        output=io.StringIO(newline='');writer=csv.writer(output)
        writer.writerow(['紀錄編號','日期','時間','類型','方向','帳戶','主分類','子分類','名稱','備註','標籤','幣別','金額'])
        for r in rows:
            cat=r['category'] or {};main=cat.get('main') or {};sub=cat.get('sub') or {}
            writer.writerow([r['id'],safe_cell(r['date']),safe_cell(r['occurred_at']),safe_cell(r['type']),safe_cell(r['direction']),safe_cell(r['account']['name']),safe_cell(main.get('name')),safe_cell(sub.get('name')),safe_cell(r['merchant']),safe_cell(r['note']),safe_cell(' / '.join(t['name'] for t in r['tags'])),safe_cell(r['amount']['currency']),r['amount']['amount']])
        return {'csv':'\ufeff'+output.getvalue(),'filename':f"finova-{v['from']}-{v['to']}.csv",'summary':summary,'coverage':coverage}
    offset=0;issued=time.time()
    if 'cursor' in v:
        cursor=decode(v['cursor'])
        if cursor['snapshot']!=snapshot or cursor['limit']!=limit:fail('資料或查詢條件已變更，請重新查詢')
        offset=cursor['offset'];issued=cursor['issued']
    end=offset+limit;more=end<len(rows)
    coverage['has_more']=more
    return {'rows':rows[offset:end],'next_cursor':token({'offset':end,'snapshot':snapshot,'issued':issued,'limit':limit}) if more else None,'coverage':coverage,'summary':summary,'facets':facets}
