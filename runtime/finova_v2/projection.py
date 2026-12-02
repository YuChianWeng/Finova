"""Bounded owner income/expense reads; no balances or complete-ledger totals."""
from finance_core import write
from ledger_api.meta import load_metadata
from ledger_api.serialize import serialize_transaction
from ledger_api.service import LedgerService
from finova_bridge.web_transaction import choices,parse
from finova_v1 import store as old
from finova_v1.history import HistoryReader,capabilities as old_capabilities

SCOPE='supported-twd-owner-transactions'
TRANSFER_TYPES=('transfer','credit_card_payment')

def read_choices(c): return choices(c,readable=True,cards=True)


def view(row,meta):
    c,meta=meta if isinstance(meta,tuple) else (None,meta)
    transfer=row['transaction_type'] in TRANSFER_TYPES
    if (row['transaction_type'] not in ('expense','income',*TRANSFER_TYPES) or row['currency']!='TWD'
            or not 1<=row['id']<=old.SAFE_ID_MAX):
        raise ValueError('unsupported row')
    amount=old.money_minor(row['amount'])
    sign=-1 if row['transaction_type']=='expense' or row['transfer_leg']=='out' else 1
    if amount<=0 or old.money_minor(row['signed_amount'])!=amount*sign:
        raise ValueError('unsupported direction')
    for key in ('merchant','note'):
        if row[key] is not None and not old.visible_text(row[key],2000):
            raise ValueError('unsupported text')
    tags=[];counterpart=None;fee=None
    if c is not None:
        if not transfer and row['account_key'] not in choices(c,readable=True)[0]:raise ValueError('unsupported regular account')
        tags=[dict(r) for r in c.execute('SELECT t.tag_id,t.name FROM tags t JOIN transaction_tags x ON x.tag_id=t.tag_id WHERE x.transaction_id=? ORDER BY t.tag_id',(row['id'],))]
    if transfer:
        if c is None or not row['transfer_group_id']: raise ValueError('unpaired legacy transfer')
        legs=c.execute('SELECT * FROM transactions WHERE transfer_group_id=? ORDER BY id',(row['transfer_group_id'],)).fetchall()
        if len(legs)!=2 or {r['transfer_leg'] for r in legs}!={'out','in'}:raise ValueError('invalid transfer')
        accounts,_=read_choices(c)
        if any(r['account_key'] not in accounts or r['status']!='confirmed' or r['currency']!='TWD' or r['transaction_type']!=row['transaction_type'] for r in legs):raise ValueError('unsupported transfer')
        counterpart=next(r for r in legs if r['id']!=row['id'])
        out=next(r for r in legs if r['transfer_leg']=='out')
        fees=c.execute('SELECT * FROM transactions WHERE fee_of_transaction_id=?',(out['id'],)).fetchall()
        if len(fees)>1:raise ValueError('ambiguous fee')
        fee=fees[0] if fees else None
    result=serialize_transaction(row,meta,tags=tags,counterpart=counterpart,fee=fee)
    if fee is not None:
        result['transfer']['fee_id']=fee['id']
        result['transfer']['fee_category_key']=fee['category_key']
    result['linked_fee']=row['fee_of_transaction_id'] is not None
    if row['source']=='finova-pwa': result['source']='web'
    return result


class Projection:
    from .portal import route as portal_route,read as portal_read
    portal_route=staticmethod(portal_route)
    portal_read=staticmethod(portal_read)
    parse=staticmethod(parse)

    def __init__(self):
        self.history=HistoryReader(choices=read_choices,view=view,scope=SCOPE,
                                   types=('expense','income',*TRANSFER_TYPES),context=lambda c:(c,load_metadata(c)),uncategorized_types=TRANSFER_TYPES)

    @staticmethod
    def capabilities():
        data=old_capabilities()
        data['schema_version']=2
        data['features'].update(income_create=True,bank_expense_create=True,stored_value_expense_create=True,transaction_update=True,transaction_delete=True,transaction_restore=True,reports=True,portal_home=True,portal_settings=True,transfer_create=True,credit_card=True,categories_write=True,tags_write=True,transaction_tags=True,transfer_fee=True)
        data['history']['scope']=SCOPE
        data['features'].update(accounts_write=True,account_balance=True,opening_write=True,reconcile_write=True,advanced_search=True,csv_export=True,merchant_suggestions=True,templates_write=True,account_tools=True,account_cleanup=True,bulk_edit=True)
        data['write_scope']={'types':['expense','income',*TRANSFER_TYPES],'account_groups':['cash','bank','stored_value','credit_card'],'currencies':['TWD']}
        return data

    @staticmethod
    def catalog(c):
        accounts,categories=choices(c,cards=True)
        data=LedgerService(c).catalog()
        data['currencies']=[cur for cur in data['currencies'] if cur['code']=='TWD']
        data['accounts']=[a for a in data['accounts'] if a['account_key'] in accounts]
        for cat in data['categories']:
            cat['icon']=cat['icon'] or old.CATEGORIES.get(cat['category_key'],'in' if cat['kind']=='income' else 'dots')
            cat['children']=[kid for kid in cat['children'] if kid['category_key'] in categories]
            for child in cat['children']:
                child['icon']=child['icon'] or cat['icon']
        data['categories']=[cat for cat in data['categories'] if cat['category_key'] in categories]
        data['projects_active']=[]
        for field in ('expense_categories','income_categories'):
            data['frequent'][field]=[key for key in data['frequent'][field] if key in categories]
        data['frequent']['accounts']=[key for key in data['frequent']['accounts'] if key in accounts]
        return data

    @staticmethod
    def _rows(c, row_id=None,expense_only=False):
        accounts,categories=read_choices(c)
        if not accounts or not categories: return []
        marks=lambda v:','.join('?' for _ in v)
        types="('expense')" if expense_only else "('expense','income','transfer','credit_card_payment')"
        query=f"""SELECT * FROM transactions WHERE transaction_type IN {types}
            AND status='confirmed' AND currency='TWD' AND account_key IN ({marks(accounts)})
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
