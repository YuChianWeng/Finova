"""Owner organization across account references, categories and transaction audit."""
from contextlib import closing, nullcontext
import json
import sqlite3

import pytest

from backend.tests.test_account_cleanup import call as cleanup, draft, operations, pair, req, restore
from backend.tests.test_bulk_edit import call as bulk, prepared
from backend.tests.test_category_structure import category
from backend.tests.test_daily_batch import key, meta, tagbody
from backend.tests.test_efficiency_batch import body as template_body, command as template_command, listing as template_listing
from backend.tests.test_legacy_bridge import frozen, templates
from backend.tests.test_owner_v2 import create, ledger
from backend.tests.test_portal_batch import mutation
from finova_v1.errors import ApiError
from finova_v2.portal import route


def call(store, action, body):
    return store.mutate(route('/api/ledger/portal/organization/'+action,'POST',''),body,lambda:None,nullcontext)


def confirmed(store, action, source='', target=''):
    body={'action':action,'source':source,'target':target}
    plan=call(store,'preview',body)
    return plan, dict(body,confirmation=plan['confirm'],expected_preview=plan['proof'],idempotency_key=key())


def add_template(ledger,account,category_key='food'):
    body=template_body()
    body['template'].update(account_key=account,category_key=category_key)
    template_command(ledger,'create',body)
    return body['id']


def add_rule(ledger,source,pending=False):
    rule=dict(template_body()['template'],account_key=source)
    with closing(sqlite3.connect(ledger.path)) as c, c:
        c.execute("""INSERT INTO recurring_rules(rule_id,name,template_json,freq,start_date,created_at,updated_at)
                     VALUES('sample','合成規則',?,'monthly','2026-11-01','x','x')""",(json.dumps(rule),))
        if pending:
            c.execute("INSERT INTO recurring_occurrences(rule_id,due_date,status) VALUES('sample','2026-11-30','pending')")


def test_reference_merge_updates_template_and_confirm_rule_then_restores(ledger):
    source,target=pair(ledger)
    add_template(ledger,source)
    add_rule(ledger,source)
    body=draft(source,target,'merge-references')
    plan=cleanup(ledger,'preview',body)
    assert plan['can_confirm'],plan['blockers']
    assert {item['type'] for item in plan['references']}=={'template','rule'}
    request=req(ledger,body)
    assert cleanup(ledger,'confirm',request)['status']=='updated'
    assert cleanup(ledger,'confirm',request)['status']=='duplicate'
    assert template_listing(ledger)['rows'][0]['template']['account_key']==target
    with ledger.reading() as c:
        assert json.loads(c.execute("SELECT template_json FROM recurring_rules WHERE rule_id='sample'").fetchone()[0])['account_key']==target
    operation=operations(ledger)['rows'][0]
    undo=restore(ledger,operation)
    assert cleanup(ledger,'preview',undo)['can_confirm']
    assert cleanup(ledger,'confirm',req(ledger,undo))['status']=='restored'
    assert template_listing(ledger)['rows'][0]['template']['account_key']==source
    with ledger.reading() as c:
        assert json.loads(c.execute("SELECT template_json FROM recurring_rules WHERE rule_id='sample'").fetchone()[0])['account_key']==source


def test_reference_merge_blocks_pending_rule_and_detects_late_reference(ledger):
    source,target=pair(ledger)
    body=draft(source,target,'merge-references')
    request=req(ledger,body)
    add_rule(ledger,source,pending=True)
    plan=cleanup(ledger,'preview',body)
    assert not plan['can_confirm'] and any('待確認' in text for text in plan['blockers'])
    with pytest.raises(ApiError) as error:cleanup(ledger,'confirm',request)
    assert error.value.code=='VERSION_CONFLICT'


def test_category_merge_hides_source_and_moves_templates_and_transactions(ledger):
    source=category(ledger,'合成舊分類')
    target=category(ledger,'合成新分類')
    tx=create(ledger,idempotency_key=key(),category_key=source,amount='3.25')['transaction']['id']
    add_template(ledger,'Wallet',source)
    plan,request=confirmed(ledger,'category-merge',source,target)
    assert not plan['blockers'] and len(plan['refs'])==1 and plan['rows'][0]['id']==tx
    assert call(ledger,'confirm',request)['count']==1
    assert call(ledger,'confirm',request)['status']=='duplicate'
    with ledger.reading() as c:
        assert tuple(c.execute('SELECT category_key,amount_minor,version FROM transactions WHERE id=?',(tx,)).fetchone())==(target,325,2)
        assert c.execute('SELECT is_hidden FROM categories WHERE category_key=?',(source,)).fetchone()[0]==1
    assert template_listing(ledger)['rows'][0]['template']['category_key']==target


