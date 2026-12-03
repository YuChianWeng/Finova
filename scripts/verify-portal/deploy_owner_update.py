"""Schema-preserving owner program update. Default is a read-only preflight.

No schema transition, ledger restore, credential read or test transaction.
--apply preserves the current schema-2 program, drains web writes, swaps only
program files, verifies OFF over trusted HTTPS, then restores prior write state.
"""
from argparse import ArgumentParser
from datetime import datetime,timezone
from pathlib import Path
import json
import shutil
import time

import deploy_portal as old
from deploy_v2 import verify_artifact,stage_copy,rearm


def ledger_state():
    script="""import sys,json,os
from pathlib import Path
sys.path.insert(0,'/opt/finova-instance/runtime')
from finova_v2.store import Store
p=Path('/home/ubuntu/data/finance/finance.db')
s=Store(p)
s.validate()
with s.reading() as c:
    print(json.dumps({'schema_version':c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0],
                     'inode':p.stat().st_ino,'query_only':c.execute('PRAGMA query_only').fetchone()[0]}))
"""
    result=json.loads(old.run(old.PYTHON,'-IBS','-c',script))
    assert result['schema_version']=='2' and result['query_only']==1
    return result


def verify_portal(runtime,writes):
    old.verify_served(runtime,writes,True)
    daily=(runtime/'finance_core/metadata_write.py').is_file()
    for path in ('/finance/transactions','/finance/reports','/finance/settings','/finance/settings/trash')+ (('/finance/settings/categories','/finance/settings/tags') if daily else ()):
        code,_,body=old.probe(path)
        assert code==200 and body==(runtime/'dist-ios-pwa/index.html').read_bytes()
    for path in ('/api/ledger/portal/settings','/api/ledger/portal/trash',
                 '/api/ledger/portal/report?from=2026-11-01&to=2026-11-30',
                 '/api/ledger/portal/transactions/1/history'):
        code,headers,body=old.probe(path)
        assert code==401 and json.loads(body)['error']['code']=='AUTH_EXPIRED'
        assert headers['cache-control']=='private, no-store'
    if daily:
        code,headers,body=old.probe('/api/ledger/portal/metadata')
        assert code==401 and json.loads(body)['error']['code']=='AUTH_EXPIRED'
        assert headers['cache-control']=='private, no-store'
    if (runtime/'finance_core/accounts_write.py').is_file():
        for path in ('/finance/settings/accounts','/finance/settings/accounts/opening','/finance/reconcile'):
            code,_,body=old.probe(path)
            assert code==200 and body==(runtime/'dist-ios-pwa/index.html').read_bytes()
        code,headers,body=old.probe('/api/ledger/portal/accounts')
        assert code==401 and json.loads(body)['error']['code']=='AUTH_EXPIRED'
        assert headers['cache-control']=='private, no-store'

    if (runtime/'finova_v2/search.py').is_file():
        for name in ('search','export'):
            code,headers,body=old.probe('/api/ledger/portal/'+name+'?from=2026-11-01&to=2026-11-30')
            assert code==401 and json.loads(body)['error']['code']=='AUTH_EXPIRED'
            assert headers['cache-control']=='private, no-store'


    if (runtime/'finova_bridge/templates.py').is_file():
        code,_,body=old.probe('/finance/settings/templates')
        assert code==200 and body==(runtime/'dist-ios-pwa/index.html').read_bytes()
        for path in ('templates','suggestions?q=fixture&type=expense&limit=5'):
            code,headers,body=old.probe('/api/ledger/portal/'+path)
            assert code==401 and json.loads(body)['error']['code']=='AUTH_EXPIRED'
            assert headers['cache-control']=='private, no-store'


    if (runtime/'finova_bridge/account_tools.py').is_file():
        code,_,body=old.probe('/finance/settings/accounts/tools')
        assert code==200 and body==(runtime/'dist-ios-pwa/index.html').read_bytes()
        for path,method in (('balance-series?account=fixture&from=2026-11-01&to=2026-11-30','GET'),('opening-batch/preview','POST'),('opening-batch/confirm','POST'),('accounts/impact','POST')):
            code,headers,body=old.probe('/api/ledger/portal/'+path,method)
            # Anonymous POSTs lack the mandatory origin/CSRF envelope and
            # must be rejected before authentication or body/DB access.
            assert code==(401 if method=='GET' else 403)
            assert json.loads(body)['error']['code']==('AUTH_EXPIRED' if method=='GET' else 'FORBIDDEN')
            assert headers['cache-control']=='private, no-store'


    if (runtime/'finova_bridge/account_cleanup.py').is_file():
        code,_,body=old.probe('/finance/settings/accounts/cleanup')
        assert code==200 and body==(runtime/'dist-ios-pwa/index.html').read_bytes()
        code,headers,body=old.probe('/api/ledger/portal/account-operations')
        assert code==401 and json.loads(body)['error']['code']=='AUTH_EXPIRED'
        assert headers['cache-control']=='private, no-store'
        for action in ('preview','confirm'):
            code,headers,body=old.probe('/api/ledger/portal/account-cleanup/'+action,'POST')
            assert code==403 and json.loads(body)['error']['code']=='FORBIDDEN'
            assert headers['cache-control']=='private, no-store'
    if (runtime/'finova_bridge/bulk_edit.py').is_file():
        for action in ('preview','confirm'):
            code,headers,body=old.probe('/api/ledger/portal/bulk-edit/'+action,'POST')
            assert code==403 and json.loads(body)['error']['code']=='FORBIDDEN'
            assert headers['cache-control']=='private, no-store'
    if (runtime/'finova_bridge/category_structure.py').is_file():
        code,headers,body=old.probe('/api/ledger/portal/categories/structure','POST')
        assert code==403 and json.loads(body)['error']['code']=='FORBIDDEN'
        assert headers['cache-control']=='private, no-store'
    if (runtime/'finova_bridge/organization.py').is_file():
        for path,method in (('organization','GET'),('organization/preview','POST'),('organization/confirm','POST')):
            code,headers,body=old.probe('/api/ledger/portal/'+path,method)
            assert code==(401 if method=='GET' else 403)
            assert json.loads(body)['error']['code']==('AUTH_EXPIRED' if method=='GET' else 'FORBIDDEN')
            assert headers['cache-control']=='private, no-store'
    if (runtime/'finova_bridge/card_statements.py').is_file():
        shell=(runtime/'dist-ios-pwa/index.html').read_bytes()
        for path in ('card-statements','exchange'):
            code,_,body=old.probe('/finance/settings/'+path)
            assert code==200 and body==shell
        for path,method in (('cards','GET'),('card-statement?account=fixture&month=2026-12','GET'),('fx','GET'),
                            ('cards/refund','POST'),('cards/import','POST'),('fx/account','POST'),('fx/confirm','POST')):
            code,headers,body=old.probe('/api/ledger/portal/'+path,method)
            assert code==(401 if method=='GET' else 403)
            assert json.loads(body)['error']['code']==('AUTH_EXPIRED' if method=='GET' else 'FORBIDDEN')
            assert headers['cache-control']=='private, no-store'
    if (runtime/'finova_bridge/planning.py').is_file():
        code,_,body=old.probe('/finance/planning')
        assert code==200 and body==(runtime/'dist-ios-pwa/index.html').read_bytes()
        for path,method in (('planning','GET'),('budget?month=2026-12&currency=TWD','GET'),
                            ('planning/budget','POST'),('planning/project','POST'),('planning/goal-entry','POST'),
                            ('planning/rule-confirm','POST')):
            code,headers,body=old.probe('/api/ledger/portal/'+path,method)
            assert code==(401 if method=='GET' else 403)
            assert json.loads(body)['error']['code']==('AUTH_EXPIRED' if method=='GET' else 'FORBIDDEN')
            assert headers['cache-control']=='private, no-store'
    if (runtime/'finova_bridge/obligations.py').is_file():
        code,_,body=old.probe('/finance/settings/receivables')
        assert code==200 and body==(runtime/'dist-ios-pwa/index.html').read_bytes()
        for path,method in (('record-extras?id=1','GET'),('receipt-photo?id=1&photo=fixture','GET'),
                            ('obligations','GET'),('reminders','GET'),('trash-schedule','GET'),
                            ('record-extras/attachment','POST'),('obligations/settle','POST'),('organization/schedule','POST')):
            code,headers,body=old.probe('/api/ledger/portal/'+path,method)
            assert code==(401 if method=='GET' else 403)
            assert json.loads(body)['error']['code']==('AUTH_EXPIRED' if method=='GET' else 'FORBIDDEN')
            assert headers['cache-control']=='private, no-store'


