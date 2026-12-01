"""Fixed-instance operator: verified backup and one additive v1 -> v2 commit.

No runtime install, credentials, route changes or user transactions. Requires
the web service inactive and its write marker absent. There is no DB restore.
"""
from argparse import ArgumentParser
from contextlib import closing
from datetime import datetime,timezone
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys

DATABASE=Path('/home/ubuntu/data/finance/finance.db')
BACKUPS=Path('/home/ubuntu/data/finance/backups/transitions')
MARKER=Path('/run/finova-instance-control/write.enabled')


def regular(path):
    s=path.lstat()
    assert path.resolve(strict=True)==path and stat.S_ISREG(s.st_mode) and s.st_nlink==1
    return s.st_dev,s.st_ino


def main():
    parser=ArgumentParser(allow_abbrev=False)
    parser.add_argument('--runtime',type=Path,required=True)
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    runtime=args.runtime.absolute()
    assert runtime.resolve(strict=True)==runtime
    sys.path.insert(0,str(runtime))
    from finance_core import migrate,schema_v1
    from finova_bridge.migration import apply_locked
    from finova_bridge.preflight import inspect_v1
    from finova_v1.store import Store as V1Store,schema_signature
    from finova_v1.pins import SCHEMA_SHA256
    identity=regular(DATABASE)
    store=V1Store(DATABASE)
    with store.reading() as c:
        check=inspect_v1(c)
    assert check['ready_for_rehearsal'] and check['schema_sha256']==SCHEMA_SHA256
    if not args.apply:
        print(json.dumps(check,sort_keys=True));return
    status=subprocess.check_output(['/usr/bin/systemctl','show','finova-instance.service','-p','ActiveState','--value'],text=True).strip()
    assert status=='inactive' and not MARKER.exists()
    os.umask(0o077)
    if not BACKUPS.exists(): BACKUPS.mkdir(mode=0o700)
    bs=BACKUPS.lstat()
    assert BACKUPS.resolve(strict=True)==BACKUPS and stat.S_ISDIR(bs.st_mode) and not bs.st_mode&0o077
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup=BACKUPS/('finance-before-owner-v2-'+stamp+'.db')
    report=BACKUPS/('owner-v2-transition-'+stamp+'.json')
    assert not backup.exists() and not report.exists()
    committed=False
    with closing(store._open(write=True)) as c:
        c.execute('PRAGMA busy_timeout=5000')
        c.execute('BEGIN IMMEDIATE')
        try:
            store._verify_schema(c)
            assert regular(DATABASE)==identity
            specs={table:migrate.table_spec(c,table) for table in schema_v1.V1_DATA_TABLES}
            before=migrate.snapshot_tables(c,schema_v1.V1_DATA_TABLES,specs)
            fd=os.open(backup,os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_WRONLY,0o600)
            os.close(fd)
            # A separate read snapshot sees exactly the committed v1 state;
            # BEGIN IMMEDIATE prevents every other writer until our commit.
            with closing(sqlite3.connect(DATABASE.as_uri()+'?mode=ro',uri=True)) as source:
                source.execute('PRAGMA query_only=ON')
                with closing(sqlite3.connect(backup)) as target:
                    source.backup(target)
                    assert target.execute('PRAGMA quick_check').fetchone()==('ok',)
                    assert not target.execute('PRAGMA foreign_key_check').fetchall()
                    copied=migrate.snapshot_tables(target,schema_v1.V1_DATA_TABLES,specs)
                    assert {t:(v.rows,v.digest) for t,v in copied.items()}=={t:(v.rows,v.digest) for t,v in before.items()}
                    assert schema_signature(target)==SCHEMA_SHA256
            assert not backup.with_name(backup.name+'-wal').exists()
            assert not backup.with_name(backup.name+'-shm').exists()
            backup_fd=os.open(backup,os.O_RDONLY|os.O_NOFOLLOW)
            try: os.fsync(backup_fd)
            finally: os.close(backup_fd)
            assert regular(DATABASE)==identity
            result=apply_locked(c)
            result.update({'phase':'prepared','backup':str(backup),'backup_verified':True,
                           'backup_sha256':hashlib.sha256(backup.read_bytes()).hexdigest(),
                           'production_test_transactions':0})
            with report.open('x') as f:
                f.write(json.dumps(result,sort_keys=True,indent=2)+'\n');f.flush();os.fsync(f.fileno())
            directory_fd=os.open(BACKUPS,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try: os.fsync(directory_fd)
            finally: os.close(directory_fd)
            c.commit();committed=True
        except BaseException:
            if c.in_transaction: c.rollback()
            raise
    result['phase']='committed' if committed else 'not committed'
    result['database_inode_unchanged']=regular(DATABASE)==identity
    # If this last report write fails, DB is still committed. The deployer must
    # detect schema 2 and keep a compatible runtime; it must never restore v1.
    temporary=report.with_suffix('.tmp')
    with temporary.open('x') as f:
        f.write(json.dumps(result,sort_keys=True,indent=2)+'\n');f.flush();os.fsync(f.fileno())
    os.replace(temporary,report)
    print(json.dumps(result,sort_keys=True))


if __name__=='__main__': main()
