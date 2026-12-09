"""Real CLI subprocesses against a private socket and disposable schema 2 ledger."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import subprocess
import sys

import pytest

from backend.tests.test_accounts_batch import inputs, new
from backend.tests.test_card_and_fx import card, CARD, MONTH, DAY, foreign, get, post, transfer_body
from backend.tests.test_consumer_entries import Gate
from backend.tests.test_daily_batch import key, tagbody
from backend.tests.test_legacy_bridge import frozen, payload, templates
from backend.tests.test_owner_v2 import ledger
from finova_v1.errors import ApiError
from finova_v2 import cli
from finova_v2.cli_server import CommandSession, listen_cli
from ledger_api.integrity import audit


ROOT = Path(__file__).resolve().parents[2]
EXECUTABLE = ROOT / 'integrations/consumer-entries/finova'
PERIOD = {'from': '2026-11-01', 'to': '2026-11-30', 'currency': 'TWD'}


def signed(identity, ticket):
    return subprocess.run(
        ['/usr/bin/ssh-keygen', '-Y', 'sign', '-f', str(identity), '-n', 'finova-cli-v1'],
        input=ticket.encode('ascii'), capture_output=True, check=True,
    ).stdout.decode()


@pytest.fixture
def local_cli(tmp_path):
    identity = tmp_path / 'approval-key'
    subprocess.run(['/usr/bin/ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(identity)], check=True)
    signers = tmp_path / 'allowed-signers'
    signers.write_text('finova-owner ' + identity.with_suffix('.pub').read_text())
    gate = Gate()

    @contextmanager
    def start(store):
        # Short /tmp path stays within AF_UNIX's path limit on CI as well.
        with TemporaryDirectory(prefix='finova-cli-') as directory:
            path = Path(directory) / 'cli.sock'
            with listen_cli(path, store, gate, signers):
                assert path.stat().st_mode & 0o777 == 0o600

                def call(command, data=None, *, apply=False, args=(), status=0):
                    command_line = [sys.executable, '-B', str(EXECUTABLE), '--socket', str(path), '--json', command]
                    if apply:
                        command_line.append('--apply')
                    if data is not None:
                        command_line.extend(('--data', '-'))
                    result = subprocess.run(
                        command_line + list(args), input=json.dumps(data, ensure_ascii=False),
                        capture_output=True, text=True, timeout=15,
                        env=os.environ | {'PYTHONDONTWRITEBYTECODE': '1'},
                    )
                    response = json.loads(result.stdout)
                    assert result.returncode == status, response
                    assert response['version'] == 1 and response['ok'] == (status == 0)
                    return response['data' if status == 0 else 'error']

                yield call, gate, identity
            assert not path.exists()

    return start


def test_command_registry_matches_supported_portal_routes():
    assert set(cli.READS.values()) == cli.portal.READS
    for suffix in set(cli.PREVIEWS.values()) | set(cli.WRITES.values()):
        assert cli.portal_match(suffix.format(id=1), 'POST')[0] == 'write'


def test_cli_web_readback_retry_and_trash(ledger, local_cli, tmp_path):
    with local_cli(ledger) as (call, gate, _):
        assert 'tx-copy' in call('commands')['read']
        assert call('tx-create', payload(), status=4)['code'] == 'APPLY_REQUIRED'
        gate.enabled = False
        assert call('tx-create', payload(), apply=True, status=2)['code'] == 'METHOD_NOT_ALLOWED'
        assert call('report', PERIOD)['kpi']['expense'] == {}
        gate.enabled = True
        first = call('tx-create', payload(), apply=True)['transaction']
        tx_id = first['id']
        assert call('tx-create', payload(), apply=True)['status'] == 'duplicate'
        assert call('tx-create', payload(amount='72.50'), apply=True, status=3)['code'] == 'IDEMPOTENCY_CONFLICT'
        assert call('tx-detail', {'id': tx_id}) == first
        assert call('tx-changes', {'id': tx_id})['history'][0]['actor'] == 'cli:owner'
        cli_report, web_report = call('report', PERIOD), get(ledger, 'report', **PERIOD)
        for item in (cli_report, web_report):
            item['coverage'].pop('as_of')
        assert cli_report == web_report
        rows = call('search', PERIOD)
        assert rows['rows'][0]['id'] == tx_id
        csv = tmp_path / 'ledger.csv'
        result = call('export', PERIOD | {'snapshot': rows['coverage']['snapshot']}, args=('--output', str(csv)))
        assert result['output'] == str(csv) and 'csv' not in result
        assert '合成午餐' in csv.read_text(encoding='utf-8-sig')
        assert csv.stat().st_mode & 0o777 == 0o600
        assert call('tx-copy', {'id': tx_id})['data']['idempotency_key'] != payload()['idempotency_key']
        patch = {'id': tx_id, 'expected_version': 1, 'patch': {'note': '合成｜修改'}}
        assert call('tx-update', patch, apply=True)['version'] == 2
        assert call('tx-update', patch, apply=True, status=3)['code'] == 'VERSION_CONFLICT'
        call('tx-delete', {'id': tx_id, 'expected_version': 2}, apply=True)
        assert call('trash')['rows'][0]['id'] == tx_id
        call('tx-restore', {'id': tx_id}, apply=True)
        assert call('tx-detail', {'id': tx_id})['note'] == '合成｜修改'
        with ledger.reading() as connection:
            assert audit(connection).ok


def test_cli_trade_and_attachment_boundaries(ledger, local_cli, tmp_path):
    with local_cli(ledger) as (call, _, _):
        usd = call('fx-account-create', {'name': 'Synthetic USD', 'idempotency_key': key(),
                                          'currency': 'USD', 'opening_date': '2026-10-21',
                                          'opening': '1.25'}, apply=True)['id']
        transfer = transfer_body(usd)
        quote = call('fx-preview', transfer)
        receipt = call('fx-confirm', {'transfer': transfer, 'expected_preview': quote['proof']}, apply=True)
        assert len(receipt['legs']) == 2 and receipt['fee_id']
        assert call('fx-confirm', {'transfer': transfer, 'expected_preview': quote['proof']},
                    apply=True)['status'] == 'duplicate'
        tx = call('tx-create', payload(), apply=True)['transaction']
        fields = call('receipt-info', {'id': tx['id']})
        photo = tmp_path / 'fixture.jpg'
        photo.write_bytes(bytes.fromhex('ffd8ffe00004ffd9'))
        add = {'id': tx['id'], 'label': 'Synthetic receipt',
               'expected_revision': fields['revision'], 'idempotency_key': key()}
        call('receipt-attach', add, apply=True, args=('--file', str(photo)))
        fields = call('receipt-info', {'id': tx['id']})
        downloaded = tmp_path / 'download.jpg'
        photo_id = fields['photos'][0]['id']
        call('receipt-photo', {'id': tx['id'], 'photo': photo_id}, args=('--output', str(downloaded)))
        assert downloaded.read_bytes() == photo.read_bytes()
        call('receipt-remove', {'id': tx['id'], 'photo': photo_id, 'expected_revision': fields['revision'],
                                'idempotency_key': key()}, apply=True)
        assert not call('receipt-info', {'id': tx['id']})['photos']


def test_cli_and_web_share_foreign_archive_restore_and_history(ledger, local_cli):
    usd = foreign(ledger, '2.50')
    expense = payload(account_key=usd, currency='USD', amount='2.50',
                      occurred_at=DAY + 'T09:00:00+08:00')
    with local_cli(ledger) as (call, gate, _):
        assert 'account-archive' in call('commands')['apply']
        original = call('tx-create', expense, apply=True)['transaction']
        row = call('accounts')['foreign_accounts'][0]
        assert (row['id'], row['archived'], row['balance']) == (usd, False, '0')
        archive = {'id': usd, 'expected_revision': row['revision'], 'archived': True, 'idempotency_key': key()}
        assert call('account-archive', archive, status=4)['code'] == 'APPLY_REQUIRED'
        gate.enabled = False
        assert call('account-archive', archive, apply=True, status=2)['code'] == 'METHOD_NOT_ALLOWED'
        gate.enabled = True
        assert call('account-archive', archive, apply=True)['status'] == 'updated'
        assert call('account-archive', archive, apply=True)['status'] == 'duplicate'
        assert call('account-archive', archive | {'idempotency_key': key()}, apply=True, status=3)['code'] == 'VERSION_CONFLICT'
        archived = get(ledger, 'accounts')['foreign_accounts'][0]
        assert archived['archived'] is True and archived['balance'] == '0'
        assert usd not in {a['id'] for a in get(ledger, 'fx')['accounts']}
        assert usd not in {a['account_key'] for a in call('catalog')['accounts']}
        assert call('tx-create', expense | {'idempotency_key': key()}, apply=True, status=2)['code'] == 'UNKNOWN_ACCOUNT'
        query = PERIOD | {'account': usd, 'currency': 'USD'}
        history = call('search', query)
        assert [item['id'] for item in history['rows']] == [original['id']]
        assert history['summary']['expense'] == '2.5'
        assert post(ledger, 'accounts/archive', archive | {'expected_revision': archived['revision'],
                                                           'archived': False, 'idempotency_key': key()})['status'] == 'updated'
        assert call('accounts')['foreign_accounts'][0]['archived'] is False
        assert call('account-archive', archive, apply=True)['status'] == 'duplicate'
        assert call('accounts')['foreign_accounts'][0]['archived'] is False
        assert usd in {a['id'] for a in get(ledger, 'fx')['accounts']}
        with ledger.reading() as connection:
            assert audit(connection).ok


def test_cli_card_import_and_planning(card, local_cli, tmp_path):
    with local_cli(card) as (call, _, _):
        receipt = call('tx-create', payload(account_key=CARD, amount='100',
                                             occurred_at=DAY + 'T09:00:00+08:00'), apply=True)['transaction']
        csv = tmp_path / 'statement.csv'
        csv.write_bytes(f'date,kind,description,amount\n{DAY},charge,合成店家,100\n'.encode('cp950'))
        query = {'account': CARD, 'month': MONTH}
        plan = call('card-preview', query, args=('--file', str(csv)))
        imported = call('card-import', query | {'idempotency_key': key(), 'expected_revision': plan['proof']},
                        args=('--file', str(csv)), apply=True)
        matched = call('card-match', query | {'line': 1, 'transaction': receipt['id'],
                       'idempotency_key': key(), 'expected_revision': imported['revision']}, apply=True)
        done = call('card-finalize', query | {'idempotency_key': key(),
                    'expected_revision': matched['revision']}, apply=True)
        assert done['finalized']
        month = {'month': MONTH, 'currency': 'TWD'}
        setting = month | {'category': None, 'amount': '123.45', 'rollover': False,
                           'expected_revision': None, 'idempotency_key': key()}
        call('budget-set', setting, apply=True)
        assert call('budget', month)['lines'][0]['used'] == '100'
        reminders = call('reminders')
        assert reminders == get(card, 'reminders')
        incoming = call('obligation-open', {
            'idempotency_key': key(), 'kind': 'receivable', 'name': '合成款項',
            'counterparty': '合成對象', 'account': 'Wallet', 'amount': '17.25',
            'due': '2026-11-19', 'occurred_at': '2026-11-07T09:00:00+08:00',
        }, apply=True)['id']
        opening = call('obligations')['rows'][0]
        body = {'id': incoming, 'expected_revision': opening['revision'], 'account': 'Wallet',
                'amount': '6.35', 'idempotency_key': key(), 'occurred_at': '2026-11-09T09:00:00+08:00'}
        call('obligation-settle', body, apply=True)
        assert call('obligations')['rows'][0]['remaining'] == '10.9'


def approve(call, identity, ticket, status=0):
    return call('apply-approval', {'ticket': ticket, 'signature': signed(identity, ticket)},
                apply=True, status=status)


def test_cli_requires_signature_and_rechecks_preview(ledger, local_cli):
    with local_cli(ledger) as (call, gate, identity):
        body = new(name='Synthetic empty')
        call('account-create', body, apply=True)
        target = {'kind': 'empty', 'id': body['id'], 'target': None}
        one = call('cleanup-request', target)
        two = call('cleanup-request', target)
        review = call('approval-review', {'ticket': one['ticket']})
        assert review['preview']['source_name'] == body['name']
        assert call('cleanup-confirm', review['data'], apply=True, status=4)['code'] == 'APPROVAL_REQUIRED'
        mismatch = {'ticket': two['ticket'], 'signature': signed(identity, one['ticket'])}
        assert call('apply-approval', mismatch, apply=True, status=4)['code'] == 'FORBIDDEN'
        gate.enabled = False
        assert approve(call, identity, one['ticket'], status=2)['code'] == 'METHOD_NOT_ALLOWED'
        assert call('opening-preview', inputs())['proof']
        gate.enabled = True
        completed = approve(call, identity, one['ticket'])
        assert approve(call, identity, one['ticket']) == completed
        assert call('account-operations')['pending_count'] == 1
        assert approve(call, identity, two['ticket'], status=2)['code'] == 'ACCOUNT_INACTIVE'
        purge = call('organization-request', {'action': 'purge', 'source': '', 'target': ''})
        assert purge['status'] == 'blocked' and purge['preview']['blockers']
        schedule = call('trash-schedule-request', {'enabled': True, 'hour': 5})
        approve(call, identity, schedule['ticket'])
        assert call('trash-schedule')['enabled'] is True


def test_cli_batch_preview_while_readonly_and_matches_web(ledger, local_cli):
    with local_cli(ledger) as (call, gate, _):
        transaction = call('tx-create', payload(), apply=True)['transaction']
        tag = tagbody()
        call('tag-create', tag, apply=True)
        query = {'action': 'add-tag', 'ids': [transaction['id']], 'value': tag['id']}
        with ledger.reading() as connection:
            before = frozen(connection)
        gate.enabled = False
        preview = call('bulk-preview', query)
        assert preview['affected'] == 1
        req = query | {'expected_preview': preview['proof'], 'idempotency_key': key()}
        assert call('bulk-confirm', req, apply=True, status=2)['code'] == 'METHOD_NOT_ALLOWED'
        with ledger.reading() as connection:
            assert frozen(connection) == before
        gate.enabled = True
        assert call('bulk-confirm', req, apply=True)['ids'] == [transaction['id']]
        assert call('bulk-confirm', req, apply=True)['status'] == 'duplicate'


def test_cli_expired_ticket_is_rejected(ledger, tmp_path, monkeypatch):
    session = CommandSession(ledger, Gate(), tmp_path / 'not-needed')
    requested = {'version': 1, 'command': 'trash-schedule-request', 'apply': False,
                 'data': {'hour': 3, 'enabled': True}}
    monkeypatch.setattr('finova_v2.cli_server.monotonic', lambda: 1000)
    ticket = session.dispatch(requested)['ticket']
    monkeypatch.setattr('finova_v2.cli_server.monotonic', lambda: 1600)
    with pytest.raises(ApiError) as error:
        session.dispatch(requested | {'command': 'approval-review', 'data': {'ticket': ticket}})
    assert error.value.code == 'APPROVAL_EXPIRED'


def test_cli_owner_can_approve_merge_and_permanent_purge(ledger, local_cli):
    from contextlib import closing
    from datetime import datetime, timedelta
    import sqlite3

    from finova_v1.store import TAIPEI

    with local_cli(ledger) as (call, _, identity):
        source = new(name='Synthetic source')
        call('account-create', source, apply=True)
        tx = call('tx-create', payload(account_key=source['id']), apply=True)['transaction']
        merge = call('cleanup-request', {'kind': 'merge', 'id': source['id'], 'target': 'Bank'})
        assert merge['preview']['transactions'] == 1
        approve(call, identity, merge['ticket'])
        merged = call('tx-detail', {'id': tx['id']})
        assert merged['account']['account_key'] == 'Bank'

        transfer = call('transfer-create', {
            'type': 'transfer', 'idempotency_key': key(), 'from_account_key': 'Bank',
            'to_account_key': 'Wallet', 'amount_out': '4.50', 'occurred_at': '2026-11-09T09:00:00+08:00',
            'fee': {'amount': '0.25', 'category_key': 'food'},
        }, apply=True)
        out = transfer['legs'][0]
        call('tx-delete', {'id': out['id'], 'expected_version': out['version']}, apply=True)
        with closing(sqlite3.connect(ledger.path)) as connection, connection:
            connection.execute('UPDATE transactions_trash SET purge_after=?',
                               ((datetime.now(TAIPEI) - timedelta(days=1)).isoformat(),))
        preview = call('organization-request', {'action': 'purge-groups', 'source': '', 'target': ''})
        assert len(preview['preview']['rows']) == 3
        approval = call('approval-review', {'ticket': preview['ticket']})
        assert call('organization-confirm', approval['data'], apply=True, status=4)['code'] == 'APPROVAL_REQUIRED'
        assert approve(call, identity, preview['ticket'])['count'] == 3
        assert not call('trash')['rows']


def test_template_draft_uses_current_availability_and_can_be_submitted(ledger, local_cli):
    from backend.tests.test_efficiency_batch import body

    with local_cli(ledger) as (call, _, _):
        template = body()
        call('template-create', template, apply=True)
        draft = call('template-draft', {'id': template['id'], 'amount': '9.12'})
        assert call(draft['command'], draft['data'], apply=True)['transaction']['amount']['amount'] == '9.12'
