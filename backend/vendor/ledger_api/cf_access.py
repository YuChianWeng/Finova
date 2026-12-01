"""Explicit CF Access sandbox trust boundary; never enables a listener itself.

Crypto is exclusively PyJWT/cryptography. Only configured team metadata selects
trust; token URLs and forwarding headers never do. Python-only fetch injection
is a fixture seam, not an environment/CLI insecure mode.
"""
from __future__ import annotations

import ipaddress
import json
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

from .errors import ApiError
from .write_router import HeaderMap

JWKS_TTL_SECONDS = 300
JWKS_REFRESH_SECONDS = 30
JWKS_TIMEOUT_SECONDS = 4
JWKS_MAX_BYTES = 65536
JWKS_MAX_KEYS = 8
JWT_MAX_BYTES = 16384
CLOCK_SKEW_SECONDS = 30
_LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
_TEAM = re.compile(r'https://' + _LABEL + r'\.cloudflareaccess\.com')
_KID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?")
_COMPACT = re.compile(r'[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+')


def _valid_origin(value: str) -> bool:
    try:
        parts = urlsplit(value)
        host = parts.hostname or ''
        port = parts.port
        if (parts.scheme != 'https' or parts.path or parts.query or parts.fragment
                or parts.username is not None or parts.password is not None
                or len(host) > 253 or '.' not in host
                or not all(re.fullmatch(_LABEL, x) for x in host.split('.'))):
            return False
        try:
            ipaddress.ip_address(host)
            return False
        except ValueError:
            pass
        if port is not None and (not 1 <= port <= 65535 or port == 443):
            return False
        return value == 'https://' + host + (f':{port}' if port is not None else '')
    except (ValueError, TypeError):
        return False


@dataclass(frozen=True)
class AccessSettings:
    enabled: bool = False
    team_domain: str = ''
    audience: str = ''
    emails: tuple[str, ...] = ()
    external_origin: str = ''

    def __post_init__(self) -> None:
        if not self.enabled:
            if self.team_domain or self.audience or self.emails or self.external_origin:
                raise ValueError('remote settings require explicit CF Access mode')
            return
        if not _TEAM.fullmatch(self.team_domain):
            raise ValueError('exact HTTPS Cloudflare team domain required')
        if not re.fullmatch(r'[a-f0-9]{64}', self.audience):
            raise ValueError('one exact application AUD tag required')
        if (not isinstance(self.emails, tuple) or not 1 <= len(self.emails) <= 16
                or len(set(self.emails)) != len(self.emails)
                or any(not isinstance(e, str) or not 3 <= len(e) <= 190
                       or not _EMAIL.fullmatch(e) for e in self.emails)):
            raise ValueError('bounded exact user email allowlist required')
        if not _valid_origin(self.external_origin):
            raise ValueError('one canonical external HTTPS origin required')

    @property
    def jwks_url(self) -> str:
        return self.team_domain + '/cdn-cgi/access/certs'

    @property
    def external_host(self) -> str:
        return self.external_origin.removeprefix('https://')


class TrustUnavailable(RuntimeError):
    """Fixed diagnostic; never includes network responses, keys or tokens."""


# A disposable fetch child gives a hard wall-clock bound, including DNS/TLS and
# slow-trickle responses. subprocess.run kills/reaps it on timeout. It receives
# no JWT, cookies or Authorization; stdout is capped public JWKS bytes only.
_FETCH = r'''
import ssl, sys, urllib.request
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None
url, ca = sys.argv[1:3]
context = ssl.create_default_context(cafile=ca or None)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=context), NoRedirect())
request = urllib.request.Request(url, headers={'Accept': 'application/json'})
with opener.open(request, timeout=2) as response:
    if response.status != 200 or response.geturl() != url:
        raise ValueError()
    length = response.headers.get('Content-Length')
    if length is not None and (not length.isdigit() or int(length) > 65536):
        raise ValueError()
    body = response.read(65537)
    if not 0 < len(body) <= 65536:
        raise ValueError()
    sys.stdout.buffer.write(body)
'''


