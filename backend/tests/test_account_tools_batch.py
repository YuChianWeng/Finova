"""Account tools operate on disposable ledgers, never production balances."""
from contextlib import nullcontext
from datetime import datetime
import sqlite3
from urllib.parse import urlencode
import pytest

from backend.tests.test_owner_v2 import ledger, create
from backend.tests.test_legacy_bridge import templates, frozen
from backend.tests.test_daily_batch import tx, key
from backend.tests.test_accounts_batch import inputs, confirm, find, act, edit
from finova_v1.errors import ApiError
from finova_v2.portal import read, route
from finova_bridge.account_tools import series, confirm_batch
from finance_core.errors import WriteError
from ledger_api.timeutil import TAIPEI

NOW = datetime(2026, 12, 1, 12, tzinfo=TAIPEI)

def tools(s, path, body, gate=lambda: None):
    return s.mutate(('write', 'account-tools', path), body, gate, nullcontext)

def batch(**change):
    return dict({'as_of': '2026-11-30T23:59:59+08:00', 'rows': [
        {'id': 'Wallet', 'opening_date': '2026-11-01', 'amount': '1000'},
        {'id': 'Bank', 'opening_date': '2026-11-01', 'amount': '2000'}]}, **change)

def request(s, b=None):
    b=b or batch()
    return dict(b, expected_preview=tools(s, 'opening-batch/preview', b)['proof'], idempotency_key=key())

def timeline(s, **change):
    with s.reading() as c:
        return series(c, urlencode(dict({'account': 'Wallet', 'from': '2026-11-29', 'to': '2026-12-01'}, **change)), now=NOW)

def plan(s, **change):
    return tools(s, 'accounts/impact', dict({'id': 'Wallet', 'target': 'Bank'}, **change))

def test_batch_preview_readonly_and_atomic_confirm_does_not_create_financial_rows(ledger):
    tx(ledger, amount_out='100', fee={'amount': '2', 'category_key': 'food'})
    with ledger.reading() as c: before=frozen(c)
    p=tools(ledger, 'opening-batch/preview', batch())
    assert [r['after'] for r in p['rows']]==['1100','1898']
    with ledger.reading() as c: assert frozen(c)==before
    req=dict(batch(), expected_preview=p['proof'], idempotency_key=key())
    result=tools(ledger, 'opening-batch/confirm', req)
    assert result['updated']==['Wallet','Bank']
    assert find(ledger)['amount']=='1100' and find(ledger,'Bank')['amount']=='1898'
    with ledger.reading() as c:
        assert c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]==3
        assert c.execute("SELECT COUNT(*) FROM raw_events WHERE idempotency_key LIKE 'opening-batch:%'").fetchone()[0]==1
        assert not c.execute('PRAGMA foreign_key_check').fetchall()

@pytest.mark.parametrize('rows', [[], [{'id':'Wallet','opening_date':'2026-11-01','amount':''}],
    [{'id':'Wallet','opening_date':'2026-11-01','amount':'1'}]*2,
    [{'id':'Wallet','opening_date':'2026-11-01','amount':'0.001'}],
    [{'id':'Wallet','opening_date':'2026-02-30','amount':'0'}],
    [{'id':'Invest','opening_date':'2026-11-01','amount':'0'}],
    [{'id':'Wallet','opening_date':'2026-11-01','amount':'1','extra':True}],
    [{'id':str(i),'opening_date':'2026-11-01','amount':'1'} for i in range(51)]])
def test_invalid_batch_preview_never_writes(ledger, rows):
    with ledger.reading() as c: before=frozen(c)
    with pytest.raises(ApiError): tools(ledger,'opening-batch/preview',batch(rows=rows))
    with ledger.reading() as c: assert frozen(c)==before

@pytest.mark.parametrize('change',['transaction','account','reconciliation','archive'])
def test_batch_conflict_on_one_account_keeps_every_account_unchanged(ledger, change):
    confirm(ledger,'opening',inputs(id='Bank',amount='2000'))
    req=request(ledger)
    if change=='transaction':create(ledger,account_key='Bank')
    elif change=='account':act(ledger,'accounts/update',edit(find(ledger,'Bank'),name='合成｜變更'))
    elif change=='reconciliation':confirm(ledger,'reconcile',inputs('reconcile',id='Bank',amount='2000'))
    else:act(ledger,'accounts/update',edit(find(ledger,'Bank'),archived=True))
    with ledger.reading() as c: before=frozen(c)
    with pytest.raises(ApiError):tools(ledger,'opening-batch/confirm',req)
    with ledger.reading() as c: assert frozen(c)==before
    assert find(ledger)['opening_date'] is None


def test_batch_lost_ack_replays_original_after_other_writes_and_rejects_changed_body(ledger):
    req=request(ledger);tools(ledger,'opening-batch/confirm',req)
    create(ledger);act(ledger,'accounts/update',edit(find(ledger,'Bank'),archived=True))
    with ledger.reading() as c: before=frozen(c)
    assert tools(ledger,'opening-batch/confirm',req)['status']=='duplicate'
    with ledger.reading() as c: assert frozen(c)==before
    with pytest.raises(ApiError):tools(ledger,'opening-batch/confirm',dict(req,rows=batch()['rows'][:1]))

