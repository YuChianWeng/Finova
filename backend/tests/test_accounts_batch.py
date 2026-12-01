"""Account setup is previewed and locked; synthetic ledgers only."""
from contextlib import nullcontext
from datetime import datetime
import sqlite3
import uuid
import pytest

from backend.tests.test_owner_v2 import ledger,create
from backend.tests.test_legacy_bridge import templates,frozen
from backend.tests.test_daily_batch import tx,key
from backend.tests.test_portal_batch import mutation,overview
from finova_v1.errors import ApiError
from finova_v2.portal import read,route
from finova_v2.projection import Projection
from ledger_api.integrity import audit

WHEN='2026-11-30T23:59:59+08:00'
def act(s,path,b,gate=lambda:None):return s.mutate(('write','accounts',path),b,gate,nullcontext)
def listing(s):
    with s.reading() as c:return read(c,('read','accounts',None),'')
def find(s,id='Wallet'):return next(a for a in listing(s)['accounts'] if a['id']==id)
def new(**change):return dict({'idempotency_key':key(),'id':'webacc:'+str(uuid.uuid4()),'name':'合成新銀行','group':'bank','statement_day':None,'due_day':None,'credit_limit':None},**change)
def edit(a,**change):return dict({'idempotency_key':key(),'id':a['id'],'name':a['name'],'archived':a['archived'],'expected_revision':a['revision'],'statement_day':a['statement_day'],'due_day':a['due_day'],'credit_limit':a['credit_limit']},**change)
def inputs(kind='opening',**change):return dict({'id':'Wallet','as_of':WHEN,'amount':'1000','opening_date':'2026-11-01'} if kind=='opening' else {'id':'Wallet','as_of':WHEN,'amount':'1000','resolution':'matched','note':''},**change)
def confirm(s,kind,b):
    p=act(s,kind+'/preview',b)
    return act(s,kind+'/confirm',dict(b,expected_preview=p['proof'],idempotency_key=key()))

def test_unknown_stays_unknown_and_preview_does_not_write(ledger):
    create(ledger)
    assert find(ledger)['amount'] is None
    with ledger.reading() as c:before=frozen(c)
    p=act(ledger,'opening/preview',inputs())
    assert p['before'] is None and p['after']=='926.8' and p['event_count']==1
    with ledger.reading() as c:assert frozen(c)==before

def test_opening_balance_all_events_asof_and_series(ledger):
    create(ledger);create(ledger,type='income',category_key='income',idempotency_key=key(),amount='50')
    tx(ledger,amount_out='100',from_account_key='Bank',to_account_key='Wallet')
    confirm(ledger,'opening',inputs())
    a=find(ledger);assert a['amount']=='1076.8' and len(a['series'])==30
    assert overview(ledger)['kpi']['expense']['TWD']=='73.2'
    p=act(ledger,'reconcile/preview',inputs('reconcile',amount='1076.80'));assert p['diff']=='0'

@pytest.mark.parametrize('change',[{'amount':'0.001'},{'amount':'NaN'},{'amount':'1e3'},{'opening_date':'2026-02-30'},{'opening_date':'2026-12-31'},{'as_of':'2099-01-01T00:00:00+08:00'},{'as_of':'2026-11-30'},{'id':'Invest'},{'extra':True}])
def test_invalid_opening_never_writes(ledger,change):
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError):act(ledger,'opening/preview',inputs(**change))
    with ledger.reading() as c:assert frozen(c)==before

def test_preview_conflict_after_legacy_edit_or_transfer(ledger):
    b=inputs();p=act(ledger,'opening/preview',b)
    tx(ledger,amount_out='10',to_account_key='Wallet')
    with pytest.raises(ApiError) as e:act(ledger,'opening/confirm',dict(b,expected_preview=p['proof'],idempotency_key=key()))
    assert e.value.code=='VERSION_CONFLICT' and find(ledger)['amount'] is None

def test_opening_replay_after_other_changes_and_key_collision(ledger):
    b=inputs();p=act(ledger,'opening/preview',b);req=dict(b,expected_preview=p['proof'],idempotency_key=key())
    act(ledger,'opening/confirm',req);create(ledger)
    with ledger.reading() as c:before=frozen(c)
    assert act(ledger,'opening/confirm',req)['status']=='duplicate'
    with ledger.reading() as c:assert frozen(c)==before
    with pytest.raises(ApiError):act(ledger,'opening/confirm',dict(req,amount='999'))

