"""Account cleanup never guesses openings, remaps transfers or restores stale data."""
from contextlib import nullcontext
from datetime import datetime,timedelta
import json,sqlite3,uuid
from urllib.parse import urlencode
import pytest

from backend.tests.test_owner_v2 import ledger,create
from backend.tests.test_legacy_bridge import templates,frozen
from backend.tests.test_daily_batch import key,tx
from backend.tests.test_accounts_batch import act,new,edit,find,listing as accounts,inputs,confirm
from backend.tests.test_portal_batch import overview,mutation
from finova_v1.errors import ApiError
from finova_v2.portal import read,route
from finova_v2.projection import Projection
from finova_bridge import account_cleanup as cleanup,account_state
from finance_core.errors import WriteError
from ledger_api.timeutil import TAIPEI


def call(s,action,b,gate=lambda:None):return s.mutate(('write','account-cleanup',action),b,gate,nullcontext)
def pair(s):
    source=new(name='合成｜來源');target=new(name='合成｜目標')
    act(s,'accounts/create',source);act(s,'accounts/create',target)
    return source['id'],target['id']
def draft(source,target=None,kind=None,**change):
    return dict({'kind':kind or ('merge' if target else 'empty'),'id':source,'target':target,'operation_id':'webop:'+str(uuid.uuid4())},**change)
def req(s,b):
    p=call(s,'preview',b)
    return dict(b,expected_preview=p['proof'],confirm_name=p['source_name'],idempotency_key=key())
def operations(s):
    with s.reading() as c:return cleanup.listing(c)
def restore(s,operation):return draft(operation['source'],operation['target'],'restore',operation_id=operation['id'])
def standard(s):
    source,target=pair(s)
    result=create(s,account_key=source,idempotency_key=key(),amount='9.25')
    create(s,account_key=source,type='income',category_key='income',idempotency_key=key(),amount='5')
    return source,target,result['transaction']['id']


def test_empty_delete_requires_preview_and_name_preserves_key_then_restores(ledger):
    source,_=pair(ledger);b=draft(source)
    with ledger.reading() as c:before=frozen(c)
    p=call(ledger,'preview',b);assert p['can_confirm'] and not p['rows']
    with ledger.reading() as c:assert frozen(c)==before
    request=dict(b,expected_preview=p['proof'],confirm_name=p['source_name'],idempotency_key=key())
    with pytest.raises(ApiError):call(ledger,'confirm',dict(request,confirm_name='wrong'))
    assert call(ledger,'confirm',request)['status']=='updated'
    assert source not in {a['id'] for a in accounts(ledger)['accounts']}
    with ledger.reading() as c:
        assert c.execute('SELECT is_active FROM accounts WHERE account_key=?',(source,)).fetchone()[0]==0
        assert source not in {a['account_key'] for a in Projection.catalog(c)['accounts']}
        assert c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]==0
    op=operations(ledger)['rows'][0];assert op['kind']=='empty' and op['can_preview_restore']
    call(ledger,'confirm',req(ledger,restore(ledger,op)))
    assert find(ledger,source)['id']==source
    assert operations(ledger)['rows']==[]


def test_merge_moves_existing_ids_and_shared_history_and_restore_increments_versions(ledger):
    source,target,txid=standard(ledger);before=overview(ledger)['kpi']
    with ledger.reading() as c:original=[dict(r) for r in c.execute('SELECT * FROM transactions ORDER BY id')]
    b=draft(source,target);p=call(ledger,'preview',b);assert p['can_confirm'] and p['transactions']==2
    call(ledger,'confirm',req(ledger,b))
    assert overview(ledger)['kpi']==before
    with ledger.reading() as c:
        rows=[dict(r) for r in c.execute('SELECT * FROM transactions ORDER BY id')]
        assert [r['id'] for r in rows]==[r['id'] for r in original]
        for old,row in zip(original,rows):
            assert row['account_key']==target and row['version']==old['version']+1
            assert all(row[k]==old[k] for k in old if k not in ('account_key','version','updated_at'))
        assert c.execute("SELECT COUNT(*) FROM transaction_history WHERE action='update'").fetchone()[0]==2
    op=operations(ledger)['rows'][0];call(ledger,'confirm',req(ledger,restore(ledger,op)))
    with ledger.reading() as c:
        assert {r[0] for r in c.execute('SELECT account_key FROM transactions')}=={source}
        assert {r[0] for r in c.execute('SELECT version FROM transactions')}=={3}
    assert overview(ledger)['kpi']==before


