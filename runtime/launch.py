"""Production-only Finova instance launcher; exact package, name and ports."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import pwd
import signal
import sqlite3
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))  # /opt's explicit package; -IBS ignores ambient import paths.
from finova_v1.gate import SignalFlags
from finova_v1.http import Assets
from finova_v1.owner_bearer import PRODUCTION_AUTHORITY, PRODUCTION_LOOPBACK_PORT
from finova_v1.runtime import StartupError, prepare, require_runtime, serve
from finova_v1.store import Store

DATABASE = Path('/home/ubuntu/data/finance/finance.db')
PINNED_CLI = Path('/home/ubuntu/bin/finance_add.py')
CONTROL = Path('/run/finova-instance-control/write.enabled')
CREDENTIAL_DIR = Path('/etc/finova-instance/credentials')
INSTALLED = Path('/opt/finova-instance/runtime')
STATIC = ROOT / 'dist-ios-pwa'


def settings(env):
    if any(k.startswith('FINOVA_') and k not in {'FINOVA_HTTPS_AUTHORITY','FINOVA_LOOPBACK_PORT'} for k in env):
        raise StartupError('UNSUPPORTED_PRODUCTION_OVERRIDE')
    if (env.get('FINOVA_HTTPS_AUTHORITY') != PRODUCTION_AUTHORITY
            or env.get('FINOVA_LOOPBACK_PORT') != str(PRODUCTION_LOOPBACK_PORT)):
        raise StartupError('EXACT_INSTANCE_ORIGIN_AND_PORT_REQUIRED')
    return PRODUCTION_AUTHORITY, PRODUCTION_LOOPBACK_PORT


def check_credential_dir():
    # Host systemd 245 predates LoadCredential=. Files are explicitly placed by
    # the operator, under a root-managed directory and read-only in the unit.
    try:
        st = CREDENTIAL_DIR.lstat()
        if (CREDENTIAL_DIR.resolve(strict=True) != CREDENTIAL_DIR or not stat.S_ISDIR(st.st_mode)
                or st.st_uid != 0 or st.st_mode & 0o022):
            raise ValueError('invalid credential directory')
    except (OSError, ValueError):
        raise StartupError('OPERATOR_CREDENTIAL_DIRECTORY_REQUIRED') from None


def signal_flags():
    flags = SignalFlags()
    def set_flag(signum, _frame):
        flags.off = True  # non-blocking; drain runs outside the signal handler
        if signum in (signal.SIGTERM, signal.SIGINT):
            flags.stop = True
    for sig in (signal.SIGUSR1, signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, set_flag)
    return flags


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check-bundle', action='store_true', help='check package only; no credential or DB reads')
    modes.add_argument('--check-config', action='store_true', help='operator-only; read-only v1 startup check, no listen')
    modes.add_argument('--web-fingerprint', action='store_true', help='operator-only; fixed v1 path; counts/max/digests only')
    args = parser.parse_args()
    os.umask(0o077)
    try:
        require_runtime()
        if args.check_bundle:
            print(json.dumps({'runtime': 'finova-instance', 'bundled_assets': len(Assets.load(STATIC).items),
                              'credentials_read': False, 'database_read': False}), flush=True)
            return 0
        if ROOT != INSTALLED or ROOT.stat().st_uid != 0 or ROOT.stat().st_mode & 0o022:
            raise StartupError('EXACT_INSTALLED_PACKAGE_REQUIRED')
        if os.geteuid() == 0 or pwd.getpwuid(os.geteuid()).pw_name != 'ubuntu':
            raise StartupError('RUN_AS_CANONICAL_UNPRIVILEGED_USER')
        host, port = settings(os.environ)
        if args.web_fingerprint:
            print(json.dumps(Store(DATABASE).web_fingerprint(), sort_keys=True), flush=True)
            return 0
        check_credential_dir()
        flags = signal_flags()
        ready = prepare(authority=host, port=port, digest_file=CREDENTIAL_DIR/'owner.sha256',
                        assets=STATIC, database=DATABASE, pinned_writer=PINNED_CLI,
                        marker=CONTROL, marker_uid=0, flags=flags)
        if args.check_config:
            print('FINOVA_CONFIG_OK', flush=True)
            return 0
        if flags.stop:
            return 0
        serve(ready, flags, lambda msg: print(msg, flush=True))
        return 0
    except StartupError as err:
        print('FINOVA_REFUSED ' + str(err), file=sys.stderr, flush=True)
    except (ValueError, OSError, sqlite3.Error, subprocess.SubprocessError):
        print('FINOVA_REFUSED RUNTIME_INPUT_OR_LISTENER', file=sys.stderr, flush=True)
    return 1


if __name__ == '__main__':
    sys.exit(main())
