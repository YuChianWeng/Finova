"""Bounded name suggestions; active owner-supported regular entries only."""
import re
from urllib.parse import parse_qsl
from finova_v1.errors import ApiError
from finova_v1.store import visible_text
from finova_bridge.web_transaction import choices

def suggestions(c,query):
    from .projection import view
    from ledger_api.meta import load_metadata
    try:
        if len(query)>1400:raise ValueError()
        pairs=parse_qsl(query,keep_blank_values=True,strict_parsing=True,max_num_fields=3);q=dict(pairs)
        if len(pairs)!=len(q) or set(q)!={'q','type','limit'} or not visible_text(q['q'],120) or not q['q'].strip() or q['type'] not in ('expense','income') or not re.fullmatch(r'[1-9]|10',q['limit']):raise ValueError()
    except (ValueError,TypeError):raise ApiError('VALIDATION_ERROR','請輸入有效名稱與收入／支出類型') from None
    accounts,categories=choices(c)
    if not accounts or not categories:return {'rows':[]}
    marks=lambda x:','.join('?' for _ in x)
    rows=c.execute(f"SELECT * FROM transactions WHERE status='confirmed' AND currency='TWD' AND transaction_type=? AND account_key IN ({marks(accounts)}) AND category_key IN ({marks(categories)}) AND fee_of_transaction_id IS NULL AND merchant IS NOT NULL ORDER BY julianday(timestamp) DESC,id DESC LIMIT 20001",(q['type'],*accounts,*categories)).fetchall()
    if len(rows)>20000:raise ApiError('VALIDATION_ERROR','名稱建議暫時超出查詢範圍，請手動輸入名稱')
    meta=load_metadata(c);found={};needle=q['q'].strip().casefold()
    for row in rows:
        merchant=row['merchant']
        if not visible_text(merchant,120) or needle not in merchant.casefold():continue
        try:item=view(row,(c,meta))
        except (ValueError,TypeError,OverflowError):continue
        category=meta.categories.get(row['category_key'])
        if not category or category.kind!=q['type']:continue
        if merchant not in found:found[merchant]={'merchant':merchant,'use_count':0,'last_category_key':row['category_key'],'last_account_key':row['account_key']}
        found[merchant]['use_count']+=1
    # Stable tie order is the most recent first occurrence in the SQL result.
    return {'rows':sorted(found.values(),key=lambda r:-r['use_count'])[:int(q['limit'])]}