@pytest.mark.parametrize('failure',['second_account','audit','gate'])
def test_batch_sql_or_precommit_gate_failure_rolls_back_every_update(ledger,failure):
    req=request(ledger)
    with sqlite3.connect(ledger.path) as c:
        if failure=='second_account':c.execute("CREATE TRIGGER fail_batch BEFORE UPDATE ON accounts WHEN NEW.account_key='Bank' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        elif failure=='audit':c.execute("CREATE TRIGGER fail_batch BEFORE INSERT ON raw_events BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        before=frozen(c);calls=[]
        def gate():
            calls.append(1)
            if failure=='gate' and len(calls)==2:raise ApiError('WRITE_DISABLED','停寫',status=405)
        with pytest.raises((WriteError,ApiError)):
            confirm_batch(c,req,now=NOW,origin={'source':'web','client':'wealth-dashboard','actor':'web:owner'},check_enabled=gate)
        assert frozen(c)==before


def test_concurrent_batch_confirmations_commit_only_one(ledger):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    req=request(ledger);barrier=Barrier(2)
    def run(_):
        barrier.wait(timeout=10)
        try:tools(ledger,'opening-batch/confirm',dict(req,idempotency_key=key()));return 'ok'
        except ApiError as error:return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(run,range(2)))==['VERSION_CONFLICT','ok']


def test_series_midnight_unknown_days_and_no_future_rows(ledger):
    create(ledger,amount='3.25',occurred_at='2026-11-30T00:00:00+08:00')
    create(ledger,amount='4.50',occurred_at='2026-11-30T23:59:59+08:00',idempotency_key=key())
    future=create(ledger,amount='9',occurred_at='2026-12-01T00:00:00+08:00',idempotency_key=key())
    with sqlite3.connect(ledger.path) as c:
        c.execute("UPDATE transactions SET timestamp='2026-12-01T20:00:00+08:00',time='20:00:00' WHERE id=?",(future['transaction']['id'],))
    confirm(ledger,'opening',inputs(opening_date='2026-11-30',amount='10'))
    result=timeline(ledger)
    assert [p['amount'] for p in result['points']]==[None,'2.25','2.25']
    assert result['change'] is None
    assert timeline(ledger,**{'from':'2026-11-30'})['change']=='0'


def test_series_unknown_anchor_and_unconfirmed_rows_keep_unknown(ledger):
    assert all(p['amount'] is None for p in timeline(ledger)['points'])
    confirm(ledger,'opening',inputs());create(ledger)
    with sqlite3.connect(ledger.path) as c:c.execute("UPDATE transactions SET status='pending'")
    result=timeline(ledger)
    assert '未確認' in result['reason'] and all(p['amount'] is None for p in result['points'])

@pytest.mark.parametrize('change',[{'from':'2025-11-30'},{'to':'2026-12-02'},{'to':'2026-02-30'}, {'from':'2026-12-02'}, {'extra':'1'},{'account':'Invest'}])
def test_series_rejects_invalid_or_unbounded_queries(ledger,change):
    with pytest.raises(WriteError):timeline(ledger,**change)


def test_series_full_leap_year_366_days_and_single_day(ledger):
    result=timeline(ledger,**{'from':'2024-01-01','to':'2024-12-31'})
    assert len(result['points'])==366
    assert len(timeline(ledger,**{'from':'2026-12-01'})['points'])==1


def test_series_negative_balances_transfer_fee_restore_and_archived_history(ledger):
    confirm(ledger,'opening',inputs(amount='-10'))
    confirm(ledger,'opening',inputs(id='Bank',amount='100'))
    tx(ledger,from_account_key='Wallet',to_account_key='Bank',amount_out='20',fee={'amount':'2','category_key':'food'})
    act(ledger,'accounts/update',edit(find(ledger),archived=True))
    result=timeline(ledger)
    assert result['points'][-1]['amount']=='-32' and result['change']=='-22'


def test_series_change_can_exceed_individual_balance_cap(ledger):
    create(ledger,occurred_at='2026-11-30T12:00:00+08:00')
    with sqlite3.connect(ledger.path) as c:
        c.execute("UPDATE accounts SET opening_date='2026-11-29',opening_balance_minor=99999999999999 WHERE account_key='Wallet'")
        c.execute('UPDATE transactions SET amount=1999999999999.98,signed_amount=-1999999999999.98,amount_minor=199999999999998,signed_amount_minor=-199999999999998')
    assert timeline(ledger)['change']=='-1999999999999.98'


def test_tools_candidate_limit_never_returns_partial_balance_or_preview(ledger,monkeypatch):
    import finova_bridge.account_tools as module
    create(ledger);monkeypatch.setattr(module,'MAX_EVENTS',0)
    with pytest.raises(WriteError):timeline(ledger)
    with pytest.raises(ApiError):tools(ledger,'opening-batch/preview',batch())


