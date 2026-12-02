"""Account-owned trash keeps grouped operations out of ordinary row restore."""
from finance_core import accounts_write as a, write as w
from .account_merge import amount, related

REASON_PREFIX = 'account-cleanup:'


def trashed(c, operation):
    rows = []
    reason = REASON_PREFIX + operation['id']
    for tx_id in operation['transaction_ids']:
        row = w._fetch_trash_row(c, tx_id)
        if row is not None and row['delete_reason'] == reason:
            rows.append(row)
    return rows


def balances(rows):
    return {
        kind: a.text(sum(account_amount(row) for row in rows if row['transaction_type'] == kind))
        for kind in ('income', 'expense')
    }


def account_amount(row):
    minor = amount(row, 'amount')
    if minor is None:
        w._invalid('amount', '無法核對帳戶整理的交易金額')
    return minor


def evidence(c, rows, *, limited):
    data = related(c, rows, limited=limited)
    keys = sorted({row['account_key'] for row in rows})
    if keys:
        marks = ','.join('?' for _ in keys)
        data['affected_accounts'] = limited(c, f'SELECT * FROM accounts WHERE account_key IN ({marks}) ORDER BY account_key', keys)
        data['balance_evidence'] = {
            table: limited(c, f'SELECT * FROM {table} WHERE account_key IN ({marks}) ORDER BY rowid', keys)
            for table in ('balance_snapshots', 'reconciliations')
        }
    tags = {row['tag_id'] for row in data.get('tags', [])}
    for row in data.get('trash', []):
        tags.update(w._decode_trash(row).get('tag_ids') or ())
    categories = {row['category_key'] for row in rows if row['category_key'] is not None}
    for table, field, values in [('tags', 'tag_id', tags), ('categories', 'category_key', categories)]:
        if values:
            marks = ','.join('?' for _ in values)
            data[table] = limited(c, f'SELECT * FROM {table} WHERE {field} IN ({marks}) ORDER BY {field}', sorted(values))
    return data


def restore(c, trash, *, origin, stamp):
    w._check_restore_conflicts(c, trash)
    records = [w._decode_trash(row) for row in trash]
    # A fee may point at its original transfer row.
    records.sort(key=lambda row: row['fee_of_transaction_id'] is not None)
    for record in records:
        after = dict(record, version=w._version_of(record)+1, updated_at=stamp)
        w._insert_restored_row(c, after)
        w._insert_tags(c, record['id'], tuple(record.get('tag_ids') or ()))
        c.execute('DELETE FROM transactions_trash WHERE id=?', (record['id'],))
        w._insert_history(c, record['id'], action=w.ACTION_RESTORE, actor=origin.actor,
                          request_id=origin.request_id, before=record, after=after,
                          changed=w._changed_fields(record, after), stamp=stamp)
