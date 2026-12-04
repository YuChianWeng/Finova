"""Select the v2 store/projection with unchanged owner, assets and write gate."""
import os
import sqlite3
from contextlib import nullcontext
from datetime import datetime
from time import monotonic

from finance_core.errors import WriteError
from finova_v1.gate import WriteGate
from finova_v1.http import Assets,Server
from finova_v1.errors import ApiError
from finova_v1.store import TAIPEI
from finova_v1.runtime import (StartupError,require_runtime,browser_owner,check_pinned_writer)
from .store import Store
from .projection import Projection
from .consumers import production_listener


def prepare(*,authority,port,digest_file,assets,database,pinned_writer,marker,marker_uid,flags,session_seconds=900):
    require_runtime()
    if type(port) is not int or not 0<=port<=65535: raise StartupError('LOOPBACK_PORT_INVALID')
    owner=browser_owner(authority,digest_file,session_seconds)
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
    return port,owner,frontend,store,gate


def serve(prepared,flags,emit,*,projection=None):
    port,owner,frontend,store,gate=prepared
    drained=False
    next_maintenance=0
    consumers=production_listener(store,gate) if projection is None else nullcontext()
    with Server(port,owner,frontend,store,gate,projection=projection or Projection()) as server, consumers:
        emit(f'FINOVA_READY loopback_port={server.server_port} writes={"on" if gate.enabled() else "off"}')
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
