"""Bounded owner income/expense reads; no balances or complete-ledger totals."""
from finance_core import write
from ledger_api.meta import load_metadata
from ledger_api.serialize import serialize_transaction
from ledger_api.service import LedgerService
from ledger_api.money import exact_minor
from finova_bridge.card_book import refund_of
from finova_bridge.web_transaction import choices,parse
from finova_v1 import store as old
from finova_v1.history import HistoryReader,capabilities as old_capabilities

SCOPE='supported-owner-transactions'
TRANSFER_TYPES=('transfer','credit_card_payment')

def read_choices(c): return choices(c,readable=True,cards=True,foreign=True)


def view(row,meta):
    c,meta=meta if isinstance(meta,tuple) else (None,meta)
    transfer=row['transaction_type'] in TRANSFER_TYPES
    refund=refund_of(c,row) if c is not None else None
    if (row['transaction_type'] not in ('expense','income',*TRANSFER_TYPES) and refund is None
            or not 1<=row['id']<=old.SAFE_ID_MAX):
        raise ValueError('unsupported row')
    exponent=meta.exponent(row['currency'])
    amount=exact_minor(row['amount_minor'],row['amount'],exponent)
    sign=-1 if row['transaction_type']=='expense' or row['transfer_leg']=='out' else 1
    if amount is None or amount<=0 or exact_minor(row['signed_amount_minor'],row['signed_amount'],exponent)!=amount*sign:
        raise ValueError('unsupported direction')
    for key in ('merchant','note'):
        if row[key] is not None and not old.visible_text(row[key],2000):
            raise ValueError('unsupported text')
    tags=[];counterpart=None;fee=None
    obligation=None
    if c is not None:
        if not transfer:
            account=meta.accounts.get(row['account_key'])
            if not account or account.currency!=row['currency'] or row['account_key'] not in choices(
                    c,readable=True,cards=refund is not None or row['transaction_type']=='expense',foreign=True)[0]:
                raise ValueError('unsupported regular account')
        tags=[dict(r) for r in c.execute('SELECT t.tag_id,t.name FROM tags t JOIN transaction_tags x ON x.tag_id=t.tag_id WHERE x.transaction_id=? ORDER BY t.tag_id',(row['id'],))]
        if row['project_id'] is not None:
            name=c.execute('SELECT name FROM projects WHERE project_id=?',(row['project_id'],)).fetchone()
            if name is not None:row=dict(row,project_name=name[0])
    if transfer:
        if c is None or not row['transfer_group_id']: raise ValueError('unpaired legacy transfer')
        legs=c.execute('SELECT * FROM transactions WHERE transfer_group_id=? ORDER BY id',(row['transfer_group_id'],)).fetchall()
        if len(legs)!=2 or {r['transfer_leg'] for r in legs}!={'out','in'}:raise ValueError('invalid transfer')
        accounts,_=read_choices(c)
        from finova_bridge.obligations import posting
        obligation=posting(c,row)
        if any((r['account_key'] not in accounts and not (obligation and r['account_key']=='webdue:'+obligation))
               or r['status']!='confirmed' or r['transaction_type']!=row['transaction_type'] for r in legs):
            raise ValueError('unsupported transfer')
        counterpart=next(r for r in legs if r['id']!=row['id'])
        out=next(r for r in legs if r['transfer_leg']=='out')
        fees=c.execute('SELECT * FROM transactions WHERE fee_of_transaction_id=?',(out['id'],)).fetchall()
        if len(fees)>1:raise ValueError('ambiguous fee')
        fee=fees[0] if fees else None
    result=serialize_transaction(row,meta,tags=tags,counterpart=counterpart,fee=fee)
    if fee is not None:
        result['transfer']['fee_id']=fee['id']
        result['transfer']['fee_category_key']=fee['category_key']
    if obligation is not None:
        result['obligation_id']=obligation
    elif transfer and (row['currency']!='TWD' or counterpart['currency']!='TWD'):
        active,_=choices(c,cards=True,foreign=True)
        result['transfer_accounts_archived']=any(leg['account_key'] not in active for leg in legs)
    result['linked_fee']=row['fee_of_transaction_id'] is not None
    if refund is not None:
        result['card_refund_of']=refund
    if row['source']=='finova-pwa': result['source']='web'
    return result


SUBCATEGORY_ICONS={
    '早餐':'sunrise','午餐':'sun','晚餐':'moon','點心':'cake','飲料':'cup','水果':'apple',
    '捷運公車':'metro','高鐵台鐵':'train','計程車':'car','加油停車':'fuel',
    '日用品':'basket','衣物鞋包':'shirt','3C 電子':'phone','運動用品':'dumbbell','食材':'carrot',
    '運動健身':'run','遊戲':'gamepad','旅遊':'plane','社團活動':'users',
    '電信網路':'wifi','AI 工具':'spark','影音':'film','學習':'grad',
    '看診':'stetho','藥品':'pill','洗衣':'washer','剪髮':'scissors',
}
SPARE_ICONS=('star','target','ticket','camera','bell','house','home','card','wallet','receipt','tag','clock','cal')


