"""Read-only v1 data readiness; reuse the v2 integrity rules without migrating."""
from types import SimpleNamespace

from finance_core import schema_v2
from ledger_api.integrity import check_i1, check_i2, check_i4
from ledger_api.money import DEFAULT_EXPONENTS
from finova_v1.store import schema_signature


def inspect_v1(connection):
    meta = SimpleNamespace(exponent=lambda code:DEFAULT_EXPONENTS.get(code,2))
    checks = [check_i1(connection),check_i2(connection,meta),check_i4(connection)]
    counts = {r.rule:r.violations for r in checks}
    counts['I5'] = connection.execute("SELECT COUNT(*) FROM transactions WHERE currency NOT IN ('TWD','USD','JPY','USDT')").fetchone()[0]
    counts['I6'] = sum(connection.execute('SELECT COUNT(*) FROM '+table+" WHERE instr(coalesce(category_key,''),'__none__')>0").fetchone()[0]
                       for table in ('transactions','categories'))
    groups = {}
    fallback = 0
    for key,kind in connection.execute('SELECT account_key,account_type FROM accounts WHERE is_active=1'):
        group = schema_v2.ACCOUNT_GROUP_MAP.get(key)
        if group is None:
            fallback += 1
            group = schema_v2.ACCOUNT_GROUP_FALLBACK_BY_TYPE.get(kind,'other')
        groups[group] = groups.get(group,0)+1
    quick = [tuple(row) for row in connection.execute('PRAGMA quick_check')]
    fk = len(connection.execute('PRAGMA foreign_key_check').fetchall())
    return {'schema_version':connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0],
            'schema_sha256':schema_signature(connection),
            'transactions':connection.execute('SELECT COUNT(*) FROM transactions').fetchone()[0],
            'rules_before_minor_backfill':counts,'quick_check_ok':quick==[('ok',)],
            'foreign_key_violations':fk,'active_account_groups_after_migration':groups,
            'unmapped_active_accounts':fallback,
            'ready_for_rehearsal':not any(counts.values()) and quick==[('ok',)] and fk==0,
            'database_changed':False,'rows_disclosed':False}