def test_create_rename_archive_restore_keeps_history_and_blocks_new(ledger):
    b=new();act(ledger,'accounts/create',b)
    create(ledger,account_key=b['id'])
    a=find(ledger,b['id']);act(ledger,'accounts/update',edit(a,name='合成更名帳戶',archived=True))
    with ledger.reading() as c:
        assert b['id'] not in {x['account_key'] for x in Projection.catalog(c)['accounts']}
        assert Projection.recent(c)['rows'][0]['account']['name']=='合成更名帳戶'
    with pytest.raises(ApiError):create(ledger,account_key=b['id'],idempotency_key=key())
    with pytest.raises(ApiError):act(ledger,'opening/preview',inputs(id=b['id']))
    act(ledger,'accounts/update',edit(find(ledger,b['id']),archived=False))
    assert not find(ledger,b['id'])['archived']

def test_account_revision_duplicate_name_and_replay(ledger):
    b=new();act(ledger,'accounts/create',b);assert act(ledger,'accounts/create',b)['status']=='duplicate'
    a=find(ledger,b['id']);req=edit(a,name='合成新名字');act(ledger,'accounts/update',req)
    with pytest.raises(ApiError) as e:act(ledger,'accounts/update',dict(req,idempotency_key=key()))
    assert e.value.code=='VERSION_CONFLICT'
    with pytest.raises(ApiError):act(ledger,'accounts/create',new(name='合成新名字'))

def test_card_negative_opening_payment_and_settings(ledger):
    b=new(group='credit_card',name='合成信用卡',statement_day=31,due_day=5,credit_limit='50000');act(ledger,'accounts/create',b)
    confirm(ledger,'opening',inputs(id=b['id'],amount='-500'))
    tx(ledger,from_account_key='Wallet',to_account_key=b['id'],amount_out='200',type='credit_card_payment')
    a=find(ledger,b['id']);assert a['amount']=='-300' and a['credit_limit']=='50000' and a['statement_day']==31
    assert overview(ledger)['kpi']['expense'].get('TWD','0')=='0'

def test_reconcile_unknown_refused_and_difference_explicit(ledger):
    with pytest.raises(ApiError):act(ledger,'reconcile/preview',inputs('reconcile'))
    confirm(ledger,'opening',inputs())
    with pytest.raises(ApiError):act(ledger,'reconcile/preview',inputs('reconcile',amount='999'))
    confirm(ledger,'reconcile',inputs('reconcile',amount='999',resolution='left_open',note='合成待查'))
    a=find(ledger);assert a['amount']=='1000' and a['reconciliations'][0]['diff']=='-1'

def test_adjustment_atomic_audit_replay_excluded_reports(ledger):
    confirm(ledger,'opening',inputs());b=inputs('reconcile',amount='1025',resolution='adjusted',note='合成對帳')
    p=act(ledger,'reconcile/preview',b);req=dict(b,idempotency_key=key(),expected_preview=p['proof'])
    act(ledger,'reconcile/confirm',req);assert act(ledger,'reconcile/confirm',req)['status']=='duplicate'
    a=find(ledger);assert a['amount']=='1025' and len(a['reconciliations'])==1
    with ledger.reading() as c:
        assert audit(c).ok
        t=c.execute('SELECT * FROM transactions').fetchone();assert t['transaction_type']=='adjustment' and t['signed_amount_minor']==2500
        assert c.execute('SELECT COUNT(*) FROM transaction_history').fetchone()[0]==1
    assert overview(ledger)['kpi']['expense'].get('TWD','0')=='0' and overview(ledger)['kpi']['income'].get('TWD','0')=='0'

def test_gate_loss_rolls_back_opening_and_audit(ledger):
    b=inputs();p=act(ledger,'opening/preview',b);calls=[]
    def gate():
        calls.append(1)
        if len(calls)==4:raise ApiError('WRITE_DISABLED','停寫',status=405)
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError):act(ledger,'opening/confirm',dict(b,idempotency_key=key(),expected_preview=p['proof']),gate)
    with ledger.reading() as c:assert frozen(c)==before

def test_snapshot_never_becomes_current_balance(ledger):
    with sqlite3.connect(ledger.path) as c:c.execute("INSERT INTO balance_snapshots(snapshot_date,snapshot_time,account_key,balance,currency,source,created_at,updated_at) VALUES('2026-11-30','12:00:00','Wallet',999,'TWD','web','x','x')")
    a=find(ledger);assert a['amount'] is None and a['snapshot']['amount']=='999'

def test_route_allowlist():
    assert route('/api/ledger/portal/opening/preview','POST','')==('write','accounts','opening/preview')
    assert route('/api/ledger/portal/accounts/delete','POST','') is None
    assert route('/api/ledger/portal/accounts/update','POST','x=1') is None

def test_confirm_preview_cannot_be_reused_after_another_reconciliation(ledger):
    confirm(ledger,'opening',inputs());b=inputs('reconcile');p=act(ledger,'reconcile/preview',b)
    req=dict(b,expected_preview=p['proof'],idempotency_key=key());act(ledger,'reconcile/confirm',req)
    with pytest.raises(ApiError) as e:act(ledger,'reconcile/confirm',dict(req,idempotency_key=key()))
    assert e.value.code=='VERSION_CONFLICT'