def _fetch_https_jwks(url: str, *, ca_file: str = '') -> bytes:
    """TLS-on bounded fetch; ca_file is Python-only fixture trust, never an env setting."""
    if urlsplit(url).scheme != 'https':
        raise TrustUnavailable('JWKS unavailable')
    try:
        result = subprocess.run(
            [sys.executable, '-I', '-c', _FETCH, url, ca_file],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=JWKS_TIMEOUT_SECONDS, check=False,
        )
        if result.returncode or not 0 < len(result.stdout) <= JWKS_MAX_BYTES:
            raise TrustUnavailable('JWKS unavailable')
        return result.stdout
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise TrustUnavailable('JWKS unavailable') from None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON member')
        result[key] = value
    return result


def _json_object(raw: bytes) -> dict:
    def no_constant(_value):
        raise ValueError('invalid JSON number')
    value = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=no_constant)
    if not isinstance(value, dict):
        raise ValueError('JSON object required')
    return value


class AccessVerifier:
    """One bounded key set, one refresh lock/cooldown, no per-kid memory growth."""

    def __init__(self, settings: AccessSettings, *,
                 fetch_jwks: Callable[[], bytes] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if not settings.enabled:
            raise ValueError('CF Access mode required')
        # Optional dependency: legacy deployments never import the crypto stack.
        import jwt
        from jwt.algorithms import RSAAlgorithm
        from jwt.utils import base64url_decode
        self._jwt = jwt
        self._rsa = RSAAlgorithm
        self._base64url_decode = base64url_decode
        self.settings = settings
        self._fetch = fetch_jwks or (lambda: _fetch_https_jwks(settings.jwks_url))
        self._clock = clock
        self._keys: dict[str, Any] = {}
        self._expires = float('-inf')
        self._next_refresh = float('-inf')
        self._lock = threading.Lock()

    def _parse_keys(self, raw: bytes) -> dict[str, Any]:
        if not isinstance(raw, bytes) or not 0 < len(raw) <= JWKS_MAX_BYTES:
            raise ValueError('JWKS bounds')
        value = _json_object(raw)
        items = value.get('keys')
        if not isinstance(items, list) or not 1 <= len(items) <= JWKS_MAX_KEYS:
            raise ValueError('JWKS key count')
        keys = {}
        for item in items:
            if (not isinstance(item, dict) or item.get('kty') != 'RSA'
                    or item.get('alg', 'RS256') != 'RS256'
                    or item.get('use', 'sig') != 'sig'
                    or ('key_ops' in item and item['key_ops'] != ['verify'])
                    or any(k in item for k in ('d', 'p', 'q', 'dp', 'dq', 'qi', 'oth', 'jku', 'x5u'))):
                raise ValueError('JWKS key type')
            kid = item.get('kid')
            if not isinstance(kid, str) or not _KID.fullmatch(kid) or kid in keys:
                raise ValueError('JWKS key id')
            # Bounds before handing integers to the maintained key parser.
            if (not isinstance(item.get('n'), str) or not 342 <= len(item['n']) <= 683
                    or item.get('e') != 'AQAB'):
                raise ValueError('JWKS RSA bounds')
            key = self._rsa.from_jwk(json.dumps(item))
            if not 2048 <= key.key_size <= 4096:
                raise ValueError('JWKS RSA size')
            keys[kid] = key
        return keys

    def _refresh_locked(self) -> None:
        now = self._clock()
        if now < self._next_refresh:
            return
        self._next_refresh = now + JWKS_REFRESH_SECONDS
        try:
            keys = self._parse_keys(self._fetch())
        except Exception:
            # Do not extend an old key set on failure. Known keys remain usable
            # only until its original monotonic TTL, never stale-if-error.
            return
        self._keys = keys
        self._expires = self._clock() + JWKS_TTL_SECONDS

    def prime(self) -> None:
        with self._lock:
            self._refresh_locked()
            if not self._keys or self._clock() >= self._expires:
                raise TrustUnavailable('JWKS unavailable')

    def _key(self, kid: str):
        with self._lock:
            if self._clock() >= self._expires or kid not in self._keys:
                self._refresh_locked()
            if self._clock() >= self._expires or kid not in self._keys:
                raise ApiError('AUTH_EXPIRED', '身分驗證無效或已過期')
            return self._keys[kid]

    def boundary(self, headers: HeaderMap, *, unsafe: bool = False) -> None:
        # Forwarded / X-Forwarded-* / CF visitor/email headers are informational
        # only. They neither repair Host/Origin nor authenticate the request.
        if headers.get('Host') != self.settings.external_host:
            raise ApiError('FORBIDDEN', '來源不符')
        if headers.get('Authorization') is not None:
            raise ApiError('FORBIDDEN', '此模式僅接受 Access 身分驗證')
        origin = headers.get('Origin')
        site = headers.get('Sec-Fetch-Site')
        if ((origin is not None and origin != self.settings.external_origin)
                or (site is not None and site not in ('same-origin', 'none'))):
            raise ApiError('FORBIDDEN', '來源不符')
        if unsafe:
            if (origin != self.settings.external_origin or site != 'same-origin'
                    or headers.get('X-Ledger-CSRF') != '1'):
                raise ApiError('FORBIDDEN', '需要同源寫入驗證')
            if (headers.get('Content-Type') or '').split(';')[0].strip().lower() != 'application/json':
                raise ApiError('VALIDATION_ERROR', '必須是 application/json')
        if headers.get('Transfer-Encoding') is not None:
            raise ApiError('VALIDATION_ERROR', '請求格式錯誤')
        length = headers.get('Content-Length')
        if length is not None and (not length.isascii() or not length.isdigit() or len(length) > 10):
            raise ApiError('VALIDATION_ERROR', '請求格式錯誤')

    def authenticate(self, headers: HeaderMap, *, unsafe: bool = False) -> str:
        self.boundary(headers, unsafe=unsafe)
        token = headers.get('Cf-Access-Jwt-Assertion') or ''
        try:
            if len(token) > JWT_MAX_BYTES or not _COMPACT.fullmatch(token):
                raise ValueError('JWT format')
            header_segment, payload_segment, _signature = token.split('.')
            header = _json_object(self._base64url_decode(header_segment))
            # Reject URL/key/critical extension headers rather than following or
            # interpreting them. This header is untrusted until signature check.
            if (set(header) != {'alg', 'kid', 'typ'} or header.get('alg') != 'RS256'
                    or header.get('typ') != 'JWT'
                    or not isinstance(header.get('kid'), str)
                    or not _KID.fullmatch(header['kid'])):
                raise ValueError('JWT header')
            # Duplicate claim names / NaN / non-object JSON must not be silently
            # normalised by a permissive JSON decoder. No claim is trusted here.
            _json_object(self._base64url_decode(payload_segment))
            claims = self._jwt.decode(
                token, self._key(header['kid']), algorithms=['RS256'],
                issuer=self.settings.team_domain, audience=self.settings.audience,
                leeway=CLOCK_SKEW_SECONDS,
                options={'require': ['iss', 'aud', 'exp', 'iat', 'nbf', 'sub', 'email', 'type', 'identity_nonce'],
                         'verify_signature': True, 'verify_exp': True, 'verify_iat': True,
                         'verify_nbf': True, 'verify_iss': True, 'verify_aud': True},
            )
            if (any(type(claims[name]) is not int for name in ('exp', 'iat', 'nbf'))
                    or not 0 <= claims['iat'] < claims['exp']
                    or not 0 <= claims['nbf'] < claims['exp']
                    or claims['aud'] not in (self.settings.audience, [self.settings.audience])
                    or claims['type'] != 'app'
                    or not isinstance(claims['sub'], str) or not 1 <= len(claims['sub']) <= 128
                    or not claims['sub'].isascii() or not claims['sub'].isprintable()
                    or not isinstance(claims['identity_nonce'], str)
                    or not 1 <= len(claims['identity_nonce']) <= 256
                    or any(name in claims for name in ('common_name', 'service_token_id', 'service_token_status'))):
                raise ValueError('user application token required')
            email = claims['email']
            if not isinstance(email, str) or not 3 <= len(email) <= 190 or not _EMAIL.fullmatch(email):
                raise ValueError('user email required')
        except ApiError:
            raise
        except Exception:
            raise ApiError('AUTH_EXPIRED', '身分驗證無效或已過期') from None
        if email not in self.settings.emails:
            raise ApiError('FORBIDDEN', '沒有權限')
        return 'web:' + email
