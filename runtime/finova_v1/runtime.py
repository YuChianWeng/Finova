"""Loopback HTTP runtime for the fixed launcher and confined test driver."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat

from .gate import WriteGate
from .http import Assets, Server
from .owner_bearer import OwnerSessions
from .pins import CLI_SHA256
from .store import Store


class StartupError(ValueError):
    pass


def require_runtime():
    if (sqlite3.sqlite_version_info < (3, 31, 0) or os.name != 'posix'
            or not hasattr(sqlite3.Connection, 'setconfig') or not hasattr(sqlite3, 'SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE')):
        raise StartupError('RUNTIME_REQUIREMENTS')


def private_regular(path: Path, max_size):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError('noncanonical private input')
    entry = path.lstat()
    if (not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1 or entry.st_uid not in {0, os.geteuid()}
            or entry.st_mode & 0o077 or not 0 < entry.st_size <= max_size):
        raise ValueError('invalid private input')
    return path


def browser_owner(authority, digest_file, seconds):
    try:
        raw = private_regular(digest_file, 65).read_bytes()
        if not re.fullmatch(rb'[0-9a-f]{64}\n?', raw) or raw.strip() == b'0' * 64:
            raise ValueError('invalid credential digest')
        return OwnerSessions(bytes.fromhex(raw.decode('ascii')), authority, seconds=seconds)
    except (OSError, ValueError):
        raise StartupError('OWNER_CREDENTIAL_REQUIRED') from None


def check_pinned_writer(path):
    try:
        p = path.lstat()
        if (path.resolve(strict=True) != path or not stat.S_ISREG(p.st_mode) or p.st_size > 1000000
                or hashlib.sha256(path.read_bytes()).hexdigest() != CLI_SHA256):
            raise ValueError('legacy writer pin mismatch')
    except (OSError, ValueError):
        raise StartupError('PINNED_V1_CLI_REQUIRED') from None


def prepare(*, authority, port, digest_file, assets, database, pinned_writer,
            marker, marker_uid, flags, session_seconds=900):
    require_runtime()
    if type(port) is not int or not 0 <= port <= 65535:
        raise StartupError('LOOPBACK_PORT_INVALID')
    owner = browser_owner(authority, digest_file, session_seconds)
    check_pinned_writer(pinned_writer)
    try:
        frontend = Assets.load(assets)
    except (OSError, ValueError):
        raise StartupError('PINNED_FRONTEND_REQUIRED') from None
    gate = WriteGate(marker, marker_uid, flags)
    try:
        store = Store(database)
        store.validate()
        if gate.enabled() and (not os.access(database, os.W_OK) or not os.access(database.parent, os.W_OK | os.X_OK)):
            raise ValueError('CAS/wal directory not writable')
    except (sqlite3.Error, OSError, ValueError):
        raise StartupError('EXACT_V1_WAL_DATABASE_REQUIRED') from None
    return port, owner, frontend, store, gate


def serve(prepared, flags, emit):
    port, owner, frontend, store, gate = prepared
    drained = False
    with Server(port, owner, frontend, store, gate) as server:
        emit(f'FINOVA_READY loopback_port={server.server_port} writes={"on" if gate.enabled() else "off"}')
        try:
            while not flags.stop:
                if flags.off and not drained:
                    gate.disarm_and_drain()
                    emit('FINOVA_WEB_OFF_DRAINED')
                    drained = True
                server.handle_request()
        finally:
            gate.disarm_and_drain()
            if not drained:
                emit('FINOVA_WEB_OFF_DRAINED')
    emit('FINOVA_STOPPED')
