"""Finova Web authentication for an isolated Tailscale Serve Unix upstream."""
from contextlib import contextmanager
from ipaddress import ip_address, ip_network
import json
import os
import re
import socket
from socketserver import TCPServer
import stat
import struct

from finova_v1.errors import ApiError
from finova_v1.http import Server
from finova_v1.owner_bearer import OWNER_ACTOR, OwnerSessions
from finova_v1.runtime import private_regular
from finova_v1.write_router import HeaderMap


TAILNETS = (ip_network('100.64.0.0/10'), ip_network('fd7a:115c:a1e0::/48'))
AUTH_MODE = 'tailscale-device'


def _tailnet_ip(value):
    if type(value) is not str or '%' in value:
        raise ValueError('expected a single Tailscale address')
    address = ip_address(value)
    if not any(address in network for network in TAILNETS):
        raise ValueError('expected a Tailscale address')
    return address


class TrustedDeviceOwner:
    def __init__(self, authority, devices):
        self._host = authority
        self._origin = 'https://' + authority
        entries = {}
        if not isinstance(devices, list) or not 0 < len(devices) <= 32:
            raise ValueError('expected a nonempty device allowlist')
        for device in devices:
            if not isinstance(device, dict) or device.keys() != {'ip', 'login'}:
                raise ValueError('device requires an address and a Tailscale account')
            address = _tailnet_ip(device['ip'])
            login = device['login']
            if address in entries or type(login) is not str or not re.fullmatch(r'[!-~]{1,254}', login) or '@' not in login:
                raise ValueError('invalid device allowlist entry')
            entries[address] = login
        self._devices = entries

    @classmethod
    def from_file(cls, authority, path):
        raw = private_regular(path, 16384).read_text(encoding='utf-8')
        return cls(authority, json.loads(raw))

    def _browser_headers(self, headers):
        # Native Tailscale Serve sets Host to localhost for its Unix upstream.
        # The outer authority still has to match its X-Forwarded-Host exactly.
        if headers.get('Host') == 'localhost' and headers.get('X-Forwarded-Host') == self._host:
            return HeaderMap(dict(headers) | {'host': self._host})
        return headers

    def boundary(self, headers, *, unsafe=False):
        # A companion app can navigate to the shell. Ledger authorization below
        # still runs the strict origin check against the original request.
        if (not unsafe and headers.get('Origin') is None
                and headers.get('Sec-Fetch-Mode') == 'navigate' and headers.get('Sec-Fetch-Dest') == 'document'):
            headers = HeaderMap(dict(headers) | {'sec-fetch-site': 'none'})
        OwnerSessions.boundary(self, self._browser_headers(headers), unsafe=unsafe)

    def require_session(self, headers):
        OwnerSessions.boundary(self, self._browser_headers(headers))
        try:
            allowed = self._devices.get(_tailnet_ip(headers.get('X-Forwarded-For')))
        except ValueError:
            allowed = None
        if (allowed is None or headers.get('Tailscale-User-Login') != allowed
                or headers.get('Authorization') is not None):
            raise ApiError('FORBIDDEN', '此裝置未獲准存取帳本')
        return {'authenticated': True, 'mode': AUTH_MODE}

    def login(self, _payload):
        raise ApiError('METHOD_NOT_ALLOWED', '此入口使用指定 Tailscale 裝置')

    def logout(self, headers, payload):
        self.require_session(headers)
        if payload:
            raise ApiError('VALIDATION_ERROR', '鎖定不接受欄位')
        return {'authenticated': False}

    def authenticate(self, headers):
        self.boundary(headers, unsafe=True)
        self.require_session(headers)
        return OWNER_ACTOR

    @contextmanager
    def write_authorization(self, headers):
        self.authenticate(headers)
        yield


def validate_socket_path(path, *, require_free=False):
    if not hasattr(socket, 'SO_PEERCRED'):
        raise ValueError('Linux Unix peer credentials required')
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError('expected an absolute Serve socket path')
    parent = path.parent.stat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
        raise ValueError('Serve socket requires an owner-only runtime directory')
    if os.path.lexists(path):
        existing = path.lstat()
        if require_free or not stat.S_ISSOCK(existing.st_mode) or existing.st_uid != os.geteuid():
            raise ValueError('unexpected Serve socket destination')


class TrustedDeviceServer(Server):
    address_family = socket.AF_UNIX
    _proxy_uid = 0  # Linux tailscaled opens the upstream socket as root.

    def __init__(self, path, owner, assets, store, gate, *, projection=None):
        validate_socket_path(path, require_free=True)
        self._path = path
        self._inode = None
        super().__init__(str(path), owner, assets, store, gate, projection=projection)

    def server_bind(self):
        TCPServer.server_bind(self)
        self._inode = self._path.lstat().st_ino
        self._path.chmod(0o600)
        self.server_name = 'finova-private'
        self.server_port = None

    def verify_request(self, request, _address):
        try:
            _, uid, _ = struct.unpack('3i', request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i')))
        except (OSError, struct.error):
            return False
        return uid == self._proxy_uid

    def server_close(self):
        try:
            super().server_close()
        finally:
            try:
                if self._path.lstat().st_ino == self._inode:
                    self._path.unlink()
            except FileNotFoundError:
                pass
