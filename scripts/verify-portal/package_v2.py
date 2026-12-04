"""Assemble an exact v2 owner runtime; creates local artifacts only."""
from argparse import ArgumentParser
from pathlib import Path
import hashlib
import json
import re
import shutil

from replay_portal import workdir
from local_config import materialize_runtime


def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()


def main():
    p=ArgumentParser(allow_abbrev=False)
    p.add_argument('name')
    p.add_argument('--schema-preserving',action='store_true')
    p.add_argument('--baseline',type=Path,required=True)
    p.add_argument('--baseline-pin',required=True)
    a=p.parse_args()
    root=workdir()
    assert re.fullmatch('[a-z][a-z0-9-]{0,63}',a.name)
    base=a.baseline.absolute()
    assert base.parent==root/'.finova-integration' and base.resolve(strict=True)==base
    assert sha(base/'SHA256SUMS')==a.baseline_pin
    for line in (base/'SHA256SUMS').read_text().splitlines():
        digest,name=line.split('  ',1)
        path=base/name
        assert path.resolve(strict=True).is_relative_to(base) and sha(path)==digest
    out=root/'.finova-integration'/a.name
    assert not out.exists()
    out.mkdir(mode=0o700)
    runtime=out/'runtime'
    runtime.mkdir()
    for folder in ('finova_v1','finova_v2'):
        dest=runtime/folder;dest.mkdir()
        for src in sorted((root/'runtime'/folder).glob('*.py')):
            assert not src.is_symlink()
            shutil.copyfile(src,dest/src.name)
    shutil.copyfile(root/'runtime/launch_v2.py',runtime/'launch.py')
    upstream=json.loads((root/'backend/upstream.json').read_text())
    for name,expected in (upstream['source_sha256'] | upstream.get('local_additions_sha256',{})).items():
        if name.startswith('tests/'): continue
        src=root/'backend/vendor'/name
        assert sha(src)==upstream.get('local_source_sha256',{}).get(name,expected)
        dest=runtime/name;dest.parent.mkdir(exist_ok=True)
        shutil.copyfile(src,dest)
    (runtime/'finova_bridge').mkdir()
    for src in sorted((root/'backend/finova_bridge').glob('*.py')):
        shutil.copyfile(src,runtime/'finova_bridge'/src.name)
    materialize_runtime(runtime)
    shutil.copytree(root/'dist-ios-pwa',runtime/'dist-ios-pwa',copy_function=shutil.copyfile)
    assets={p.relative_to(runtime/'dist-ios-pwa').as_posix():sha(p) for p in (runtime/'dist-ios-pwa').rglob('*') if p.is_file()}
    assert len(assets)==12
    pins=runtime/'finova_v1/pins.py'
    header=pins.read_text().split('ASSET_SHA256 = ',1)[0]
    assert header==(base/'runtime/finova_v1/pins.py').read_text().split('ASSET_SHA256 = ',1)[0]
    pins.write_text(header+'ASSET_SHA256 = '+json.dumps(assets,sort_keys=True,indent=4)+'\n')
    protected={}
    for path in (base/'runtime/finova_v1').glob('*.py'):
        if path.name not in ('http.py','history.py','pins.py'):
            assert path.read_bytes()==(runtime/'finova_v1'/path.name).read_bytes()
            protected['finova_v1/'+path.name]=sha(path)
    assert (root/'runtime/launch_v2.py').read_text()==(root/'runtime/launch.py').read_text().replace(
        'from finova_v1.runtime import StartupError, prepare, require_runtime, serve',
        'from finova_v2.runtime import StartupError, prepare, require_runtime, serve').replace(
        'from finova_v1.store import Store','from finova_v2.store import Store')
    sources={}
    for folder in ('src','runtime','backend','scripts','tests','integrations'):
        for path in (root/folder).rglob('*'):
            if (not path.is_file() or '__pycache__' in path.parts or 'private-data' in path.parts): continue
            assert not path.is_symlink()
            sources[path.relative_to(root).as_posix()]=sha(path)
    metadata={'kind':'local-owner-v2-candidate','predecessor_manifest_sha256':a.baseline_pin,
              'protected_backend_sha256':protected,'source_sha256':sources,
              'schema_version':2,'write_types':['expense','income','transfer','credit_card_payment'],
              'schema_preserving':a.schema_preserving,'deployed':False,'independent_review':'not claimed'}
    fallback=out/'fallback'
    shutil.copytree(runtime,fallback,copy_function=shutil.copyfile)
    shutil.rmtree(fallback/'dist-ios-pwa')
    shutil.copytree(base/'runtime/dist-ios-pwa',fallback/'dist-ios-pwa',copy_function=shutil.copyfile)
    old_assets={p.relative_to(fallback/'dist-ios-pwa').as_posix():sha(p) for p in (fallback/'dist-ios-pwa').rglob('*') if p.is_file()}
    (fallback/'finova_v1/pins.py').write_text(header+'ASSET_SHA256 = '+json.dumps(old_assets,sort_keys=True,indent=4)+'\n')
    launch=fallback/'launch.py'
    launch.write_text(launch.read_text().replace('from finova_v2.runtime import','from finova_v2.compat_runtime import'))
    (out/'operator').mkdir()
    shutil.copyfile(root/'scripts/verify-portal/transition_v2.py',out/'operator/transition_v2.py')
    metadata['fallback']='schema 2, predecessor shell, cash-only emergency capabilities; never restore ledger'
    (out/'candidate.json').write_text(json.dumps(metadata,sort_keys=True,indent=2)+'\n')
    (out/'SHA256SUMS').write_text(''.join(sha(path)+'  '+path.relative_to(out).as_posix()+'\n'
        for path in sorted(out.rglob('*')) if path.is_file() and path.name!='SHA256SUMS'))
    print(json.dumps({'candidate':str(out),'manifest_sha256':sha(out/'SHA256SUMS'),'runtime_files':len(list(runtime.rglob('*.py')))}))


if __name__=='__main__': main()
