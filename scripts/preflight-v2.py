"""Operator-only v1 preflight: fixed formal DB, read-only counts, no copies."""
from pathlib import Path
import json
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
for folder in ('runtime','backend','backend/vendor'):
    sys.path.insert(0,str(ROOT/folder))
from finova_bridge.preflight import inspect_v1
from finova_v1.pins import SCHEMA_SHA256

path=Path('/home/ubuntu/data/finance/finance.db')
before=path.stat()
assert path.resolve(strict=True)==path and before.st_nlink==1
c=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,isolation_level=None)
try:
    c.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE,True)
    c.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE,True)
    c.execute('PRAGMA query_only=ON')
    c.execute('PRAGMA trusted_schema=OFF')
    c.execute('BEGIN')
    result=inspect_v1(c)
    assert result['schema_version']=='1' and result['schema_sha256']==SCHEMA_SHA256
    after=path.stat()
    assert (before.st_dev,before.st_ino)==(after.st_dev,after.st_ino)
    print(json.dumps(result,sort_keys=True))
finally:
    c.close()