@pytest.mark.parametrize('operation',['create','update','opening','batch','series','new_entry'])
def test_deleted_source_blocks_stale_management_and_new_financial_writes(ledger,operation):
    source,_=pair(ledger);old=find(ledger,source);created=audit_request=None
    call(ledger,'confirm',req(ledger,draft(source)))
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises((ApiError,WriteError)):
        if operation=='create':act(ledger,'accounts/create',new(id=source,name='合成｜重用'))
        elif operation=='update':act(ledger,'accounts/update',edit(old,archived=False))
        elif operation=='opening':act(ledger,'opening/preview',inputs(id=source))
        elif operation=='batch':ledger.mutate(('write','account-tools','opening-batch/preview'),{'as_of':inputs()['as_of'],'rows':[{'id':source,'opening_date':'2026-11-01','amount':'0'}]},lambda:None,nullcontext)
        elif operation=='series':
            with ledger.reading() as c:read(c,('read','balance-series',None),urlencode({'account':source,'from':'2026-11-01','to':'2026-11-30'}))
        else:create(ledger,account_key=source,idempotency_key=key())
    with ledger.reading() as c:assert frozen(c)==before


def test_old_account_create_ack_replays_without_reactivating_removed_source(ledger):
    body=new();act(ledger,'accounts/create',body);call(ledger,'confirm',req(ledger,draft(body['id'])))
    assert act(ledger,'accounts/create',body)['status']=='duplicate'
    assert body['id'] not in {a['id'] for a in accounts(ledger)['accounts']}


def test_cleanup_lost_ack_replays_original_even_after_restore_and_never_reapplies(ledger):
    source,target,_=standard(ledger);request=req(ledger,draft(source,target));call(ledger,'confirm',request)
    assert call(ledger,'confirm',request)['status']=='duplicate'
    op=operations(ledger)['rows'][0];undo=req(ledger,restore(ledger,op));call(ledger,'confirm',undo)
    with ledger.reading() as c:before=frozen(c)
    assert call(ledger,'confirm',request)['status']=='duplicate'
    assert call(ledger,'confirm',undo)['status']=='duplicate'
    with ledger.reading() as c:assert frozen(c)==before
    with pytest.raises(ApiError):call(ledger,'confirm',dict(request,confirm_name='different'))


@pytest.mark.parametrize('which',['source_rename','target_rename','transaction_edit','target_entry','opening'])
def test_preview_binds_complete_context_and_one_change_refuses_all(ledger,which):
    source,target,txid=standard(ledger);request=req(ledger,draft(source,target))
    if which=='source_rename':act(ledger,'accounts/update',edit(find(ledger,source),name='合成｜已改來源'))
    elif which=='target_rename':act(ledger,'accounts/update',edit(find(ledger,target),name='合成｜已改目標'))
    elif which=='transaction_edit':mutation(ledger,txid,'update',{'expected_version':1,'patch':{'note':'合成｜修改'}})
    elif which=='target_entry':create(ledger,account_key=target,idempotency_key=key())
    else:confirm(ledger,'opening',inputs(id=target))
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError):call(ledger,'confirm',request)
    with ledger.reading() as c:assert frozen(c)==before


