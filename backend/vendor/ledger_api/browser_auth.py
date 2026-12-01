"""Opt-in literal-loopback sandbox login; no master-token handoff or DB access."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from http.cookies import SimpleCookie, CookieError
from typing import Callable

from .errors import ApiError
from .write_router import HeaderMap, WriteResponse, _json_response

COOKIE = 'ledger_sandbox_session'
PREFIX = '/api/ledger/auth/'
SESSION_PATHS = {PREFIX + name for name in ('session', 'login', 'logout')}
_COOKIE_PATH = '/api/ledger'
_SESSION_RE = re.compile(r'^[A-Za-z0-9_-]{43}$')


@dataclass(frozen=True)
class BrowserSettings:
    enabled: bool = False
    credential_digest: bytes | None = field(default=None, repr=False)
    session_seconds: int = 900

    def __post_init__(self):
        if self.enabled and (self.credential_digest is None or len(self.credential_digest) != 32):
            raise ValueError('browser auth requires a credential digest')
        if isinstance(self.session_seconds, bool) or not isinstance(self.session_seconds, int) or not 5 <= self.session_seconds <= 900:
            raise ValueError('browser session lifetime must be 5..900 seconds')


class BrowserSessions:
    """Process-local, bounded, absolute-expiry sessions. Never returns a bearer."""

    def __init__(self, settings: BrowserSettings, *, clock: Callable[[], float] = time.monotonic):
        self.settings = settings
        self.clock = clock
        self.port = 0  # set from the actual bound socket before serving
        self._sessions: dict[bytes, float] = {}
        self._failures: list[float] = []
        self._lock = threading.RLock()

    def boundary(self, headers: HeaderMap, *, unsafe: bool = False):
        host = f'127.0.0.1:{self.port}'
        if headers.get('Host') != host:
            raise ApiError('FORBIDDEN', '僅限本機沙盒來源')
        if any(k.startswith(('x-forwarded-', 'cf-access-')) or k == 'forwarded' for k in headers):
            raise ApiError('FORBIDDEN', '此沙盒不接受代理驗證')
        origin = headers.get('Origin')
        site = headers.get('Sec-Fetch-Site')
        if (origin is not None and origin != 'http://' + host) or (site is not None and site not in ('same-origin', 'none')):
            raise ApiError('FORBIDDEN', '來源不符')
        if unsafe:
            if origin != 'http://' + host or site != 'same-origin' or headers.get('X-Ledger-CSRF') != '1':
                raise ApiError('FORBIDDEN', '需要同源寫入驗證')
            if (headers.get('Content-Type') or '').split(';')[0].strip().lower() != 'application/json':
                raise ApiError('VALIDATION_ERROR', '必須是 application/json')

    def _key(self, headers: HeaderMap) -> bytes:
        try:
            raw = headers.get('Cookie') or ''
            if len(raw) > 8192 or raw.count(COOKIE + '=') != 1:
                return b''
            cookies = SimpleCookie()
            cookies.load(raw)
            value = cookies[COOKIE].value if COOKIE in cookies else ''
            if not _SESSION_RE.fullmatch(value):
                return b''
            return hashlib.sha256(value.encode()).digest()
        except (CookieError, UnicodeError):
            return b''

    def _prune(self):
        now = self.clock()
        self._sessions = {k: expiry for k, expiry in self._sessions.items() if expiry > now}
        self._failures = [t for t in self._failures if t > now - 60]

    def authenticate(self, headers: HeaderMap) -> str:
        self.boundary(headers, unsafe=True)
        with self._lock:
            self._prune()
            if self._key(headers) not in self._sessions:
                raise ApiError('AUTH_EXPIRED', '沙盒登入已過期，請重新登入')
        return 'web:loopback-sandbox'

    def _cookie(self, value: str, age: int) -> str:
        return f'{COOKIE}={value}; Path={_COOKIE_PATH}; Max-Age={age}; HttpOnly; SameSite=Strict'

    def dispatch(self, method: str, path: str, headers: HeaderMap, read_body: Callable[[int], bytes] | None = None) -> WriteResponse:
        try:
            self.boundary(headers, unsafe=method != 'GET')
            if path == PREFIX + 'session' and method == 'GET':
                with self._lock:
                    self._prune()
                    expiry = self._sessions.get(self._key(headers), 0)
                    data = {'mode': 'loopback-sandbox', 'authenticated': bool(expiry),
                            'expires_in': max(0, int(expiry - self.clock()))}
                return _json_response(200, {'version': 1, 'data': data})
            if path not in (PREFIX + 'login', PREFIX + 'logout') or method != 'POST':
                return _json_response(405, ApiError('METHOD_NOT_ALLOWED', '不支援此方法').body(), extra_headers={'Allow': 'GET' if path.endswith('session') else 'POST'})
            # Strict framing and tiny body cap; credential bodies never reach logs.
            length = headers.get('Content-Length') or ''
            if headers.get('Transfer-Encoding') is not None or not length.isascii() or not length.isdigit() or len(length) > 5:
                raise ApiError('VALIDATION_ERROR', '請求格式錯誤')
            count = int(length)
            if count > 8192:
                raise ApiError('VALIDATION_ERROR', '請求內容超過上限', status=413)
            body = read_body(8193) if read_body else b''
            if len(body) != count:
                raise ApiError('VALIDATION_ERROR', '請求格式錯誤')
            try:
                payload = json.loads(body)
            except (ValueError, UnicodeError, RecursionError):
                raise ApiError('VALIDATION_ERROR', '必須是 JSON 物件') from None
            if not isinstance(payload, dict):
                raise ApiError('VALIDATION_ERROR', '必須是 JSON 物件')
            with self._lock:
                self._prune()
                if path.endswith('logout'):
                    if payload:
                        raise ApiError('VALIDATION_ERROR', '登出不接受欄位')
                    self._sessions.pop(self._key(headers), None)
                    return _json_response(200, {'version': 1, 'data': {'authenticated': False}}, extra_headers={'Set-Cookie': self._cookie('', 0)})
                if len(self._failures) >= 10:
                    raise ApiError('FORBIDDEN', '嘗試過多，請稍後再登入')
                credential = payload.get('credential')
                if set(payload) != {'credential'} or not isinstance(credential, str) or len(credential) > 4096:
                    raise ApiError('VALIDATION_ERROR', '請輸入沙盒登入憑證')
                digest = hashlib.sha256(credential.encode()).digest()
                if not hmac.compare_digest(digest, self.settings.credential_digest or b''):
                    self._failures.append(self.clock())
                    raise ApiError('AUTH_EXPIRED', '沙盒登入憑證無效')
                self._sessions.pop(self._key(headers), None)
                if len(self._sessions) >= 128:
                    self._sessions.pop(next(iter(self._sessions)))
                session = secrets.token_urlsafe(32)
                self._sessions[hashlib.sha256(session.encode()).digest()] = self.clock() + self.settings.session_seconds
                return _json_response(200, {'version': 1, 'data': {'authenticated': True, 'expires_in': self.settings.session_seconds}},
                                      extra_headers={'Set-Cookie': self._cookie(session, self.settings.session_seconds)})
        except ApiError as exc:
            return _json_response(exc.status, exc.body())
