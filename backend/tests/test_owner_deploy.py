"""Program-only deployment order and recovery, with a wholly fictional host."""
from pathlib import Path
import importlib
import json
import shutil
import sys

import pytest

ROOT=Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('shortcut', [False, True])
def test_route_accepts_only_the_pinned_private_handlers(monkeypatch, shortcut):
    monkeypatch.syspath_prepend(str(ROOT/'scripts/verify-portal'))
    deployment = importlib.import_module('deploy_portal')
    monkeypatch.setattr(deployment, 'require_configured', lambda: None)
    authority = deployment.AUTHORITY
    handlers = {'/': {'Proxy': 'http://127.0.0.1:18452'}}
    if shortcut:
        handlers['/finova-intake'] = {'Proxy': 'http://127.0.0.1:18455/finova-intake'}
    config = {'TCP': {'18450': {'HTTPS': True}}, 'Web': {authority: {'Handlers': handlers}}}
    monkeypatch.setattr(deployment, 'run', lambda *args: json.dumps(config).encode())

    assert deployment.route() == config

    config['AllowFunnel'] = {authority: True}
    with pytest.raises(AssertionError):
        deployment.route()
    config.pop('AllowFunnel')

    handlers['/finova-intake'] = {'Proxy': 'http://127.0.0.1:18456/finova-intake'}
    with pytest.raises(AssertionError):
        deployment.route()


@pytest.mark.parametrize('failure',[None,'off-verification','second-rename','missing-daily-evidence','missing-accounts-evidence'])
def test_owner_program_update_preserves_ledger_and_recovers_off(tmp_path,monkeypatch,failure):
    sys.path.insert(0,str(ROOT/'scripts/verify-portal'))
    try:app=importlib.import_module('deploy_owner_update')
    finally:sys.path.pop(0)
    old=app.old
    work=tmp_path/'workspace';work.mkdir()
    artifact=work/'.finova-integration';artifact.mkdir()
    base=artifact/'base';base.mkdir();(base/'runtime').mkdir()
    candidate=artifact/'candidate';candidate.mkdir();(candidate/'runtime').mkdir()
    (candidate/'fallback').mkdir()
    for directory,value in [(base/'runtime','old'),(candidate/'runtime','new'),(candidate/'fallback','fallback')]:
        (directory/'program.py').write_text(value)
        (directory/'protected.py').write_text('unchanged')
    for directory in (candidate/'runtime',candidate/'fallback'):
        (directory/'finance_core').mkdir();(directory/'finance_core/metadata_write.py').write_text('synthetic module marker')
        (directory/'finance_core/accounts_write.py').write_text('synthetic accounts marker')
    host=tmp_path/'host';host.mkdir()
    live=host/'runtime';shutil.copytree(base/'runtime',live)
    marker=host/'write.enabled';marker.write_bytes(b'FINOVA_V1_WRITES_ON\n')
    ledger=host/'fictional-ledger';ledger.write_bytes(b'synthetic transactions retained')
    before_inode=ledger.stat().st_ino
    meta={'schema_version':2,'schema_preserving':True,'predecessor_manifest_sha256':'baseline',
          'protected_backend_sha256':{'protected.py':old.sha(live/'protected.py')}}
    (candidate/'candidate.json').write_text(json.dumps(meta))
    evidence={'runtime_sha256':old.files(candidate/'runtime'),'fallback_sha256':old.files(candidate/'fallback'),
              'unit_tests':44,'core_tests':324,'runtime_tests':10,
              'engines':{engine:{'portal_batch':True,'phases':18,'home_refresh_after_create':True,'income_bank':True,
                 'offline_cold_locked':True,'static_entries':11,'compatible_fallback':True,'daily_batch':failure!='missing-daily-evidence',
                 'transfer_fee_group_lifecycle':True,'lost_transfer_ack_same_key':True,
                 'accounts_batch':failure!='missing-accounts-evidence','opening_preview':True,'reconcile_adjustment':True,'lost_account_ack_same_key':True} for engine in ('chromium','webkit')}}
    (candidate/'verification.json').write_text(json.dumps(evidence))
    events=[];state={'ActiveState':'active','SubState':'running','MainPID':'100'}
    failed=False
    def run(*args,**kw):
        nonlocal failed
        args=tuple(map(str,args));events.append(args)
        if args[:2]==('systemctl','stop'):
            state.update(ActiveState='inactive',SubState='dead',MainPID='0')
        elif args[0]=='rm':Path(args[-1]).unlink()
        elif args[0]=='mv':
            if failure=='second-rename' and '.next-owner-' in args[-2] and not failed:
                failed=True;raise RuntimeError('synthetic rename failure')
            Path(args[-2]).rename(args[-1])
        elif args[0]=='install':shutil.copyfile(args[-2],args[-1])
        return b''
    def start(writes):
        assert writes==marker.exists()
        events.append(('start',writes));state.update(ActiveState='active',SubState='running',MainPID='101' if not writes else '102')
        return int(state['MainPID'])
    def verify(runtime,writes):
        events.append(('verify',writes))
        if failure=='off-verification':raise RuntimeError('synthetic HTTPS failure')
    monkeypatch.setattr(old,'ROOT',host);monkeypatch.setattr(old,'LIVE',live);monkeypatch.setattr(old,'MARKER',marker)
    monkeypatch.setattr(old,'workdir',lambda:work);monkeypatch.setattr(old,'state',lambda:dict(state))
    monkeypatch.setattr(old,'marker_enabled',lambda:marker.exists());monkeypatch.setattr(old,'route',lambda:{'exact':'same'})
    monkeypatch.setattr(old,'logs',lambda pid:['FINOVA_WEB_OFF_DRAINED']);monkeypatch.setattr(old,'run',run)
    monkeypatch.setattr(old,'start',start);monkeypatch.setattr(old,'verify_served',lambda *a:None)
    monkeypatch.setattr(app,'verify_portal',verify)
    monkeypatch.setattr(app,'ledger_state',lambda:{'schema_version':'2','inode':before_inode,'query_only':1})
    monkeypatch.setattr(app,'verify_artifact',lambda *a:None)
    monkeypatch.setattr(app,'stage_copy',lambda source,dest:shutil.copytree(source,dest))
    copy=shutil.copyfile
    def unit_copy(source,dest,*a,**kw):
        if str(source).startswith('/etc/systemd/system/'):
            Path(dest).write_text('synthetic unit');return dest
        return copy(source,dest,*a,**kw)
    monkeypatch.setattr(app.shutil,'copyfile',unit_copy)
    monkeypatch.setattr(sys,'argv',['deploy','--candidate',str(candidate),'--pin','candidate',
                                 '--baseline',str(base),'--baseline-pin','baseline','--apply'])
    if failure in ('missing-daily-evidence','missing-accounts-evidence'):
        with pytest.raises(AssertionError):app.main()
        assert (live/'program.py').read_text()=='old' and marker.exists() and events==[]
    elif failure:
        with pytest.raises(RuntimeError):app.main()
        assert (live/'program.py').read_text()=='old' and not marker.exists()
        assert events[-1]==('start',False)
    else:
        app.main()
        assert (live/'program.py').read_text()=='new' and marker.exists()
        starts=[event for event in events if event[0]=='start']
        assert starts==[('start',False),('start',True)]
        assert events.index(('verify',False))<events.index(('start',True))
    assert ledger.read_bytes()==b'synthetic transactions retained' and ledger.stat().st_ino==before_inode
    assert not any('finance.db' in str(event) or 'transition_v2' in str(event) for event in events)