@pytest.mark.parametrize('which',['source_opening','target_opening','alias','snapshot','target_archived','group','transfer','trash'])
def test_unsupported_cleanup_is_visible_as_blocked_preview(ledger,which):
    source,target,txid=standard(ledger)
    if which=='source_opening':confirm(ledger,'opening',inputs(id=source))
    elif which=='target_opening':confirm(ledger,'opening',inputs(id=target))
    elif which=='alias':
        with sqlite3.connect(ledger.path) as c:c.execute("INSERT INTO account_aliases(alias,account_key,created_at) VALUES('合成｜別名',?,'x')",(source,))
    elif which=='snapshot':
        with sqlite3.connect(ledger.path) as c:c.execute("INSERT INTO balance_snapshots(snapshot_date,snapshot_time,account_key,balance,currency,source,created_at,updated_at) VALUES('2026-11-30','12:00:00',?,100,'TWD','web','x','x')",(target,))
    elif which=='target_archived':act(ledger,'accounts/update',edit(find(ledger,target),archived=True))
    elif which=='group':target='Wallet'
    elif which=='transfer':tx(ledger,from_account_key=source,to_account_key=target)
    else:mutation(ledger,txid,'delete',{'expected_version':1})
    p=call(ledger,'preview',draft(source,target));assert p['blockers'] and not p['can_confirm']
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError):call(ledger,'confirm',dict(draft(source,target,operation_id=p['operation_id']),expected_preview=p['proof'],confirm_name=p['source_name'],idempotency_key=key()))
    with ledger.reading() as c:assert frozen(c)==before


