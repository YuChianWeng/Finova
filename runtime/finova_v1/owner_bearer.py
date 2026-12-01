"""Owner bearer for native HTTPS Serve -> loopback HTTP."""
from contextlib import contextmanager
import hashlib
import hmac
import re
import secrets
import threading
import time
from .errors import ApiError, validation_error

PREFIX = '/api/ledger/auth/'
OWNER_ACTOR = 'web:finova-v1-owner'
PRODUCTION_AUTHORITY = 'finova.example.invalid:18450'
PRODUCTION_LOOPBACK_PORT = 18452
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}', re.ASCII)
BEARER = re.compile(r'Bearer ([A-Za-z0-9_-]{43})', re.ASCII)


class OwnerSessions:
    def __init__(self, digest, authority, *, seconds=900, clock=time.monotonic):
        if type(digest) is not bytes or len(digest) != 32 or type(seconds) is not int or not 5 <= seconds <= 900:
            raise ValueError('invalid owner configuration')
        # Runtime callers are the fixed launcher and a path-confined .test harness.
        self._host = authority
        self._origin = 'https://' + authority
        self._owner_digest = digest
        self._seconds = seconds
        self._clock = clock
        self._lock = threading.RLock()
        self._token_digest = None
        self._deadline = 0.0
        self._failures = []

    def boundary(self, headers, *, unsafe=False):
        origin, site = headers.get('Origin'), headers.get('Sec-Fetch-Site')
        # Native Serve's two scope headers constrain routing, never authenticate.
        if (headers.get('Host') != self._host or headers.get('X-Forwarded-Host') != self._host
                or headers.get('X-Forwarded-Proto') != 'https'
                or 'tailscale-funnel-request' in headers
                or origin not in (None, self._origin) or site not in (None, 'same-origin', 'none')):
            raise ApiError('FORBIDDEN', '僅接受此 HTTPS 同源入口')
        if unsafe:
            if origin != self._origin or site != 'same-origin' or headers.get('X-Ledger-CSRF') != '1':
                raise ApiError('FORBIDDEN', '需要同源寫入驗證')
            if (headers.get('Content-Type') or '').split(';')[0].strip().lower() != 'application/json':
                raise validation_error({'body': ['必須是 application/json']})

    def _clear(self):
        self._token_digest = None
        self._deadline = 0.0

    def require_session(self, headers):
        match = BEARER.fullmatch(headers.get('Authorization', ''))
        with self._lock:
            remaining = self._deadline - self._clock()
            if remaining <= 0:
                self._clear()
            if (not match or self._token_digest is None or not hmac.compare_digest(
                    self._token_digest, hashlib.sha256(match[1].encode('ascii')).digest())):
                raise ApiError('AUTH_EXPIRED', '登入已過期，請重新登入')
            return {'authenticated': True, 'expires_in': int(remaining)}

    def login(self, payload):
        if (set(payload) != {'credential'} or type(payload['credential']) is not str
                or not TOKEN.fullmatch(payload['credential'])):
            raise ApiError('VALIDATION_ERROR', '登入憑證格式不符')
        with self._lock:
            now = self._clock()
            self._failures = [t for t in self._failures if t > now - 60]
            if len(self._failures) >= 10:
                raise ApiError('FORBIDDEN', '嘗試過多，請稍後再登入')
            if not hmac.compare_digest(self._owner_digest, hashlib.sha256(payload['credential'].encode('ascii')).digest()):
                self._failures.append(now)  # global, no client identity/rate header
                raise ApiError('AUTH_EXPIRED', '登入憑證無效')
            token = secrets.token_urlsafe(32)
            self._token_digest = hashlib.sha256(token.encode('ascii')).digest()
            self._deadline = self._clock() + self._seconds
            return {'authenticated': True, 'access_token': token, 'expires_in': self._seconds}

    def logout(self, headers, payload):
        with self._lock:
            self.require_session(headers)
            if payload:
                raise ApiError('VALIDATION_ERROR', '登出不接受欄位')
            self._clear()
        return {'authenticated': False}

    def authenticate(self, headers):
        self.boundary(headers, unsafe=True)
        self.require_session(headers)
        return OWNER_ACTOR

    @contextmanager
    def write_authorization(self, headers):
        # Recheck after SQLite obtains its write lock. Serialize logout and
        # rotation with the final authorization/insert/commit section only.
        with self._lock:
            self.authenticate(headers)
            yield
