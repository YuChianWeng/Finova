"""Activate the tested v2 owner runtime with one verified structural transition.

Default: read-only preflight. --apply stages both the release and a schema-2
compatible fallback, drains web writes, backs up/migrates through the fixed
operator and starts OFF. It never restores a DB or inserts test transactions.
"""
from argparse import ArgumentParser
from datetime import datetime,timezone
from pathlib import Path
import json
import shutil
import time

import deploy_portal as old


def verify_artifact(candidate,pin):
    assert old.sha(candidate/'SHA256SUMS')==pin
    expected={}
    for line in (candidate/'SHA256SUMS').read_text().splitlines():
        digest,name=line.split('  ',1)
        p=candidate/name
        assert p.resolve(strict=True).is_relative_to(candidate) and old.sha(p)==digest
        expected[name]=digest
    actual=old.files(candidate)
    actual.pop('SHA256SUMS')
    assert actual==expected


def stage_copy(source,dest):
    assert not dest.exists()
    old.run('cp','-R','--',source,dest,sudo=True)
    old.run('chown','-R','root:ubuntu',dest,sudo=True)
    old.run('find',dest,'-type','d','-exec','chmod','0750','{}','+',sudo=True)
    old.run('find',dest,'-type','f','-exec','chmod','0640','{}','+',sudo=True)
    assert old.files(source)==old.files(dest)
    result=json.loads(old.run(old.PYTHON,'-IBS',dest/'launch.py','--check-bundle'))
    assert result['credentials_read'] is False and result['database_read'] is False


def schema_version():
    script="""import sqlite3
c=sqlite3.connect('file:/home/ubuntu/data/finance/finance.db?mode=ro',uri=True)
c.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE,True)
c.execute('PRAGMA query_only=ON')
print(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
c.close()
"""
    return old.run(old.PYTHON,'-IBS','-c',script).decode().strip()


def rearm(directory,stamp):
    marker=directory/'write-marker'
    marker.write_bytes(b'FINOVA_V1_WRITES_ON\n')
    temporary=old.MARKER.with_name('write.v2-'+stamp)
    assert not old.MARKER.exists() and not temporary.exists()
    old.run('install','-o','root','-g','root','-m','0644',marker,temporary,sudo=True)
    old.run('mv','-T','--',temporary,old.MARKER,sudo=True)
    marker.unlink()