def verify_search_proof(runtime,proof):
    if not (runtime/'finova_v2/search.py').is_file():return
    assert proof['core_tests']>=353 and proof['unit_tests']>=58
    for engine in ('chromium','webkit'):
        evidence=proof['engines'][engine]
        assert evidence['phases']>=19 and evidence['search_batch']
        assert evidence['export_all_pages'] and evidence['report_drilldown'] and evidence['search_ledger_unchanged']
        assert all(evidence[k] for k in ('cross_day_dom_sort','sorted_page_append','negative_net','csv_download_parsed'))


def verify_efficiency_proof(runtime,proof):
    if not (runtime/'finova_bridge/templates.py').is_file():return
    assert proof['core_tests']>=385 and proof['unit_tests']>=62
    for engine in ('chromium','webkit'):
        evidence=proof['engines'][engine]
        assert evidence['phases']>=20 and evidence['efficiency_batch']
        assert all(evidence[k] for k in ('suggestions','template_create','lost_template_ack_same_key','apply_before_save','offline_template_entry','session_persistence','template_update','open_amount','template_delete'))


def verify_account_tools_proof(runtime,proof):
    if not (runtime/'finova_bridge/account_tools.py').is_file():return
    assert proof['core_tests']>=421 and proof['unit_tests']>=69
    for engine in ('chromium','webkit'):
        evidence=proof['engines'][engine]
        assert evidence['phases']>=21 and evidence['account_tools_batch']
        assert all(evidence[k] for k in ('range_query','unknown_anchor','negative_balance','chart_unknown_gap','batch_preview','explicit_confirm','lost_batch_ack_same_key','input_invalidates_preview','impact_readonly','offline_disabled','logout_deep_link_locked','no_financial_rows'))