def test_future_event_and_exact_midnight_boundary(ledger):
    create(ledger,occurred_at='2026-11-30T00:00:00+08:00')
    confirm(ledger,'opening',inputs(opening_date='2026-11-30'))
    assert act(ledger,'reconcile/preview',inputs('reconcile',as_of='2026-11-30T00:00:00+08:00',amount='926.8'))['diff']=='0'
    with pytest.raises(ApiError):act(ledger,'reconcile/preview',inputs('reconcile',as_of='2026-11-29T23:59:59+08:00'))

def test_transfer_fee_and_delete_restore_change_both_account_balances(ledger):
    confirm(ledger,'opening',inputs());confirm(ledger,'opening',inputs(id='Bank'))
    result=tx(ledger,amount_out='100',fee={'amount':'2','category_key':'food'})
    assert find(ledger)['amount']=='1100' and find(ledger,'Bank')['amount']=='898'
    mutation(ledger,result['legs'][0]['id'],'delete',{'expected_version':1})
    assert find(ledger)['amount']=='1000' and find(ledger,'Bank')['amount']=='1000'
    mutation(ledger,result['legs'][0]['id'],'restore',{})
    assert find(ledger)['amount']=='1100' and find(ledger,'Bank')['amount']=='898'

def test_archiving_transfer_counterpart_keeps_both_legs_readable(ledger):
    result=tx(ledger);a=find(ledger,'Bank');act(ledger,'accounts/update',edit(a,archived=True))
    with ledger.reading() as c:assert {r['id'] for r in Projection.recent(c)['rows']}=={r['id'] for r in result['legs']}

def test_lost_transfer_ack_replays_after_archive_but_new_or_changed_group_does_not(ledger):
    b={'idempotency_key':key(),'type':'transfer','from_account_key':'Bank','to_account_key':'Wallet','amount_out':'10','occurred_at':'2026-11-30T12:00:00+08:00','fee':{'amount':'1','category_key':'food'}}
    result=tx(ledger,b);act(ledger,'accounts/update',edit(find(ledger,'Bank'),archived=True))
    with ledger.reading() as c:before=frozen(c)
    assert tx(ledger,b)['status']=='duplicate'
    with ledger.reading() as c:assert frozen(c)==before
    with pytest.raises(ApiError):tx(ledger,dict(b,idempotency_key=key()))
    with pytest.raises(ApiError):tx(ledger,dict(b,amount_out='20'))

def test_two_confirmations_from_same_preview_only_commit_once(ledger):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    b=inputs();p=act(ledger,'opening/preview',b);barrier=Barrier(2)
    def submit(_):
        barrier.wait(timeout=10)
        try:act(ledger,'opening/confirm',dict(b,idempotency_key=key(),expected_preview=p['proof']));return 'ok'
        except ApiError as error:return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:assert sorted(pool.map(submit,range(2)))==['VERSION_CONFLICT','ok']

def test_changed_twd_exponent_never_relabels_balances(ledger):
    with sqlite3.connect(ledger.path) as c:c.execute("UPDATE currencies SET minor_exponent=3 WHERE code='TWD'")
    with pytest.raises(ApiError):act(ledger,'opening/preview',inputs())

def test_pending_rows_block_balance_and_opening(ledger):
    create(ledger)
    with sqlite3.connect(ledger.path) as c:c.execute("UPDATE transactions SET status='pending'")
    assert find(ledger)['amount'] is None and '未確認' in find(ledger)['reason']
    with pytest.raises(ApiError):act(ledger,'opening/preview',inputs())

def test_reconcile_insert_failure_rolls_back_adjustment_and_history(ledger):
    from finance_core.accounts_write import mutate
    from finance_core.errors import WriteError
    from ledger_api.timeutil import TAIPEI
    confirm(ledger,'opening',inputs());b=inputs('reconcile',amount='999',resolution='adjusted');p=act(ledger,'reconcile/preview',b)
    with sqlite3.connect(ledger.path) as c:
        c.execute("CREATE TRIGGER fail_reconcile BEFORE INSERT ON reconciliations BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        before=frozen(c)
        with pytest.raises(WriteError):mutate(c,'reconcile',dict(b,expected_preview=p['proof'],idempotency_key=key()),now=datetime.now(TAIPEI),origin={'source':'web','client':'wealth-dashboard','actor':'web:owner'},check_enabled=lambda:None)
        assert frozen(c)==before

@pytest.mark.parametrize('change',[{'group':'liability'},{'statement_day':0},{'name':'\u0001'},{'credit_limit':'100'},{'currency':'USD'}])
def test_account_validation_rolls_back(ledger,change):
    with ledger.reading() as c:before=frozen(c)
    with pytest.raises(ApiError):act(ledger,'accounts/create',new(**change))
    with ledger.reading() as c:assert frozen(c)==before