def main():
    p=ArgumentParser(description=__doc__,allow_abbrev=False)
    p.add_argument('--candidate',type=Path,required=True)
    p.add_argument('--pin',required=True)
    p.add_argument('--baseline',type=Path,required=True)
    p.add_argument('--baseline-pin',required=True)
    p.add_argument('--apply',action='store_true')
    args=p.parse_args()
    root=old.workdir()
    candidate,base=args.candidate.absolute(),args.baseline.absolute()
    for path in (candidate,base):
        assert path.resolve(strict=True)==path and path.parent==root/'.finova-integration'
    verify_artifact(candidate,args.pin)
    verify_artifact(base,args.baseline_pin)
    runtime,fallback=candidate/'runtime',candidate/'fallback'
    metadata=json.loads((candidate/'candidate.json').read_text())
    assert metadata['kind']=='local-owner-v2-candidate' and metadata['schema_version']==2
    assert metadata['predecessor_manifest_sha256']==args.baseline_pin
    assert old.files(old.LIVE)==old.files(base/'runtime')
    for name,digest in metadata['protected_backend_sha256'].items():
        assert old.sha(old.LIVE/name)==old.sha(runtime/name)==old.sha(fallback/name)==digest
    assert (fallback/'launch.py').read_text()==(runtime/'launch.py').read_text().replace(
        'from finova_v2.runtime import','from finova_v2.compat_runtime import')
    for name,digest in old.files(runtime).items():
        if not name.startswith('dist-ios-pwa/') and name not in ('launch.py','finova_v1/pins.py'):
            assert old.sha(fallback/name)==digest
    before_state=old.state()
    assert before_state['ActiveState']=='active' and before_state['SubState']=='running'
    pid=int(before_state['MainPID'])
    writes=old.marker_enabled()
    route=old.route()
    old.verify_served(old.LIVE,writes,True)
    assert schema_version()=='1'
    operator=candidate/'operator/transition_v2.py'
    preflight=json.loads(old.run(old.PYTHON,'-IBS',operator,'--runtime',runtime))
    assert preflight['ready_for_rehearsal'] and preflight['unmapped_active_accounts']==0
    if not args.apply:
        print(json.dumps({'preflight':'pass','schema_version':1,'transactions':preflight['transactions'],
                          'data_rules':preflight['rules_before_minor_backfill'],
                          'candidate_manifest_sha256':args.pin,'writes':writes,'database_changed':False}));return
    verified=json.loads((candidate/'verification.json').read_text())
    assert verified['runtime_sha256']==old.files(runtime)
    assert verified['fallback_sha256']==old.files(fallback)
    assert verified['unit_tests']>=32 and verified['core_tests']>=230 and verified['runtime_tests']>=10
    for engine in ('chromium','webkit'):
        v=verified['engines'][engine]
        assert v['phases']>=14 and v['income_bank'] and v['compatible_fallback']
        assert v['offline_cold_locked'] and v['static_entries']==11
        assert v['operator_verified_backup'] and v['core_production_guard_retained']
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    receipt=root/'.finova-integration'/('activation-v2-'+stamp)
    receipt.mkdir(mode=0o700)
    (receipt/'route-before.json').write_text(json.dumps(route,sort_keys=True))
    (receipt/'preflight.json').write_text(json.dumps(preflight,sort_keys=True))
    shutil.copyfile('/etc/systemd/system/'+old.UNIT,receipt/old.UNIT)
    stage=old.ROOT/('runtime.next-v2-'+stamp)
    compat=old.ROOT/('runtime.compat-v2-'+stamp)
    backup=old.ROOT/('runtime.before-v2-'+stamp)
    stage_copy(runtime,stage)
    stage_copy(fallback,compat)
    migrated=None
    switched=False
    try:
        assert old.state()==before_state and old.route()==route
        if writes: old.run('rm','--',old.MARKER,sudo=True)
        old.run('systemctl','kill','--kill-who=main','--signal=SIGUSR1',old.UNIT,sudo=True)
        deadline=time.monotonic()+15
        while 'FINOVA_WEB_OFF_DRAINED' not in old.logs(pid):
            assert time.monotonic()<deadline and int(old.state()['MainPID'])==pid
            time.sleep(0.15)
        old.run('systemctl','stop',old.UNIT,sudo=True)
        assert old.state()['ActiveState']=='inactive'
        migrated=json.loads(old.run(old.PYTHON,'-IBS',operator,'--runtime',runtime,'--apply'))
        assert migrated['phase']=='committed' and migrated['backup_verified']
        assert migrated['original_rows_unchanged'] and migrated['conservation_unchanged']
        assert schema_version()=='2'
        (receipt/'migration.json').write_text(json.dumps(migrated,sort_keys=True,indent=2)+'\n')
        old.run('mv','--',old.LIVE,backup,sudo=True)
        old.run('mv','--',stage,old.LIVE,sudo=True)
        switched=True
        off_pid=old.start(False)
        assert old.files(old.LIVE)==old.files(runtime) and old.route()==route
        old.verify_served(old.LIVE,False,True)
        final_pid=off_pid
        if writes:
            rearm(receipt,stamp)
            old.run('systemctl','stop',old.UNIT,sudo=True)
            final_pid=old.start(True)
            old.verify_served(old.LIVE,True,True)
        assert old.route()==route and schema_version()=='2'
        result={'result':'activated','schema_version':2,'candidate_manifest_sha256':args.pin,
                'previous_pid':pid,'off_verification_pid':off_pid,'final_pid':final_pid,
                'writes_restored':writes,'same_origin':True,'route_unchanged':True,
                'original_rows_unchanged_during_migration':True,'backup_verified':True,
                'ledger_backup':migrated['backup'],'previous_v1_runtime':str(backup),
                'compatible_fallback_runtime':str(compat),'production_test_transactions':0,
                'real_device_and_owner_transaction':'not tested','independent_review':'not claimed'}
        (receipt/'activation.json').write_text(json.dumps(result,sort_keys=True,indent=2)+'\n')
        print(json.dumps(result))
    except BaseException:
        # A committed schema 2 is never rolled back to old data. Keep the
        # tested compatible program OFF, preserving all ledger transactions.
        if old.MARKER.exists(): old.run('rm','--',old.MARKER,sudo=True)
        old.run('systemctl','stop',old.UNIT,sudo=True)
        version=schema_version()
        if version=='2':
            failed=old.ROOT/('runtime.failed-v2-'+stamp)
            if old.LIVE.exists(): old.run('mv','--',old.LIVE,failed,sudo=True)
            old.run('cp','-a','--',compat,old.LIVE,sudo=True)
            fallback_pid=old.start(False)
            old.verify_served(old.LIVE,False,True)
            failure={'result':'compatible-fallback-off','schema_version':2,'pid':fallback_pid,
                     'database_restored':False,'compatible_runtime':str(compat)}
        else:
            assert version=='1'
            if not old.LIVE.exists() and backup.exists(): old.run('mv','--',backup,old.LIVE,sudo=True)
            assert old.files(old.LIVE)==old.files(base/'runtime')
            fallback_pid=old.start(False)
            failure={'result':'original-v1-off','schema_version':1,'pid':fallback_pid,'database_restored':False}
        (receipt/'failure.json').write_text(json.dumps(failure,sort_keys=True,indent=2)+'\n')
        raise


if __name__=='__main__': main()
