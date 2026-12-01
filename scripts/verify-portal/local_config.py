"""Keep deployment identities out of public source and out of test output.

Public source uses reserved placeholders. Packaging materializes only these
literal bindings into a private candidate before checking the actual baseline.
The installed runtime and its exact-origin policy are not changed by publishing.
"""
from pathlib import Path
import json
import os
import re
import stat

ROOT=Path(__file__).resolve().parents[2]
PUBLIC_AUTHORITY='finova.example.invalid:18450'
BINDINGS={
    'finova_v1/owner_bearer.py':(PUBLIC_AUTHORITY,),
    'finance_core/write.py':('deployment-personal-mcp',),
    'finance_core/schema_v2.py':('ExampleInsuranceAccount','ExampleLiabilityAccount'),
}


def read_private(*,required=False):
    directory=ROOT/'.finova-private';path=directory/'source-bindings.json'
    if not path.exists():
        if required:raise ValueError('PRIVATE_DEPLOYMENT_BINDINGS_REQUIRED')
        return {}
    for p in (directory,path):
        info=p.lstat()
        if p.resolve(strict=True)!=p or info.st_uid!=os.geteuid() or info.st_mode&0o077:
            raise ValueError('PRIVATE_BINDINGS_PERMISSIONS_REQUIRED')
    if not stat.S_ISREG(path.stat().st_mode):raise ValueError('PRIVATE_BINDINGS_FILE_REQUIRED')
    data=json.loads(path.read_text())
    expected={token for tokens in BINDINGS.values() for token in tokens}
    if type(data) is not dict or set(data)!=expected or any(not isinstance(v,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,180}',v) for v in data.values()):
        raise ValueError('INVALID_PRIVATE_BINDINGS')
    if not re.fullmatch(r'[a-z0-9.-]+:[1-9][0-9]{3,4}',data[PUBLIC_AUTHORITY]) or data[PUBLIC_AUTHORITY]==PUBLIC_AUTHORITY:
        raise ValueError('PRIVATE_HTTPS_AUTHORITY_REQUIRED')
    return data


def authority():return read_private().get(PUBLIC_AUTHORITY,PUBLIC_AUTHORITY)


def require_configured():
    read_private(required=True)


def materialize_runtime(directory):
    data=read_private(required=True);updates=[]
    for relative,tokens in BINDINGS.items():
        path=directory/relative
        if not path.exists():continue
        if path.is_symlink():raise ValueError('REGULAR_CANDIDATE_SOURCE_REQUIRED')
        source=path.read_text()
        for token in tokens:
            if token not in source:raise ValueError('PUBLIC_SOURCE_PLACEHOLDER_REQUIRED')
            source=source.replace(token,data[token])
        updates.append((path,source))
    for path,source in updates:path.write_text(source)