def verify_cleanup_proof(runtime,proof):
    if not (runtime/'finova_bridge/account_cleanup.py').is_file():return
    assert proof['core_tests']>=458 and proof['unit_tests']>=79
    for engine in ('chromium','webkit'):
        evidence=proof['engines'][engine]
        assert evidence['phases']>=22 and evidence['account_cleanup_batch']
        assert all(evidence[k] for k in ('empty_preview','typed_confirmation','lost_cleanup_ack_same_key','empty_restore','merge_preview','merge_preserves_ids','merge_restore','changed_restore_refused','blocked_dependencies','no_financial_rows','offline_disabled','logout_deep_link_locked'))
        if (runtime/'finova_bridge/account_merge.py').is_file():
            assert all(evidence['advanced_merge'][key] for key in
                       ('opening_combined','alias_preserved','transfer_fee_group','self_transfer_refused','restored_openings'))
            if "'merge-aligned'" in (runtime/'finova_bridge/account_cleanup.py').read_text():
                assert all(evidence['aligned_merge'][key] for key in ('boundary_preview','movement','history_scope','restored'))
            if "'merge-single'" in (runtime/'finova_bridge/account_cleanup.py').read_text():
                assert all(evidence['single_merge'][key] for key in ('signed_input','confirmed_date','unknown_restored'))
        if (runtime/'finova_bridge/category_structure.py').is_file():
            assert all(evidence['category_structure'][key] for key in ('promoted','reparented','sorted','same_id'))
        if (runtime/'finova_bridge/organization.py').is_file():
            assert proof['core_tests']>=509
            assert all(evidence['reference_merge'][key] for key in ('preview_references','restored_references'))
            assert all(evidence['organization'][key] for key in
                       ('category_merge','purge_preview','typed_confirmation','bulk_undo','changed_undo_refused'))
        if (runtime/'finova_bridge/account_delete.py').is_file():
            assert all(evidence['account_delete'][key] for key in
                       ('whole_group','counterparty_preview','expense_summary','restore_original_ids','expiry_partition'))
        if (runtime/'finova_bridge/bulk_edit.py').is_file():
            assert all(evidence['bulk_edit'][key] for key in
                       ('category','add_tag','remove_tag','selected_only','lost_ack_same_key'))
            if 'bulk_financial=True' in (runtime/'finova_v2/projection.py').read_text():
                assert all(evidence['bulk_financial'][key] for key in
                           ('select_and_clear','move_account','delete_preview','restore_ids','totals'))


