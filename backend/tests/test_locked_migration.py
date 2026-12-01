from pathlib import Path
import sqlite3

import pytest

from finova_bridge.migration import apply_locked
from finova_v1.store import schema_signature
from finova_v1.pins import SCHEMA_SHA256

ROOT=Path(__file__).resolve().parents[2]


def v1():
    c=sqlite3.connect(':memory:',isolation_level=None)
    c.executescript((ROOT/'tests/runtime/schema-v1.sql').read_text())
    c.execute("INSERT INTO meta VALUES('schema_version','1','2026-11-30T12:00:00+08:00')")
    return c


@pytest.mark.parametrize('factory',[None,sqlite3.Row])
def test_operator_transition_has_one_caller_owned_commit(factory):
    c=v1()
    c.row_factory=factory
    with pytest.raises(RuntimeError): apply_locked(c)
    c.execute('BEGIN IMMEDIATE')
    result=apply_locked(c)
    assert c.in_transaction and result['conservation_unchanged'] and result['original_rows_unchanged']
    c.commit()
    assert tuple(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone())==('2',)
    c.close()


@pytest.mark.parametrize('stage',['ddl_done','backfill_done','verify_done','before_commit'])
def test_transition_fault_rolls_back_schema_and_version(stage):
    c=v1()
    c.execute('BEGIN IMMEDIATE')
    def fault(name,connection):
        if name==stage: raise RuntimeError('synthetic fault')
    with pytest.raises(RuntimeError): apply_locked(c,fault_hook=fault)
    c.rollback()
    assert schema_signature(c)==SCHEMA_SHA256
    assert c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()==('1',)
    c.close()
