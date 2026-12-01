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
