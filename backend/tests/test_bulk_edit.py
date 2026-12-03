"""Bulk category and tag operations must match the authorized preview."""
from contextlib import nullcontext

import pytest

from backend.tests.test_daily_batch import catbody, key, meta, tagbody, tx
from backend.tests.test_legacy_bridge import frozen, templates
from backend.tests.test_owner_v2 import create, ledger
from backend.tests.test_portal_batch import mutation
from finova_v1.errors import ApiError
from finova_v2.portal import route


def call(store, action, payload, gate=lambda:None):
    path='/api/ledger/portal/bulk-edit/'+action
    return store.mutate(route(path,'POST',''),payload,gate,nullcontext)


def prepared(store, action, value, ids):
    body={'action':action,'value':value,'ids':ids}
    preview=call(store,'preview',body)
    return preview,dict(body,expected_preview=preview['proof'],idempotency_key=key())


def test_bulk_category_preserves_amounts_and_versions_only_effective_rows(ledger):
    category=dict(catbody(),name='合成｜批次分類');meta(ledger,'categories','create',category)
    original=create(ledger,idempotency_key=key(),amount='17.25')['transaction']['id']
    already=create(ledger,idempotency_key=key(),amount='14',category_key=category['id'])['transaction']['id']
    with ledger.reading() as c:before=frozen(c)
    preview,request=prepared(ledger,'category',category['id'],[original,already])
    assert preview['affected']==1 and [row['changes'] for row in preview['rows']]==[True,False]
    with ledger.reading() as c:assert frozen(c)==before
    assert call(ledger,'confirm',request)=={'status':'updated','ids':[original]}
    assert call(ledger,'confirm',request)=={'status':'duplicate','ids':[original]}
    with ledger.reading() as c:
        assert [tuple(row) for row in c.execute('SELECT id,amount_minor,category_key,version FROM transactions ORDER BY id')]==[
            (original,1725,category['id'],2),(already,1400,category['id'],1),
        ]
        assert c.execute("SELECT COUNT(*) FROM raw_events WHERE idempotency_key LIKE 'bulk-edit:%'").fetchone()[0]==1


def test_bulk_add_and_remove_tag_keep_unrelated_tags(ledger):
    kept,selected=tagbody(),dict(tagbody(),name='合成｜批次標籤')
    for tag in (kept,selected):meta(ledger,'tags','create',tag)
    ids=[create(ledger,idempotency_key=key(),tag_ids=tags)['transaction']['id'] for tags in ([kept['id']],[selected['id']])]
    preview,request=prepared(ledger,'add-tag',selected['id'],ids)
    assert preview['affected']==1
    call(ledger,'confirm',request)
    preview,request=prepared(ledger,'remove-tag',selected['id'],ids)
    assert preview['affected']==2
    call(ledger,'confirm',request)
    with ledger.reading() as c:
        assert [tuple(r) for r in c.execute('SELECT transaction_id,tag_id FROM transaction_tags')]==[(ids[0],kept['id'])]
        assert [r['version'] for r in c.execute('SELECT version FROM transactions ORDER BY id')]==[3,2]


@pytest.mark.parametrize('change',['transaction','gate','wrong_kind','fee'])
def test_bulk_conflict_and_gates_never_partially_edit_selected_rows(ledger,change):
    category=dict(catbody(),name='合成｜作為目標');meta(ledger,'categories','create',category)
    ids=[create(ledger,idempotency_key=key())['transaction']['id'] for _ in range(2)]
    if change=='wrong_kind':
        ids.append(create(ledger,idempotency_key=key(),type='income',category_key='income')['transaction']['id'])
    if change=='fee':
        ids.append(tx(ledger,fee={'amount':'1','category_key':'food'})['fee_id'])
    if change in ('wrong_kind','fee'):
        with ledger.reading() as c:before=frozen(c)
        with pytest.raises(ApiError):prepared(ledger,'category',category['id'],ids)
    else:
        _,request=prepared(ledger,'category',category['id'],ids)
        if change=='transaction':
            mutation(ledger,ids[1],'update',{'expected_version':1,'patch':{'note':'合成｜後改'}})
        with ledger.reading() as c:before=frozen(c)
        checks=[]
        def gate():
            checks.append(1)
            if change=='gate' and len(checks)>=4:raise ApiError('WRITE_DISABLED','暫停寫入',status=405)
        with pytest.raises(ApiError) as stopped:call(ledger,'confirm',request,gate)
        assert stopped.value.code==('WRITE_DISABLED' if change=='gate' else 'VERSION_CONFLICT')
    with ledger.reading() as c:assert frozen(c)==before


def test_bulk_owner_routes_do_not_accept_get_or_query():
    path='/api/ledger/portal/bulk-edit/preview'
    assert route(path,'POST','')==('write','bulk-edit','preview')
    assert route(path,'POST','extra=1') is None
    with pytest.raises(ApiError) as stopped:route(path,'GET','')
    assert stopped.value.status==405


