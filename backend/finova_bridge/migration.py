"""Connection-level structural transition; path/backup/drain belong to operator."""
from finance_core import migrate
from ledger_api.integrity import audit
from finova_v1.pins import SCHEMA_SHA256 as V1_SCHEMA
from finova_v1.store import schema_signature
from finova_v2.schema_pin import SCHEMA_SHA256 as V2_SCHEMA
from .preflight import inspect_v1


def apply_locked(connection,*,fault_hook=None):
    if not connection.in_transaction:
        raise RuntimeError('operator must own BEGIN IMMEDIATE')
    if schema_signature(connection)!=V1_SCHEMA:
        raise ValueError('exact v1 schema required')
    preflight=inspect_v1(connection)
    if not preflight['ready_for_rehearsal']:
        raise ValueError('v1 data is outside the supported v2 range')
    # This is the same DDL/backfill/conservation implementation exercised by
    # the original migration suite. No core filesystem guard is disabled.
    facts=migrate._apply_migration(connection,fault_hook=fault_hook)
    if schema_signature(connection)!=V2_SCHEMA or not audit(connection).ok:
        raise ValueError('v2 schema or invariant verification failed')
    return {'schema_before':1,'schema_after':2,'original_rows_unchanged':True,
            'conservation_unchanged':facts.conservation_before['digest']==facts.conservation_after['digest'],
            'table_rows':{name:table.rows for name,table in facts.tables_after.items()},
            'table_sha256':facts.digest_map(),'amount_backfilled':facts.amount_backfilled,
            'foreign_key_violations':facts.foreign_key_violations,'integrity_check':facts.integrity_check}
