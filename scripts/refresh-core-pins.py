"""Rebuild reproducible public core pins without publishing private bindings."""
from argparse import ArgumentParser
from pathlib import Path
import difflib
import hashlib
import json
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts/verify-portal'))
from local_config import read_private


def main():
    p=ArgumentParser(allow_abbrev=False)
    p.add_argument('--upstream',type=Path,required=True)
    a=p.parse_args();manifest=ROOT/'backend/upstream.json';data=json.loads(manifest.read_text())
    sha=lambda path:hashlib.sha256(path.read_bytes()).hexdigest()
    upstream=a.upstream/'finance_core/write.py'
    if sha(upstream)!=data['source_sha256']['finance_core/write.py']:raise ValueError('PINNED_UPSTREAM_REQUIRED')
    original=upstream.read_text()
    private=read_private()
    token='deployment-personal-mcp'
    if token in private:original=original.replace(private[token],token)
    if token not in original:raise ValueError('PUBLIC_UPSTREAM_BINDING_REQUIRED')
    source=ROOT/'backend/vendor/finance_core/write.py'
    patch=''.join(difflib.unified_diff(original.splitlines(True),source.read_text().splitlines(True),fromfile='a/finance_core/write.py',tofile='b/finance_core/write.py'))
    path=ROOT/'backend/patches/locked-replay.patch';path.write_text(patch)
    data['patch_sha256']=sha(path)
    for key in ('local_source_sha256','local_additions_sha256'):
        for name in data[key]:data[key][name]=sha(ROOT/'backend/vendor'/name)
    manifest.write_text(json.dumps(data,indent=2)+'\n')


if __name__=='__main__':main()
