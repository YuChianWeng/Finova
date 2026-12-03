"""Classification grouping updates keep transactions on their stable key."""
from contextlib import nullcontext

import pytest

from backend.tests.test_daily_batch import catbody, key, meta
from backend.tests.test_legacy_bridge import frozen, templates
from backend.tests.test_owner_v2 import create, ledger
from finance_core.metadata_write import snapshot
from finova_v1.errors import ApiError
from finova_v2.portal import route


def category(ledger, name, *, parent=None, kind='expense'):
    item=dict(catbody(),name=name,parent_key=parent,kind=kind)
    meta(ledger,'categories','create',item)
    return item['id']


def request(ledger, item, parent, order):
    with ledger.reading() as c:
        saved=next(row for row in snapshot(c,'categories') if row['id']==item)
    return {'id':item,'parent_key':parent,'sort_order':order,'expected_revision':saved['revision'],'idempotency_key':key()}


def change(ledger,payload):
    endpoint=route('/api/ledger/portal/categories/structure','POST','')
    return ledger.mutate(endpoint,payload,lambda:None,nullcontext)


def test_category_can_move_promote_and_reorder_without_remapping_history(ledger):
    old=category(ledger,'合成原主分類')
    new=category(ledger,'合成目標主分類')
    child=category(ledger,'合成子分類',parent=old)
    tx=create(ledger,idempotency_key=key(),category_key=child)['transaction']['id']
    payload=request(ledger,child,new,-10)
    assert change(ledger,payload)['status']=='updated'
    assert change(ledger,payload)['status']=='duplicate'
    with ledger.reading() as c:
        before=frozen(c)
        assert tuple(c.execute('SELECT parent_category,sort_order FROM categories WHERE category_key=?',(child,)).fetchone())==(new,-10)
        assert tuple(c.execute('SELECT category_key,version FROM transactions WHERE id=?',(tx,)).fetchone())==(child,1)
    with pytest.raises(ApiError) as error:change(ledger,dict(payload,idempotency_key=key(),sort_order=5))
    assert error.value.code=='VERSION_CONFLICT'
    with ledger.reading() as c:assert frozen(c)==before
    assert change(ledger,request(ledger,child,None,12))['status']=='updated'
    assert change(ledger,request(ledger,old,None,-5))['status']=='updated'


@pytest.mark.parametrize('kind',['self','has_child','wrong_kind','duplicate','too_deep'])
def test_category_structure_rejects_invalid_trees(ledger,kind):
    root=category(ledger,'合成主分類')
    other=category(ledger,'合成另一主分類')
    child=category(ledger,'合成子分類',parent=root)
    if kind=='self': item,target=child,child
    elif kind=='has_child': item,target=root,other
    elif kind=='wrong_kind': item,target=child,category(ledger,'合成收入',kind='income')
    elif kind=='duplicate':
        category(ledger,'合成子分類',parent=other)
        item,target=child,other
    else: item,target=other,child
    payload=request(ledger,item,target,1)
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError):change(ledger,payload)
    with ledger.reading() as c:assert frozen(c)==before