def main():
    p=ArgumentParser(description=__doc__,allow_abbrev=False)
    p.add_argument('--candidate',type=Path,required=True);p.add_argument('--pin',required=True)
    p.add_argument('--baseline',type=Path,required=True);p.add_argument('--baseline-pin',required=True)
    p.add_argument('--apply',action='store_true')
    a=p.parse_args();root=old.workdir()
    candidate,base=a.candidate.absolute(),a.baseline.absolute()
    for item,pin in ((candidate,a.pin),(base,a.baseline_pin)):
        assert item.resolve(strict=True)==item and item.parent==root/'.finova-integration'
        verify_artifact(item,pin)
    meta=json.loads((candidate/'candidate.json').read_text())
    assert meta['schema_version']==2 and meta['schema_preserving'] is True
    assert meta['predecessor_manifest_sha256']==a.baseline_pin
    assert old.files(old.LIVE)==old.files(base/'runtime')
    runtime=candidate/'runtime'
    for name,digest in meta['protected_backend_sha256'].items():
        assert old.sha(old.LIVE/name)==old.sha(runtime/name)==digest
    before=old.state();pid=int(before['MainPID'])
    assert before['ActiveState']=='active' and before['SubState']=='running' and pid>0
    writes=old.marker_enabled();route=old.route();identity=ledger_state()
    old.verify_served(old.LIVE,writes,True)
    if not a.apply:
        print(json.dumps({'preflight':'pass','schema_version':2,'database_changed':False,
                          'candidate_manifest_sha256':a.pin,'writes':writes}));return
    proof=json.loads((candidate/'verification.json').read_text())
    assert proof['runtime_sha256']==old.files(runtime)
    assert proof['fallback_sha256']==old.files(candidate/'fallback')
    assert proof['unit_tests']>=37 and proof['core_tests']>=263 and proof['runtime_tests']>=10
    for engine in ('chromium','webkit'):
        evidence=proof['engines'][engine]
        assert evidence['portal_batch'] and evidence['phases']>=16 and evidence['home_refresh_after_create']
        assert evidence['income_bank'] and evidence['offline_cold_locked']
        assert evidence['static_entries']==11 and evidence['compatible_fallback']
        if (runtime/'finance_core/metadata_write.py').is_file():
            assert proof['unit_tests']>=40 and proof['core_tests']>=289
            assert evidence['phases']>=17 and evidence['daily_batch']
            assert evidence['transfer_fee_group_lifecycle'] and evidence['lost_transfer_ack_same_key']
        if (runtime/'finance_core/accounts_write.py').is_file():
            assert proof['unit_tests']>=44 and proof['core_tests']>=323
            assert evidence['phases']>=18 and evidence['accounts_batch']
            assert evidence['opening_preview'] and evidence['reconcile_adjustment'] and evidence['lost_account_ack_same_key']
    verify_search_proof(runtime,proof)
    verify_efficiency_proof(runtime,proof)
    verify_account_tools_proof(runtime,proof)
    verify_cleanup_proof(runtime,proof)
    if (runtime/'finova_bridge/card_statements.py').is_file():
        assert proof['core_tests']>=514
        for engine in ('chromium','webkit'):
            evidence=proof['engines'][engine]
            assert evidence['phases']>=23
            assert all(evidence['card_fx'][key] for key in ('charge','linked_refund','duplicate_csv','matched_and_finalized',
                       'split_payment','fx_account','fx_quote','original_currencies','group_lifecycle','logout_locked'))
    if (runtime/'finova_bridge/planning.py').is_file():
        assert proof['core_tests']>=522
        for engine in ('chromium','webkit'):
            evidence=proof['engines'][engine]
            assert evidence['phases']>=24
            assert all(evidence['planning'][key] for key in ('budget','rolled_setting','cross_month_add','project_expense','project_excluded',
                'project_search','manual_goal','linked_goal','recurring_confirmation','recurring_budget_once','logout_locked'))
    projection=runtime/'finova_v2/projection.py'
    if projection.is_file() and 'foreign_cashflow=True' in projection.read_text():
        assert proof['core_tests']>=529
        for engine in ('chromium','webkit'):
            evidence=proof['engines'][engine]
            assert evidence['phases']>=25 and evidence['card_fx']['mapped_headers']
            assert all(evidence['foreign'][key] for key in ('template','original_amount','original_balance','shortcuts','recurring',
                'budget','report','bulk_original_amount','bulk_restore','category_budgets','category_relationships','logout_locked'))
    if (runtime/'finova_bridge/obligations.py').is_file():
        assert proof['core_tests']>=536
        for engine in ('chromium','webkit'):
            evidence=proof['engines'][engine]
            assert evidence['phases']>=26
            assert all(evidence['completion'][key] for key in ('metadata','receipt_upload','receipt_read','obligation',
                'partial_settlement','currency_report','readonly_drilldown','reminder_preferences',
                'group_purge_preview','schedule_opt_in','logout_locked'))
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    receipt=root/'.finova-integration'/('activation-owner-update-'+stamp);receipt.mkdir(mode=0o700)
    (receipt/'route-before.json').write_text(json.dumps(route,sort_keys=True))
    shutil.copyfile('/etc/systemd/system/'+old.UNIT,receipt/old.UNIT)
    stage=old.ROOT/('runtime.next-owner-'+stamp);backup=old.ROOT/('runtime.before-owner-'+stamp)
    stage_copy(runtime,stage)
    switched=False
    try:
        assert old.state()==before and old.route()==route and ledger_state()==identity
        if writes:old.run('rm','--',old.MARKER,sudo=True)
        old.run('systemctl','kill','--kill-who=main','--signal=SIGUSR1',old.UNIT,sudo=True)
        deadline=time.monotonic()+15
        while 'FINOVA_WEB_OFF_DRAINED' not in old.logs(pid):
            assert time.monotonic()<deadline and int(old.state()['MainPID'])==pid
            time.sleep(.15)
        old.run('systemctl','stop',old.UNIT,sudo=True)
        assert old.state()['ActiveState']=='inactive'
        old.run('mv','--',old.LIVE,backup,sudo=True)
        old.run('mv','--',stage,old.LIVE,sudo=True);switched=True
        off_pid=old.start(False)
        assert old.files(old.LIVE)==old.files(runtime) and ledger_state()==identity
        verify_portal(old.LIVE,False)
        final_pid=off_pid
        if writes:
            rearm(receipt,stamp);old.run('systemctl','stop',old.UNIT,sudo=True)
            final_pid=old.start(True);verify_portal(old.LIVE,True)
        assert old.route()==route and ledger_state()==identity
        result={'result':'activated','schema_version':2,'schema_changed':False,'ledger_restored':False,
                'candidate_manifest_sha256':a.pin,'previous_pid':pid,'off_verification_pid':off_pid,
                'final_pid':final_pid,'previous_runtime':str(backup),'same_ledger_inode':True,
                'route_unchanged':True,'writes_restored':writes,'production_test_transactions':0,
                'real_device_and_owner_transaction':'not tested','independent_review':'not claimed'}
        (receipt/'activation.json').write_text(json.dumps(result,sort_keys=True,indent=2)+'\n')
        print(json.dumps(result))
    except BaseException:
        if old.MARKER.exists():old.run('rm','--',old.MARKER,sudo=True)
        old.run('systemctl','stop',old.UNIT,sudo=True)
        if backup.exists():
            if old.LIVE.exists():old.run('mv','--',old.LIVE,old.ROOT/('runtime.failed-owner-'+stamp),sudo=True)
            old.run('mv','--',backup,old.LIVE,sudo=True)
        assert old.files(old.LIVE)==old.files(base/'runtime') and ledger_state()==identity
        fallback_pid=old.start(False);old.verify_served(old.LIVE,False,True)
        (receipt/'failure.json').write_text(json.dumps({'result':'previous-v2-off','pid':fallback_pid,
            'ledger_restored':False,'schema_changed':False},sort_keys=True)+'\n')
        raise


if __name__=='__main__':main()