def test_bulk_move_preserves_ids_amounts_and_rolls_back_stale_preview(ledger):
    from backend.tests.test_accounts_batch import act, new
    target=new(name='合成｜搬移目標')
    act(ledger,'accounts/create',target)
    first=create(ledger,idempotency_key=key(),amount='1.25')['transaction']['id']
    second=create(ledger,idempotency_key=key(),amount='3.75',account_key=target['id'])['transaction']['id']
    preview,payload=prepared(ledger,'move',target['id'],[first,second])
    assert preview['affected']==1 and preview['totals']=={'income':'0','expense':'1.25'}
    assert [row['changes'] for row in preview['rows']]==[True,False]
    mutation(ledger,first,'update',{'expected_version':1,'patch':{'note':'合成｜舊預覽'}})
    with pytest.raises(ApiError) as error:call(ledger,'confirm',payload)
    assert error.value.code=='VERSION_CONFLICT'
    _,new_payload=prepared(ledger,'move',target['id'],[first,second])
    assert call(ledger,'confirm',new_payload)=={'status':'updated','ids':[first]}
    assert call(ledger,'confirm',new_payload)=={'status':'duplicate','ids':[first]}
    with ledger.reading() as c:
        assert [tuple(row) for row in c.execute('SELECT id,account_key,amount_minor,version FROM transactions ORDER BY id')]==[
            (first,target['id'],125,3),(second,target['id'],375,1),
        ]


def test_bulk_delete_then_restore_preserves_original_rows_and_tags(ledger):
    tag=tagbody();meta(ledger,'tags','create',tag)
    first=create(ledger,idempotency_key=key(),amount='3.25',tag_ids=[tag['id']])['transaction']['id']
    second=create(ledger,idempotency_key=key(),type='income',category_key='income',amount='2.50')['transaction']['id']
    third=create(ledger,idempotency_key=key())['transaction']['id']
    ids=[first,second]
    preview,payload=prepared(ledger,'delete','',ids)
    assert preview['totals']=={'income':'2.5','expense':'3.25'}
    assert call(ledger,'confirm',payload)=={'status':'updated','ids':ids}
    assert call(ledger,'confirm',payload)=={'status':'duplicate','ids':ids}
    with ledger.reading() as c:
        assert {r['id'] for r in c.execute('SELECT id FROM transactions')}=={third}
        assert {r['id'] for r in c.execute('SELECT id FROM transactions_trash')}==set(ids)
    _,undo=prepared(ledger,'restore','',ids)
    assert call(ledger,'confirm',undo)=={'status':'updated','ids':ids}
    assert call(ledger,'confirm',undo)=={'status':'duplicate','ids':ids}
    assert call(ledger,'confirm',payload)['status']=='duplicate'
    with ledger.reading() as c:
        assert [tuple(r) for r in c.execute('SELECT id,version FROM transactions ORDER BY id')]==[(first,2),(second,2),(third,1)]
        assert c.execute('SELECT tag_id FROM transaction_tags WHERE transaction_id=?',(first,)).fetchone()[0]==tag['id']
        assert c.execute('SELECT COUNT(*) FROM transactions_trash').fetchone()[0]==0


@pytest.mark.parametrize('action',['move','delete','restore'])
def test_bulk_financial_refuses_accounts_with_reconciliation_evidence(ledger,action):
    from contextlib import closing
    import sqlite3
    record=create(ledger,idempotency_key=key())['transaction']['id']
    if action=='restore':
        _,payload=prepared(ledger,'delete','',[record])
        call(ledger,'confirm',payload)
    account='Bank' if action=='move' else 'Wallet'
    with closing(sqlite3.connect(ledger.path)) as c, c:
        c.execute("""INSERT INTO balance_snapshots(snapshot_date,snapshot_time,account_key,balance,currency,source,created_at,updated_at)
                      VALUES('2026-11-30','12:00:00',?,100,'TWD','web','x','x')""",(account,))
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError) as error:prepared(ledger,action,account if action=='move' else '',[record])
    assert '快照' in error.value.message
    with ledger.reading() as c:assert frozen(c)==before


def test_bulk_restore_excludes_account_scoped_trash_and_expired_rows(ledger):
    from backend.tests.test_account_cleanup import call as cleanup, draft, req
    from backend.tests.test_accounts_batch import act, new
    from contextlib import closing
    import sqlite3
    account=new(name='合成｜待整理帳戶');act(ledger,'accounts/create',account)
    grouped=create(ledger,idempotency_key=key(),account_key=account['id'])['transaction']['id']
    plain=create(ledger,idempotency_key=key())['transaction']['id']
    cleanup(ledger,'confirm',req(ledger,draft(account['id'],kind='delete-linked')))
    mutation(ledger,plain,'delete',{'expected_version':1})
    with pytest.raises(ApiError) as error:prepared(ledger,'restore','',[plain,grouped])
    assert '帳戶整理' in error.value.message
    with closing(sqlite3.connect(ledger.path)) as c, c:
        c.execute('UPDATE transactions_trash SET purge_after=? WHERE id=?',('2026-01-01T00:00:00+08:00',plain))
    with pytest.raises(ApiError) as error:prepared(ledger,'restore','',[plain])
    assert '期限' in error.value.message


def test_bulk_financial_gate_rolls_back_delete_before_commit(ledger):
    ids=[create(ledger,idempotency_key=key())['transaction']['id'] for _ in range(2)]
    _,payload=prepared(ledger,'delete','',ids)
    with ledger.reading() as c:before=frozen(c)
    checks=[]
    def gate():
        checks.append(1)
        if len(checks)>=4:raise ApiError('WRITE_DISABLED','暫停寫入',status=405)
    with pytest.raises(ApiError) as stopped:call(ledger,'confirm',payload,gate)
    assert stopped.value.code=='WRITE_DISABLED'
    with ledger.reading() as c:assert frozen(c)==before
