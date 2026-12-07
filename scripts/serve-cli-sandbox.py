"""Start a disposable, synthetic Finova CLI service. It accepts no ledger path."""
from argparse import ArgumentParser
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import json
import os
import signal
import sqlite3
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path[0:0] = [str(ROOT / path) for path in ('runtime', 'backend', 'backend/vendor')]

from finance_core.migrate import migrate_database
from finova_v1.gate import ARMED_BYTES, SignalFlags, WriteGate
from finova_v1.store import TAIPEI
from finova_v2.cli_server import listen_cli
from finova_v2.store import Store


def seed(path):
    stamp = datetime.now(TAIPEI).isoformat(timespec='seconds')
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript((ROOT / 'tests/runtime/schema-v1.sql').read_text())
        connection.execute("INSERT INTO meta VALUES('schema_version','1',?)", (stamp,))
        connection.executemany(
            'INSERT INTO accounts(account_key,display_name,account_type,currency,bucket,created_at,updated_at)'
            " VALUES(?,?,'cash','TWD','living',?,?)",
            [('DemoWallet', '測試錢包', stamp, stamp), ('DemoBank', '測試銀行', stamp, stamp)],
        )
        connection.executemany(
            'INSERT INTO categories(category_key,display_name,created_at,updated_at) VALUES(?,?,?,?)',
            [('food', '測試餐飲', stamp, stamp), ('transport', '測試交通', stamp, stamp),
             ('income', '測試收入', stamp, stamp)],
        )
        connection.commit()
        connection.execute('PRAGMA journal_mode=WAL')
    if migrate_database(path)['status'] != 'migrated':
        raise RuntimeError('synthetic ledger migration failed')
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE accounts SET account_group='cash' WHERE account_key='DemoWallet'")
        connection.execute("UPDATE accounts SET account_group='bank' WHERE account_key='DemoBank'")


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--read-only', action='store_true', help='do not arm the test write gate')
    options = parser.parse_args()
    stopped = Event()
    flags = SignalFlags()

    def stop(_signal, _frame):
        flags.stop = True
        stopped.set()

    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, stop)
    with TemporaryDirectory(prefix='finova-cli-sandbox-', dir='/tmp') as temp:
        root = Path(temp)
        path = root / 'synthetic.db'
        seed(path)
        store = Store(path)
        store.validate()
        marker = root / 'write.enabled'
        if not options.read_only:
            marker.write_bytes(ARMED_BYTES)
            marker.chmod(0o644)
        gate = WriteGate(marker, os.geteuid(), flags)
        identity = root / 'test-approval-key'
        subprocess.run(['/usr/bin/ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(identity)], check=True)
        allowed_signers = root / 'allowed-signers'
        allowed_signers.write_text('finova-owner ' + identity.with_suffix('.pub').read_text())
        socket = root / 'cli.sock'
        with listen_cli(socket, store, gate, allowed_signers):
            print(json.dumps({'environment': 'synthetic', 'socket': str(socket),
                              'test_identity': str(identity), 'writes': gate.enabled()}), flush=True)
            stopped.wait()
            gate.disarm_and_drain()


if __name__ == '__main__':
    main()
