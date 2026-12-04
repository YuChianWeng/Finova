"""Replace only the existing Finova runtime; default is a read-only preflight.

No credential access, ledger writes, migrations, route changes, or test entries.
--apply drains the exact service, preserves its current runtime, starts OFF,
checks trusted HTTPS bytes/anonymous denial, then restores its prior write state.
"""
from argparse import ArgumentParser
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import build_opener, ProxyHandler, HTTPSHandler, Request
from urllib.error import HTTPError
import hashlib
import json
import os
import shutil
import ssl
import stat
import subprocess
import time

from replay_portal import PREDECESSOR, lineage, sha, workdir
from local_config import authority, require_configured

UNIT = 'finova-instance.service'
ROOT = Path('/opt/finova-instance')
LIVE = ROOT/'runtime'
MARKER = Path('/run/finova-instance-control/write.enabled')
AUTHORITY = authority()
PYTHON = '/home/ubuntu/.hermes/tools/python-3.14.9+20261021-linux-arm64/bin/python3.14'
ENV = {'PATH':'/usr/bin:/bin', 'FINOVA_HTTPS_AUTHORITY':AUTHORITY, 'FINOVA_LOOPBACK_PORT':'18452'}
OPENER = build_opener(ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context()))


def run(*args, sudo=False, env=None):
    result = subprocess.run((['sudo','-n'] if sudo else [])+list(map(str,args)),
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=40, env=env)
    if result.returncode:
        raise RuntimeError('command failed: '+Path(str(args[0])).name)
    return result.stdout


def files(root):
    paths = list(root.rglob('*'))
    assert not any(p.is_symlink() for p in paths)
    return {str(p.relative_to(root)):sha(p) for p in paths if p.is_file()}


def state():
    data = run('systemctl','show',UNIT,'-p','MainPID','-p','ActiveState','-p','SubState').decode()
    return dict(line.split('=',1) for line in data.splitlines())


def route():
    require_configured()
    data = json.loads(run('tailscale','serve','status','--json'))
    assert data['TCP']['18450'] == {'HTTPS':True}
    owner = {'/': {'Proxy': 'http://127.0.0.1:18452'}}
    intake = {'/finova-intake': {'Proxy': 'http://127.0.0.1:18455/finova-intake'}}
    assert data['Web'][AUTHORITY] in ({'Handlers': owner}, {'Handlers': owner | intake})
    assert not data.get('AllowFunnel',{}).get(AUTHORITY,False)
    return data


def logs(pid):
    raw = run('journalctl','-u',UNIT,'_PID='+str(pid),'-o','json','--no-pager',sudo=True)
    return [json.loads(line).get('MESSAGE','') for line in raw.splitlines()]


def fingerprint():
    return json.loads(run(PYTHON,'-IBS',LIVE/'launch.py','--web-fingerprint',env=ENV))


def probe(path, method='GET'):
    require_configured()
    request = Request('https://'+AUTHORITY+path, method=method)
    try:
        result = OPENER.open(request,timeout=10)
    except HTTPError as error:
        result = error
    with result:
        return result.status, dict((k.lower(),v) for k,v in result.headers.items()), result.read()


def verify_served(runtime, writes, history_enabled=False):
    for name,digest in files(runtime/'dist-ios-pwa').items():
        code,headers,body = probe('/finance/'+name)
        assert code == 200 and hashlib.sha256(body).hexdigest() == digest
        assert headers['cache-control'] == 'no-store'
    for path in ('/finance/','/finance/accounts','/finance/new'):
        code,_,body = probe(path)
        assert code == 200 and body == (runtime/'dist-ios-pwa/index.html').read_bytes()
    for path,expected in (('/api/ledger/catalog',401),('/api/ledger/not-an-endpoint',404)):
        code,headers,body = probe(path)
        assert code == expected and json.loads(body)['version'] == 1
        assert headers['cache-control'] == 'private, no-store'
        assert not any(k.startswith('access-control-') or k == 'set-cookie' for k in headers)
    if history_enabled:
        for path in ('/api/ledger/capabilities','/api/ledger/history?from=2026-11-01&to=2026-11-30'):
            code,headers,body = probe(path)
            assert code == 401 and json.loads(body)['error']['code'] == 'AUTH_EXPIRED'
            assert headers['cache-control'] == 'private, no-store'
    code,headers,_ = probe('/api/ledger/transactions','OPTIONS')
    assert code == 405 and headers['allow'] == ('GET, POST' if writes else 'GET')


