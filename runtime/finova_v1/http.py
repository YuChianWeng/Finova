"""Narrow HTTP/1.1 surface: authenticated v1 API and pinned public shell only."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import base64
import hashlib
from pathlib import Path
import re
import socket
from socketserver import ThreadingMixIn
import sqlite3
import threading

from .errors import ApiError, router_not_found
from .owner_bearer import PREFIX
from .pins import ASSET_SHA256
from .store import catalog, detail, expense_from, recent, SAFE_ID_MAX, strict_json, unavailable
from .write_router import HeaderMap, _json_response
from .history import HistoryReader, capabilities

LOOP = '127.0.0.1'
CATALOG = '/api/ledger/catalog'
TRANSACTIONS = '/api/ledger/transactions'
CAPABILITIES = '/api/ledger/capabilities'
HISTORY = '/api/ledger/history'
DETAIL = re.compile(TRANSACTIONS + r'/([1-9][0-9]{0,15})\Z', re.ASCII)
AUTH = {PREFIX + 'session': 'GET', PREFIX + 'login': 'POST', PREFIX + 'logout': 'POST'}
SHELL = frozenset({'/finance/','/finance/new','/finance/accounts','/finance/transactions',
                   '/finance/reports','/finance/settings','/finance/settings/trash','/finance/settings/categories','/finance/settings/tags','/finance/settings/templates',
                   '/finance/settings/accounts','/finance/settings/accounts/tools','/finance/settings/accounts/cleanup','/finance/settings/accounts/opening','/finance/reconcile',
                   '/finance/settings/card-statements','/finance/settings/exchange','/finance/settings/receivables','/finance/settings/notification-drafts','/finance/planning'})
REQUEST_LINE = re.compile(rb'([A-Z]{1,16}) ([\x21-\x7e]{1,2048}) HTTP/1\.1\r\n')
PATH = re.compile(r'/[A-Za-z0-9_./-]{0,300}', re.ASCII)
HEADER = re.compile(r"[A-Za-z0-9][A-Za-z0-9!#$%&'*+.^`|~-]{0,63}", re.ASCII)
LENGTH = re.compile(r'(?:0|[1-9][0-9]{0,4})', re.ASCII)
MIME = {'.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8',
        '.css':'text/css; charset=utf-8','.png':'image/png','.webmanifest':'application/manifest+json'}
SECURITY = {'X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY','Referrer-Policy':'no-referrer',
            'Cross-Origin-Resource-Policy':'same-origin','Cross-Origin-Opener-Policy':'same-origin',
            'Strict-Transport-Security':'max-age=31536000'}
MAX_BODY = 8192


class Assets:
    def __init__(self, items, csp):
        self.items, self.csp = items, csp

    @classmethod
    def load(cls, root: Path):
        if root.resolve(strict=True) != root or not root.is_dir():
            raise ValueError('pinned assets directory required')
        paths, directories = {}, set()
        for path in root.rglob('*'):
            name = path.relative_to(root).as_posix()
            if path.is_symlink():
                raise ValueError('unexpected asset entry')
            if path.is_dir():
                directories.add(name)
                continue
            if name not in ASSET_SHA256 or not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
                raise ValueError('unexpected asset entry')
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != ASSET_SHA256[name]:
                raise ValueError('unexpected asset digest')
            paths[name] = MIME[path.suffix], data
        if paths.keys() != ASSET_SHA256.keys() or directories != {'assets'}:
            raise ValueError('unexpected static path set')
        inline, = re.findall(rb'<script>(.*?)</script>', paths['index.html'][1], flags=re.S)
        allowed = base64.b64encode(hashlib.sha256(inline).digest()).decode('ascii')
        csp = ("default-src 'none'; script-src 'self' 'sha256-" + allowed + "'; "
               "style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; "
               "connect-src 'self'; manifest-src 'self'; worker-src 'self'; object-src 'none'; "
               "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        return cls(paths, csp)

    def lookup(self, path, query):
        if path in SHELL and (not query or (path == '/finance/' and query == 'source=pwa')):
            return self.items['index.html']
        if path.startswith('/finance/') and not query:
            return self.items.get(path[len('/finance/'):])
        return None


def bad_request():
    return ApiError('VALIDATION_ERROR', '請求格式錯誤')


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_args):
        pass  # No path, peer identity, headers, request contents or traceback.

    def send_error(self, code, *_args, **_kwargs):
        self.request_version = self.protocol_version
        self._failure(ApiError('VALIDATION_ERROR', '請求格式錯誤', status=int(code)))

    def handle_expect_100(self):
        self.send_error(417)
        return False

    def _send(self, status, data, mime, *, cache='private, no-store', extra=None):
        self.close_connection = True
        self.send_response_only(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', cache)
        self.send_header('Connection', 'close')
        self.send_header('Content-Security-Policy', self.server.assets.csp)
        for k, v in SECURITY.items():
            self.send_header(k, v)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if getattr(self, 'command', None) != 'HEAD':
            self.wfile.write(data)

    def _json(self, response):
        extra = {k: v for k, v in response.headers.items() if k in ('Allow','Retry-After')}
        self._send(response.status, response.payload, response.headers['Content-Type'], extra=extra)

    def _success(self, data):
        self._json(_json_response(200, {'version':1,'data':data}))

    def _failure(self, error, *, allow=None):
        self._json(_json_response(error.status, error.body(), extra_headers={'Allow':allow} if allow else None))

    def _headers(self):
        values = {}
        for name, val in self.headers.raw_items():
            key = name.lower()
            if (not HEADER.fullmatch(name) or key in values or len(val) > 8192
                    or any(ord(ch) < 32 or ord(ch) == 127 for ch in val)):
                raise bad_request()
            if key.startswith(('cf-', 'x-original-', 'x-rewrite-')) or key in ('proxy','proxy-authorization'):
                raise ApiError('FORBIDDEN', '不接受轉送身分或改寫標頭')
            values[key] = val.strip(' ')
        if self.headers.defects:
            raise bad_request()
        return HeaderMap(values)

    def _body(self, headers, *, maximum=MAX_BODY):
        length = headers.get('Content-Length', '')
        if not LENGTH.fullmatch(length):
            raise bad_request()
        n = int(length)
        if n > maximum:
            raise ApiError('VALIDATION_ERROR', '請求內容超過上限', status=413)
        raw = self.rfile.read(n)
        if len(raw) != n:
            raise bad_request()
        try:
            payload = strict_json(raw)
        except (ValueError, TypeError, RecursionError, ArithmeticError):
            raise bad_request() from None
        if type(payload) is not dict:
            raise bad_request()
        return raw, payload

    def handle_one_request(self):
        self.close_connection = True
        self.request_version = self.protocol_version
        self.command = None
        try:
            self.raw_requestline = self.rfile.readline(4097)
            if not self.raw_requestline:
                return
            request = REQUEST_LINE.fullmatch(self.raw_requestline)
            if request is None:
                raise bad_request()
            if self.parse_request():
                self.close_connection = True
                self._route(request[2].decode('ascii'))
                self.wfile.flush()
        except ApiError as exc:
            try:
                self._failure(exc, allow='GET' if exc.status == 405 and self.command == 'POST' else None)
            except OSError:
                pass
        except OSError:
            return  # Client disconnected or timed out; no retry/idempotency key rotation.
        except (sqlite3.Error, ValueError):
            try:
                self._failure(unavailable() if self.command == 'POST' else
                              ApiError('DB_BUSY', '帳本暫時無法讀取，請稍後重試'))
            except OSError:
                pass
        finally:
            self.close_connection = True

    def _route(self, target):
        path, sep, query = target.partition('?')
        if not PATH.fullmatch(path) or '//' in path or any(p in ('.','..') for p in path.split('/')) or (sep and not query):
            raise router_not_found()
        headers = self._headers()
        method, owner = self.command, self.server.owner
        owner.boundary(headers)
        if headers.get('Transfer-Encoding') is not None or headers.get('Expect') is not None:
            raise bad_request()
        if method == 'GET' and headers.get('Content-Length') not in (None, '0'):
            raise bad_request()
        if method not in ('GET','POST'):
            allow = AUTH.get(path) or ('GET, POST' if path == TRANSACTIONS and self.server.gate.enabled() else 'GET')
            self._failure(ApiError('METHOD_NOT_ALLOWED', '不支援此方法'), allow=allow)
            return
        if path in AUTH:
            if query:
                raise router_not_found()
            if method != AUTH[path]:
                self._failure(ApiError('METHOD_NOT_ALLOWED', '不支援此方法'), allow=AUTH[path])
                return
            if method == 'GET':
                self._success(owner.require_session(headers))
                return
            owner.boundary(headers, unsafe=True)
            if path.endswith('/login'):
                if headers.get('Authorization') is not None:
                    raise bad_request()
                _, payload = self._body(headers)
                self._success(owner.login(payload))
            else:
                owner.require_session(headers)
                _, payload = self._body(headers)
                self._success(owner.logout(headers, payload))
            return
        portal = getattr(self.server.projection,'portal_route',lambda *_: None)(path,method,query)
        if method == 'POST':
            if not portal and (path != TRANSACTIONS or query):
                raise router_not_found()
            owner.authenticate(headers)
            self.server.gate.check()  # reject before body/DB when off
            maximum=96*1024 if portal==('write','record-extras','attachment') else MAX_BODY
            _, payload = self._body(headers,maximum=maximum)
            parsed = None if portal else self.server.projection.parse(payload)
            try:
                with self.server.gate.admit() as enabled:
                    if portal:
                        result = self.server.store.mutate(portal,payload,enabled,lambda: owner.write_authorization(headers))
                    else:
                        result = self.server.store.create(parsed, enabled, lambda: owner.write_authorization(headers))
            except (sqlite3.Error, OSError, ValueError):
                raise unavailable() from None
            self._success(result)
            return
        id_hit = DETAIL.fullmatch(path)
        if portal or path in (CATALOG, TRANSACTIONS, CAPABILITIES, HISTORY) or id_hit:
            owner.require_session(headers)
            if portal and portal[0] == 'external-read':
                self._success(self.server.projection.portal_read(None, portal, query))
                return
            if path == TRANSACTIONS:
                if query not in ('', 'limit=25&types=expense', 'types=expense&limit=25'):
                    raise bad_request()
            elif query and path != HISTORY and not portal:
                raise bad_request()
            try:
                with self.server.store.reading() as conn:
                    if portal:
                        data = self.server.projection.portal_read(conn,portal,query)
                    elif path == CAPABILITIES:
                        data = self.server.projection.capabilities()
                    elif path == HISTORY:
                        data = self.server.history.page(conn, query)
                    elif path == CATALOG:
                        data = self.server.projection.catalog(conn)
                    elif path == TRANSACTIONS:
                        data = self.server.projection.recent(conn,query=query)
                    else:
                        row_id = int(id_hit[1])
                        if row_id > SAFE_ID_MAX:
                            raise router_not_found()
                        data = self.server.projection.detail(conn, row_id)
            except (sqlite3.Error, OSError, ValueError):
                raise ApiError('DB_BUSY', '帳本暫時無法讀取，請稍後重試') from None
            self._success(data)
            return
        if path in ('/', '/finance') and not query:
            self._send(302, b'', 'text/plain; charset=utf-8', cache='no-store', extra={'Location':'/finance/'})
            return
        asset = self.server.assets.lookup(path, query)
        if asset is None:
            raise router_not_found()
        mime, data = asset
        self._send(200, data, mime, cache='no-store')


class V1Projection:
    parse=staticmethod(expense_from)
    capabilities=staticmethod(capabilities)
    catalog=staticmethod(catalog)
    @staticmethod
    def recent(c,query=''):
        return recent(c)
    detail=staticmethod(detail)


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = False
    timeout = 0.15
    request_queue_size = 32

    def __init__(self, port, owner, assets, store, gate, *, projection=None):
        self.owner, self.assets, self.store, self.gate = owner, assets, store, gate
        self.projection=projection or V1Projection()
        self.history = getattr(self.projection,'history',None) or HistoryReader()
        self._slots = threading.BoundedSemaphore(24)
        address = port if self.address_family == socket.AF_UNIX else (LOOP, port)
        super().__init__(address, Handler)

    def server_bind(self):
        # HTTPServer.server_bind calls getfqdn; there is no reason for runtime DNS
        # resolution for a literal loopback-only listener.
        from socketserver import TCPServer
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def verify_request(self, request, client_address):
        return client_address[0] == LOOP

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            request.settimeout(4)
            def expire():
                try:
                    request.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            deadline = threading.Timer(12, expire)
            deadline.start()
            try:
                super().process_request_thread(request, client_address)
            finally:
                deadline.cancel()
                deadline.join()
        finally:
            self._slots.release()

    def handle_error(self, *_args):
        # Base mixes client location + full exception into stderr; never use it.
        pass