def test_impact_is_readonly_counts_transfer_references_and_rejects_self_merge(ledger):
    tx(ledger)
    with ledger.reading() as c:before=frozen(c)
    result=plan(ledger)
    assert result['execution_available'] is False
    assert result['counts']['transactions']==1 and result['counts']['transfer_groups']==1
    assert result['counts']['self_transfer_groups_after_merge']==1
    assert result['empty_delete_blockers'] and any('同帳戶' in s for s in result['merge_blockers'])
    with ledger.reading() as c:assert frozen(c)==before
    with pytest.raises(ApiError):plan(ledger,target='Wallet')


def test_impact_trash_opening_templates_and_target_group_are_not_silently_moved(ledger):
    from backend.tests.test_portal_batch import mutation
    # Active template references and deleted transactions must remain visible.
    create(ledger)
    with ledger.reading() as c:txid=c.execute('SELECT id FROM transactions').fetchone()[0]
    mutation(ledger,txid,'delete',{'expected_version':1})
    confirm(ledger,'opening',inputs())
    # A direct synthetic meta entry uses the same validated persistent shape.
    from finova_bridge.templates import PREFIX
    import json
    tid='webtpl:11111111-1111-1111-1111-111111111111'
    with sqlite3.connect(ledger.path) as c:
        c.execute('INSERT INTO meta(key,value,updated_at) VALUES(?,?,?)',(PREFIX+tid,json.dumps({'id':tid,'name':'合成範本','template':{'type':'expense','amount':None,'currency':'TWD','account_key':'Wallet','category_key':'food','merchant':'','note':None,'tag_ids':[]},'deleted':False,'updated_at':'x'}),'x'))
    result=plan(ledger)
    assert result['counts']['templates']==1 and result['counts']['transactions_trash']==1
    assert any('期初' in s for s in result['empty_delete_blockers'])
    assert any('類型' in s for s in result['merge_blockers'])


def test_impact_malformed_recurring_refuses_incomplete_assessment(ledger):
    with sqlite3.connect(ledger.path) as c:
        c.execute("INSERT INTO recurring_rules(rule_id,name,template_json,freq,start_date,created_at,updated_at) VALUES('bad','合成','{','monthly','2026-11-01','x','x')")
    with pytest.raises(ApiError):plan(ledger)


def test_tool_routes_remain_narrow_and_no_destructive_confirm_is_open():
    assert route('/api/ledger/portal/opening-batch/confirm','POST','')==('write','account-tools','opening-batch/confirm')
    assert route('/api/ledger/portal/accounts/impact','POST','')==('write','account-tools','accounts/impact')
    assert route('/api/ledger/portal/balance-series','GET','account=x&from=x&to=x')==('read','balance-series',None)
    assert route('/api/ledger/portal/accounts/merge/confirm','POST','') is None
    assert route('/api/ledger/portal/accounts/delete','POST','') is None
    assert route('/api/ledger/portal/opening-batch/confirm','POST','extra=1') is None
    with pytest.raises(ApiError):route('/api/ledger/portal/opening-batch/preview','GET','')


def test_deployer_requires_full_account_tools_browser_evidence(tmp_path):
    import importlib.util,sys
    from pathlib import Path
    root=Path(__file__).resolve().parents[2];sys.path.insert(0,str(root/'scripts/verify-portal'))
    spec=importlib.util.spec_from_file_location('account_tools_deployer',root/'scripts/verify-portal/deploy_owner_update.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    runtime=tmp_path/'runtime';(runtime/'finova_bridge').mkdir(parents=True);(runtime/'finova_bridge/account_tools.py').touch()
    fields=('account_tools_batch','range_query','unknown_anchor','negative_balance','chart_unknown_gap','batch_preview','explicit_confirm','lost_batch_ack_same_key','input_invalidates_preview','impact_readonly','offline_disabled','logout_deep_link_locked','no_financial_rows')
    proof={'core_tests':421,'unit_tests':69,'engines':{engine:{**dict.fromkeys(fields,True),'phases':21} for engine in ('chromium','webkit')}}
    module.verify_account_tools_proof(runtime,proof)
    for field in fields:
        proof['engines']['webkit'][field]=False
        with pytest.raises(AssertionError):module.verify_account_tools_proof(runtime,proof)
        proof['engines']['webkit'][field]=True


def test_impact_includes_target_references_and_blocks_an_unplanned_merge(ledger):
    with sqlite3.connect(ledger.path) as c:
        c.execute("INSERT INTO balance_snapshots(snapshot_date,snapshot_time,account_key,balance,currency,source,created_at,updated_at) VALUES('2026-11-30','12:00:00','Bank',10,'TWD','web','x','x')")
    result=plan(ledger)
    assert result['target_counts']['balance_snapshots']==1
    assert any('關聯' in reason for reason in result['merge_blockers'])