def marker_enabled():
    if not MARKER.exists():
        return False
    entry = MARKER.lstat()
    assert stat.S_ISREG(entry.st_mode) and entry.st_uid == 0 and entry.st_nlink == 1
    assert MARKER.read_bytes() == b'FINOVA_V1_WRITES_ON\n'
    return True


def start(writes):
    run('systemctl','start',UNIT,sudo=True)
    deadline = time.monotonic()+12
    while time.monotonic() < deadline:
        current = state()
        if current['ActiveState'] == 'active' and int(current['MainPID']):
            pid = int(current['MainPID'])
            if f'FINOVA_READY loopback_port=18452 writes={"on" if writes else "off"}' in logs(pid):
                return pid
        time.sleep(0.2)
    raise RuntimeError('new service did not become ready')


def main():
    parser = ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument('--candidate',type=Path,required=True)
    parser.add_argument('--pin',required=True)
    parser.add_argument('--baseline',type=Path)
    parser.add_argument('--baseline-pin')
    parser.add_argument('--apply',action='store_true')
    args = parser.parse_args()
    root = workdir()
    lineage()
    candidate = args.candidate.absolute()
    assert candidate.resolve(strict=True) == candidate and candidate.parent == root/'.finova-integration'
    assert sha(candidate/'SHA256SUMS') == args.pin
    for line in (candidate/'SHA256SUMS').read_text().splitlines():
        digest,name = line.split('  ',1)
        path = candidate/name
        assert path.resolve(strict=True).is_relative_to(candidate) and sha(path) == digest
    runtime = candidate/'runtime'
    baseline = PREDECESSOR
    if args.baseline:
        baseline = args.baseline.absolute()
        assert baseline.resolve(strict=True) == baseline and baseline.parent == root/'.finova-integration'
        assert args.baseline_pin and sha(baseline/'SHA256SUMS') == args.baseline_pin
        for line in (baseline/'SHA256SUMS').read_text().splitlines():
            expected,name = line.split('  ',1)
            path = baseline/name
            assert path.resolve(strict=True).is_relative_to(baseline) and sha(path) == expected
    assert files(LIVE) == files(baseline/'runtime'), 'installed baseline drift'
    metadata = json.loads((candidate/'candidate.json').read_text())
    assert metadata['predecessor_manifest_sha256'] == sha(baseline/'SHA256SUMS')
    backend_changes = set(metadata.get('backend_changes',[]))
    assert backend_changes <= {'finova_v1/http.py','finova_v1/history.py'}
    assert (runtime/'finova_v1/pins.py').read_text().split('ASSET_SHA256 = ')[0] == (LIVE/'finova_v1/pins.py').read_text().split('ASSET_SHA256 = ')[0]
    for name,digest in files(LIVE).items():
        if not name.startswith('dist-ios-pwa/') and name != 'finova_v1/pins.py':
            if name not in backend_changes:
                assert sha(runtime/name) == digest
    old_backend = {n for n in files(LIVE) if not n.startswith('dist-ios-pwa/')}
    new_backend = {n for n in files(runtime) if not n.startswith('dist-ios-pwa/')}
    assert old_backend <= new_backend and new_backend-old_backend <= {'finova_v1/history.py'}
    history_enabled = 'finova_v1/history.py' in new_backend
    current = state()
    assert current['ActiveState'] == 'active' and current['SubState'] == 'running'
    old_pid = int(current['MainPID'])
    previous_writes = marker_enabled()
    assert f'FINOVA_READY loopback_port=18452 writes={"on" if previous_writes else "off"}' in logs(old_pid)
    previous_route = route()
    before = fingerprint()
    verify_served(LIVE,previous_writes)
    if not args.apply:
        print(json.dumps({'preflight':'pass','pid':old_pid,'writes':previous_writes,
                          'candidate_manifest_sha256':args.pin,'backend_changes':sorted(backend_changes),'production_probe':'anonymous reads only'}))
        return
    verification = json.loads((candidate/'verification.json').read_text())
    assert verification['runtime_sha256'] == files(runtime)
    assert verification['unit_tests'] >= 30
    assert all(verification['engines'][name]['offline_cold_locked'] and verification['engines'][name]['static_entries'] == 11
               for name in ('chromium','webkit'))
    if backend_changes:
        assert verification.get('runtime_tests',0) >= 10
        assert all(verification['engines'][name].get('history_verified') for name in ('chromium','webkit'))
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    receipt_dir = root/'.finova-integration'/('activation-'+stamp)
    receipt_dir.mkdir(mode=0o700)
    shutil.copyfile('/etc/systemd/system/'+UNIT,receipt_dir/UNIT)
    (receipt_dir/'route-before.json').write_text(json.dumps(previous_route,sort_keys=True))
    (receipt_dir/'fingerprint-before.json').write_text(json.dumps(before,sort_keys=True))
    backup,stage = ROOT/('runtime.rollback-portal-'+stamp),ROOT/('runtime.next-portal-'+stamp)
    assert not backup.exists() and not stage.exists()
    # Stage and verify the entire package before interrupting the working site.
    run('cp','-R','--',runtime,stage,sudo=True)
    run('chown','-R','root:ubuntu',stage,sudo=True)
    run('find',stage,'-type','d','-exec','chmod','0750','{}','+',sudo=True)
    run('find',stage,'-type','f','-exec','chmod','0640','{}','+',sudo=True)
    assert files(stage) == files(runtime)
    switched = False
    try:
        assert state() == current and route() == previous_route
        if previous_writes:
            run('rm','--',MARKER,sudo=True)
        run('systemctl','kill','--kill-who=main','--signal=SIGUSR1',UNIT,sudo=True)
        deadline = time.monotonic()+15
        while 'FINOVA_WEB_OFF_DRAINED' not in logs(old_pid):
            assert time.monotonic() < deadline and int(state()['MainPID']) == old_pid
            time.sleep(0.15)
        drained = fingerprint()
        assert fingerprint() == drained
        (receipt_dir/'fingerprint-drained.json').write_text(json.dumps(drained,sort_keys=True))
        run('systemctl','stop',UNIT,sudo=True)
        assert state()['ActiveState'] == 'inactive'
        run('mv','--',LIVE,backup,sudo=True)
        switched = True
        run('mv','--',stage,LIVE,sudo=True)
        off_pid = start(False)
        assert files(LIVE) == files(runtime) and route() == previous_route and fingerprint() == drained
        verify_served(LIVE,False,history_enabled)
        final_pid = off_pid
        if previous_writes:
            marker = receipt_dir/'write-marker'
            marker.write_bytes(b'FINOVA_V1_WRITES_ON\n')
            temporary = MARKER.with_name('write.portal-'+stamp)
            assert not MARKER.exists() and not temporary.exists()
            run('install','-o','root','-g','root','-m','0644',marker,temporary,sudo=True)
            run('mv','-T','--',temporary,MARKER,sudo=True)
            marker.unlink()
            run('systemctl','stop',UNIT,sudo=True)
            final_pid = start(True)
            verify_served(LIVE,True,history_enabled)
        assert route() == previous_route
        receipt = {'result':'activated','candidate_manifest_sha256':args.pin,'previous_pid':old_pid,
                   'baseline_manifest_sha256':sha(baseline/'SHA256SUMS'),'backend_changes':sorted(backend_changes),
                   'off_verification_pid':off_pid,'final_pid':final_pid,'writes_restored':previous_writes,
                   'rollback_runtime':str(backup),'same_origin':True,'route_unchanged':True,
                   'ledger_fingerprint_unchanged_during_replacement':True,'production_test_transactions':0,
                   'real_device_and_owner_transaction':'not tested','independent_review':'not claimed'}
        (receipt_dir/'activation.json').write_text(json.dumps(receipt,indent=2,sort_keys=True)+'\n')
        print(json.dumps(receipt))
    except BaseException:
        # Remain OFF on any uncertain outcome; preserve both runtime packages.
        if MARKER.exists():
            run('rm','--',MARKER,sudo=True)
        run('systemctl','stop',UNIT,sudo=True)
        if switched:
            if LIVE.exists():
                run('mv','--',LIVE,ROOT/('runtime.failed-portal-'+stamp),sudo=True)
            run('mv','--',backup,LIVE,sudo=True)
        start(False)
        (receipt_dir/'failed.json').write_text(json.dumps({'result':'failed; original runtime restored OFF','switched':switched}))
        raise


if __name__ == '__main__':
    main()
