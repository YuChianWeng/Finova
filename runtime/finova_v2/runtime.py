"""Select the v2 store/projection with unchanged owner, assets and write gate."""
import os
import sqlite3
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from time import monotonic

from finance_core.errors import WriteError
from finova_v1.gate import WriteGate
from finova_v1.http import Assets,Server
from finova_v1.errors import ApiError
from finova_v1.store import TAIPEI
from finova_v1.runtime import (StartupError,require_runtime,browser_owner,check_pinned_writer)
from .store import Store
from .projection import Projection
from .consumers import PRODUCTION_DB, production_listener
from .portfolio_value import host_projection
from .trusted_device import TrustedDeviceOwner, TrustedDeviceServer, validate_socket_path


PRODUCTION_OWNER_FILE = Path('/etc/finova-instance/credentials/owner.sha256')
PRODUCTION_DEVICE_SOCKET = Path('/run/finova-trusted-serve/finova.sock')


def prepare(*,authority,port,digest_file,assets,database,pinned_writer,marker,marker_uid,flags,session_seconds=900,
            device_socket=None, device_allowlist=None):
    require_runtime()
    if type(port) is not int or not 0<=port<=65535: raise StartupError('LOOPBACK_PORT_INVALID')
    if device_socket is None and device_allowlist is None and digest_file == PRODUCTION_OWNER_FILE:
        managed = digest_file.with_name('trusted-devices.json')
        if os.path.lexists(managed):
            device_socket, device_allowlist = PRODUCTION_DEVICE_SOCKET, managed
    endpoint = port
    if device_socket is None and device_allowlist is None:
        owner=browser_owner(authority,digest_file,session_seconds)
    else:
        try:
            if device_socket is None or device_allowlist is None:
                raise ValueError('both trusted device inputs are required')
            validate_socket_path(device_socket)
            owner = TrustedDeviceOwner.from_file(authority, device_allowlist)
            endpoint = device_socket
        except (OSError, ValueError):
            raise StartupError('TRUSTED_DEVICE_CONFIGURATION_REQUIRED') from None
    check_pinned_writer(pinned_writer)
    try: frontend=Assets.load(assets)
    except (OSError,ValueError): raise StartupError('PINNED_FRONTEND_REQUIRED') from None
    gate=WriteGate(marker,marker_uid,flags)
    try:
        store=Store(database)
        store.validate()
        if gate.enabled() and (not os.access(database,os.W_OK) or not os.access(database.parent,os.W_OK|os.X_OK)):
            raise ValueError('WAL directory not writable')
    except (sqlite3.Error,OSError,ValueError):
        raise StartupError('EXACT_V2_WAL_DATABASE_REQUIRED') from None
    return endpoint,owner,frontend,store,gate


def serve(prepared,flags,emit,*,projection=None):
    endpoint,owner,frontend,store,gate=prepared
    drained=False
    next_maintenance=0
    consumers=production_listener(store,gate) if projection is None else nullcontext()
    trusted = isinstance(owner, TrustedDeviceOwner)
    server_type = TrustedDeviceServer if trusted else Server
    views = projection or (host_projection() if store.path == PRODUCTION_DB else Projection())
    with server_type(endpoint,owner,frontend,store,gate,projection=views) as server, consumers:
        listener = 'trusted_device_socket=ready' if trusted else f'loopback_port={server.server_port}'
        emit(f'FINOVA_READY {listener} writes={"on" if gate.enabled() else "off"}')
        try:
            while not flags.stop:
                if flags.off and not drained:
                    gate.disarm_and_drain()
                    emit('FINOVA_WEB_OFF_DRAINED')
                    drained=True
                if projection is None and not drained and monotonic()>=next_maintenance:
                    next_maintenance=monotonic()+60
                    try:
                        from finova_bridge.trash_maintenance import tick
                        tick(store,gate,datetime.now(TAIPEI))
                    except (ApiError,WriteError,sqlite3.Error,ValueError,OSError):
                        emit('FINOVA_TRASH_MAINTENANCE_DEFERRED')
                server.handle_request()
        finally:
            gate.disarm_and_drain()
            if not drained: emit('FINOVA_WEB_OFF_DRAINED')
    emit('FINOVA_STOPPED')