def test_category_merge_protects_active_trash_even_with_movable_children(ledger):
    source=category(ledger,'合成舊分類')
    target=category(ledger,'合成新分類')
    category(ledger,'合成子分類',parent=source)
    row=create(ledger,idempotency_key=key(),category_key=source)['transaction']
    mutation(ledger,row['id'],'delete',{'expected_version':1})
    plan,request=confirmed(ledger,'category-merge',source,target)
    assert plan['blockers']==['來源仍被最近刪除的交易使用']
    assert plan['refs']==[{'type':'child','name':'合成子分類'}]
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError):call(ledger,'confirm',request)
    with ledger.reading() as c:assert frozen(c)==before


def test_purge_removes_only_expired_standalone_trash_and_keeps_replay_evidence(ledger):
    create_key=key()
    expired=create(ledger,idempotency_key=create_key)['transaction']['id']
    current=create(ledger,idempotency_key=key())['transaction']['id']
    for tx in (expired,current):mutation(ledger,tx,'delete',{'expected_version':1})
    with closing(sqlite3.connect(ledger.path)) as c,c:
        c.execute('UPDATE transactions_trash SET purge_after=? WHERE id=?',('2026-01-01T00:00:00+08:00',expired))
    plan,request=confirmed(ledger,'purge')
    assert [r['id'] for r in plan['rows']]==[expired]
    with pytest.raises(ApiError):call(ledger,'confirm',dict(request,confirmation='清理'))
    assert call(ledger,'confirm',request)['count']==1
    assert call(ledger,'confirm',request)['status']=='duplicate'
    with pytest.raises(ApiError):create(ledger,idempotency_key=create_key)
    with ledger.reading() as c:
        assert [r[0] for r in c.execute('SELECT id FROM transactions_trash')]==[current]
        assert [r[0] for r in c.execute('SELECT action FROM transaction_history WHERE transaction_id=? ORDER BY id',(expired,))]==['create','delete','purge']


@pytest.mark.parametrize('action',['category','add-tag','remove-tag'])
def test_bulk_undo_reconstructs_previous_metadata_without_writing_amounts(ledger,action):
    category_id=category(ledger,'合成異動分類')
    tag=tagbody();meta(ledger,'tags','create',tag)
    initial_tags=[tag['id']] if action=='remove-tag' else []
    tx=create(ledger,idempotency_key=key(),amount='5.15',tag_ids=initial_tags)['transaction']['id']
    _,request=prepared(ledger,action,category_id if action=='category' else tag['id'],[tx])
    bulk(ledger,'confirm',request)
    with ledger.reading() as c:
        event_id=c.execute("SELECT id FROM raw_events WHERE idempotency_key LIKE 'bulk-edit:%'").fetchone()[0]
    plan,request=confirmed(ledger,'bulk-undo',str(event_id))
    assert not plan['blockers'],plan
    assert plan['rows'][0]['change'].startswith({'category':'合成異動分類 → ','add-tag':'移除標籤','remove-tag':'加回標籤'}[action])
    assert call(ledger,'confirm',request)['count']==1
    assert call(ledger,'confirm',request)['status']=='duplicate'
    with ledger.reading() as c:
        assert tuple(c.execute('SELECT category_key,amount_minor,version FROM transactions WHERE id=?',(tx,)).fetchone())==('food',515,3)
        assert [r[0] for r in c.execute('SELECT tag_id FROM transaction_tags WHERE transaction_id=?',(tx,))]==initial_tags


def test_bulk_undo_refuses_any_later_transaction_change(ledger):
    tag=tagbody();meta(ledger,'tags','create',tag)
    tx=create(ledger,idempotency_key=key())['transaction']['id']
    _,request=prepared(ledger,'add-tag',tag['id'],[tx])
    bulk(ledger,'confirm',request)
    with ledger.reading() as c:
        event_id=c.execute("SELECT id FROM raw_events WHERE idempotency_key LIKE 'bulk-edit:%'").fetchone()[0]
    _,request=confirmed(ledger,'bulk-undo',str(event_id))
    mutation(ledger,tx,'update',{'expected_version':2,'patch':{'note':'合成後續異動'}})
    with pytest.raises(ApiError) as error:call(ledger,'confirm',request)
    assert error.value.code=='VERSION_CONFLICT'
    plan,_=confirmed(ledger,'bulk-undo',str(event_id))
    assert plan['blockers']