def subcategory_icons(categories):
    """Give each subcategory its own icon; fall back to its main icon only when none is left."""
    used={cat['icon'] for cat in categories}|{
        kid['icon'] for cat in categories for kid in cat['children'] if kid['icon']}
    for cat in categories:
        for kid in cat['children']:
            if kid['icon']:
                continue
            icon=SUBCATEGORY_ICONS.get(kid['name'].strip())
            if icon is None or icon in used:
                icon=next((name for name in SPARE_ICONS if name not in used),None)
            kid['icon']=icon or cat['icon']
            used.add(kid['icon'])


class Projection:
    from .portal import route as portal_route,read as portal_read
    portal_route=staticmethod(portal_route)
    portal_read=staticmethod(portal_read)
    parse=staticmethod(parse)

    def __init__(self):
        self.history=HistoryReader(choices=read_choices,view=view,scope=SCOPE,
                                   types=('expense','income',*TRANSFER_TYPES),context=lambda c:(c,load_metadata(c)),uncategorized_types=TRANSFER_TYPES,currency=None)

    @staticmethod
    def capabilities():
        data=old_capabilities()
        data['schema_version']=2
        data['features'].update(income_create=True,bank_expense_create=True,stored_value_expense_create=True,transaction_update=True,transaction_delete=True,transaction_restore=True,reports=True,portal_home=True,portal_settings=True,transfer_create=True,credit_card=True,categories_write=True,tags_write=True,transaction_tags=True,transfer_fee=True)
        data['history']['scope']=SCOPE
        data['features'].update(accounts_write=True,account_balance=True,opening_write=True,reconcile_write=True,advanced_search=True,csv_export=True,merchant_suggestions=True,templates_write=True,account_tools=True,account_cleanup=True,bulk_edit=True,bulk_financial=True,category_structure=True,organization=True)
        data['features'].update(card_statements=True,fx_transfer=True)
        data['features'].update(planning=True,foreign_cashflow=True,report_currency=True,record_extras=True,obligations=True,notification_drafts=True)
        data['write_scope']={'types':['expense','income',*TRANSFER_TYPES],'account_groups':['cash','bank','stored_value','credit_card'],
                             'currencies':['TWD'],'account_currency':True}
        return data

    @staticmethod
    def catalog(c):
        accounts,categories=choices(c,cards=True,foreign=True)
        data=LedgerService(c).catalog()
        data['accounts']=[a for a in data['accounts'] if a['account_key'] in accounts]
        for cat in data['categories']:
            cat['icon']=cat['icon'] or old.CATEGORIES.get(cat['category_key'],'in' if cat['kind']=='income' else 'dots')
            cat['children']=[kid for kid in cat['children'] if kid['category_key'] in categories]
        subcategory_icons(data['categories'])
        data['categories']=[cat for cat in data['categories'] if cat['category_key'] in categories]
        for field in ('expense_categories','income_categories'):
            data['frequent'][field]=[key for key in data['frequent'][field] if key in categories]
        for kind in ('expense','income'):
            latest=c.execute("""SELECT category_key,account_key FROM transactions WHERE transaction_type=?
                                AND status='confirmed' AND fee_of_transaction_id IS NULL
                                AND date<=date('now','+8 hours') ORDER BY date DESC,timestamp DESC,id DESC LIMIT 400""",(kind,))
            data['frequent']['recent_'+kind+'_categories']=list(dict.fromkeys(
                cat for cat,acc in latest if cat in categories and acc in accounts))[:5]
        data['frequent']['accounts']=[key for key in data['frequent']['accounts'] if key in accounts]
        return data

    @staticmethod
    def _rows(c, row_id=None,expense_only=False):
        accounts,categories=read_choices(c)
        if not accounts: return []
        marks=lambda v:','.join('?' for _ in v) or 'NULL'
        types="transaction_type='expense' AND currency='TWD'" if expense_only else """(transaction_type IN ('expense','income','transfer','credit_card_payment') OR (transaction_type='adjustment' AND raw_event_id IN (SELECT id FROM raw_events WHERE event_type='finance_card_refund')))"""
        query=f"""SELECT * FROM transactions WHERE {types}
            AND status='confirmed' AND account_key IN ({marks(accounts)})
            AND (category_key IN ({marks(categories)}) OR (category_key IS NULL AND transfer_group_id IS NOT NULL AND transaction_type IN ('transfer','credit_card_payment')))"""
        values=[*accounts,*categories]
        if row_id is not None:
            query+=' AND id=?'
            values.append(row_id)
        query+=' ORDER BY julianday(timestamp) DESC,id DESC LIMIT 250'
        meta=load_metadata(c)
        result=[]
        for row in c.execute(query,values):
            try: result.append(view(row,(c,meta)))
            except (ValueError,TypeError,OverflowError): continue
            if len(result)==old.RECENT_LIMIT: break
        return result

    @classmethod
    def recent(cls,c,query=''):
        rows=cls._rows(c,expense_only=bool(query))
        return {'rows':rows,'next_cursor':None,'summary':{'count':len(rows),'income':{},'expense':{},'net':{}}}

    @classmethod
    def detail(cls,c,row_id):
        rows=cls._rows(c,row_id)
        if not rows: raise old.router_not_found()
        return rows[0]