@pytest.mark.parametrize('failure',['second_row','audit','gate'])
def test_merge_fault_rolls_back_every_row_account_state_journal_and_history(ledger,failure):
    source,target,_=standard(ledger);request=req(ledger,draft(source,target))
    with sqlite3.connect(ledger.path) as c:
        if failure=='second_row':c.execute("CREATE TRIGGER fail_cleanup BEFORE UPDATE ON transactions WHEN NEW.transaction_type='income' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        elif failure=='audit':c.execute("CREATE TRIGGER fail_cleanup BEFORE INSERT ON raw_events BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        before=frozen(c);calls=[]
        def gate():
            calls.append(1)
            if failure=='gate' and len(calls)==2:raise ApiError('WRITE_DISABLED','停寫',status=405)
        with pytest.raises((ApiError,WriteError)):
            cleanup.mutate(c,request,now=datetime.now(TAIPEI),origin={'source':'web','client':'wealth-dashboard','actor':'web:owner'},check_enabled=gate)
        assert frozen(c)==before


@pytest.mark.parametrize('change',['new_target_entry','edit_moved','delete_moved','rename_target'])
def test_restore_never_overwrites_later_changes(ledger,change):
    source,target,txid=standard(ledger);call(ledger,'confirm',req(ledger,draft(source,target)))
    op=operations(ledger)['rows'][0];b=restore(ledger,op)
    if change=='new_target_entry':create(ledger,account_key=target,idempotency_key=key())
    elif change=='edit_moved':mutation(ledger,txid,'update',{'expected_version':2,'patch':{'merchant':'合成｜後改'}})
    elif change=='delete_moved':mutation(ledger,txid,'delete',{'expected_version':2})
    else:act(ledger,'accounts/update',edit(find(ledger,target),name='合成｜目標後改'))
    p=call(ledger,'preview',b);assert not p['can_confirm'] and any('後續變更' in s for s in p['blockers'])


def test_restore_deadline_and_archived_state_are_explicit(ledger):
    source,_=pair(ledger);act(ledger,'accounts/update',edit(find(ledger,source),archived=True))
    call(ledger,'confirm',req(ledger,draft(source)))
    op=operations(ledger)['rows'][0]
    with ledger.reading() as c:
        p=cleanup.preview(c,restore(ledger,op),now=datetime.now(TAIPEI)+timedelta(days=31))
        assert not p['can_confirm'] and any('30 天' in s for s in p['blockers'])
    call(ledger,'confirm',req(ledger,restore(ledger,op)));assert find(ledger,source)['archived']


def test_merge_candidate_limit_refuses_whole_batch(ledger,monkeypatch):
    source,target,_=standard(ledger);monkeypatch.setattr(cleanup,'MAX_MOVE',1)
    assert not call(ledger,'preview',draft(source,target))['can_confirm']


def test_concurrent_cleanup_confirmations_commit_only_one(ledger):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    source,target,_=standard(ledger);request=req(ledger,draft(source,target));barrier=Barrier(2)
    def run(_):
        barrier.wait(timeout=10)
        try:call(ledger,'confirm',dict(request,idempotency_key=key()));return 'ok'
        except ApiError:return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:assert sorted(pool.map(run,range(2)))==['conflict','ok']
    assert len(operations(ledger)['rows'])==1


def test_corrupt_account_state_fails_closed_and_no_generic_delete_route_is_open(ledger):
    with sqlite3.connect(ledger.path) as c:c.execute('INSERT INTO meta(key,value,updated_at) VALUES(?,?,?)',(account_state.PREFIX+'Wallet','{}','x'))
    with pytest.raises(ApiError):accounts(ledger)
    assert route('/api/ledger/portal/account-cleanup/confirm','POST','')==('write','account-cleanup','confirm')
    assert route('/api/ledger/portal/accounts/delete','POST','') is None


def test_merge_keeps_tags_and_refuses_hidden_external_transaction_links(ledger):
    source,target,txid=standard(ledger)
    with sqlite3.connect(ledger.path) as c:
        c.execute("INSERT INTO tags(tag_id,name,created_at,updated_at) VALUES('tag','合成標籤','x','x')")
        c.execute('INSERT INTO transaction_tags(transaction_id,tag_id) VALUES(?,?)',(txid,'tag'))
    call(ledger,'confirm',req(ledger,draft(source,target)))
    with ledger.reading() as c:assert [tuple(r) for r in c.execute('SELECT * FROM transaction_tags')]==[(txid,'tag')]
    op=operations(ledger)['rows'][0];call(ledger,'confirm',req(ledger,restore(ledger,op)))
    with sqlite3.connect(ledger.path) as c:
        c.execute("INSERT INTO savings_goals(goal_id,name,currency,target_minor,start_date,progress_mode,created_at,updated_at) VALUES('goal','合成目標','TWD',10000,'2026-11-01','manual','x','x')")
        c.execute("INSERT INTO savings_goal_entries(entry_id,goal_id,entry_date,amount_minor,linked_transaction_id,created_at) VALUES('entry','goal','2026-11-01',100,?,'x')",(txid,))
    p=call(ledger,'preview',draft(source,target));assert not p['can_confirm'] and any('連結' in s for s in p['blockers'])


def test_deployer_requires_all_cleanup_browser_evidence(tmp_path):
    import importlib.util,sys
    from pathlib import Path
    root=Path(__file__).resolve().parents[2];sys.path.insert(0,str(root/'scripts/verify-portal'))
    spec=importlib.util.spec_from_file_location('cleanup_deployer',root/'scripts/verify-portal/deploy_owner_update.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    runtime=tmp_path/'runtime';(runtime/'finova_bridge').mkdir(parents=True);(runtime/'finova_bridge/account_cleanup.py').touch()
    fields=('account_cleanup_batch','empty_preview','typed_confirmation','lost_cleanup_ack_same_key','empty_restore','merge_preview','merge_preserves_ids','merge_restore','changed_restore_refused','blocked_dependencies','no_financial_rows','offline_disabled','logout_deep_link_locked')
    proof={'core_tests':458,'unit_tests':79,'engines':{engine:{**dict.fromkeys(fields,True),'phases':22} for engine in ('chromium','webkit')}}
    module.verify_cleanup_proof(runtime,proof)
    for field in fields:
        proof['engines']['webkit'][field]=False
        with pytest.raises(AssertionError):module.verify_cleanup_proof(runtime,proof)
        proof['engines']['webkit'][field]=True
