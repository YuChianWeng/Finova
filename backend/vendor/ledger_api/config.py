"""Startup configuration and the production-path guard.

``LEDGER_DB_PATH`` must point at a migrated (``schema_version == 2``) private
copy.  A production path is refused before the server binds, unless
``LEDGER_ALLOW_PRODUCTION_READONLY=1`` is set.  Even with that flag the API
still opens every connection through :func:`finance_core.db.open_readonly`
(``mode=ro`` + ``PRAGMA query_only=ON``); this build deliberately does not add
a second SQLite entry point, so ``finance_core.db``'s own production refusal
remains in force as defence in depth.

P2-C2a adds the write-side settings (appendix C §4.1) and their **startup**
fail-closed checks: a forbidden/empty ``LEDGER_WRITE_ALLOW_ROOTS``, a database
outside every allow-root, a body limit out of range or a token file with unsafe
permissions stops ``python -m ledger_api`` before ``create_server`` is reached,
so no listener is ever created.  The router itself is not mounted on the
transport by this card; that wiring is P2-C2b.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from typing import Mapping

from finance_core import db as core_db

from .write_router import (
    DEFAULT_MAX_BODY_BYTES,
    FORBIDDEN_WRITE_ROOTS,
    MAX_BODY_CEILING,
    WriteSettings,
    is_header_name,
    token_sha256,
)
from .browser_auth import BrowserSettings
from .cf_access import AccessSettings

DEFAULT_PORT = 4176
DEFAULT_DB_PATH = ""

#: §4.1: ``LEDGER_REQUEST_TIMEOUT`` default (seconds).  A socket read that
#: exceeds it answers ``503 DB_BUSY`` (retryable); the contract deliberately has
#: no 504.
DEFAULT_REQUEST_TIMEOUT = 15.0
MAX_REQUEST_TIMEOUT = 300.0

#: §4.1: the only accepted values of ``LEDGER_WRITE_ENABLED``.
WRITE_ENABLED_VALUES = ("", "0", "1")

#: §4.1: a token may not live in ``~/.config/ledger-sandbox/env``; the value is
#: the path of a ``0600`` file holding it.
TOKEN_FILE_ENV = "LEDGER_WRITE_TOKEN_FILE"
MIN_TOKEN_LENGTH = 16
MAX_TOKEN_LENGTH = 4096



class ConfigError(RuntimeError):
    """The process cannot start with the given configuration."""

    def __init__(self, code: str, message: str, *, exit_code: int = 3) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.exit_code = exit_code


@dataclass(frozen=True)
class Config:
    db_path: str
    port: int
    allow_production_readonly: bool = False
    #: Resolved document root for the Finova SPA under ``/finance/``; ``None``
    #: keeps the service API-only (the pre-LEDGER-1D behaviour).
    static_dir: str | None = None
    # Tests inject a fixed clock; production leaves this as None.
    now: object | None = None
    #: P2-C2a write-router settings (appendix C §4.1).  Defaults to disabled, so
    #: every existing deployment keeps its GET-only behaviour untouched.
    writes: WriteSettings = WriteSettings()
    #: §4.1: one socket read may not block longer than this; enforced by the
    #: transport (P2-C2b), not by the router, which never touches a socket.
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT
    browser: BrowserSettings = BrowserSettings()
    access: AccessSettings = AccessSettings()


def is_production_path(path: str) -> bool:
    """True when *path* is the production database, or a link to it.

    Uses the same canonical/symlink/inode checks as the finance-core guard so a
    symlink or a hard link cannot sneak past this pre-check.
    """

    try:
        return core_db.production_refusal_reason(path) is not None
    except Exception:  # fail closed: an unverifiable identity is not safe
        return True


def _overlaps(path: str, blocked: str, *, descendants: bool) -> bool:
    """True when *path* is *blocked*, contains it, or (optionally) sits inside it.

    A root that merely *contains* a forbidden directory (``/home`` contains
    ``/home/ubuntu``) widens the write surface to production just as effectively
    as the forbidden path itself, so both directions are refused for equality
    and containment.  ``descendants`` additionally refuses roots *inside* the
    protected data directories; it stays False for ``/`` and ``/home/ubuntu`` so
    the appendix's own example root (``.../private-data/ledger-test``) remains
    legal.
    """

    if path == blocked:
        return True
    if blocked.startswith(path + os.sep):
        return True
    return descendants and path.startswith(blocked + os.sep)


def _write_root(raw: str) -> str:
    """Validate one ``LEDGER_WRITE_ALLOW_ROOTS`` member (appendix C §4.1/§4.3.1)."""

    if not os.path.isabs(raw):
        raise ConfigError("WRITE_CONFIG_INVALID", f"LEDGER_WRITE_ALLOW_ROOTS 必須是絕對路徑：{raw}", exit_code=2)
    if ".." in raw.split(os.sep):
        raise ConfigError("WRITE_CONFIG_INVALID", f"LEDGER_WRITE_ALLOW_ROOTS 不可包含 ..：{raw}", exit_code=2)
    resolved = os.path.realpath(raw)
    if not os.path.isdir(resolved):
        raise ConfigError(
            "WRITE_CONFIG_INVALID", f"LEDGER_WRITE_ALLOW_ROOTS 成員必須存在且是目錄：{raw}", exit_code=2
        )
    for blocked, descendants in FORBIDDEN_WRITE_ROOTS:
        if _overlaps(resolved, blocked, descendants=descendants):
            raise ConfigError(
                "WRITE_CONFIG_INVALID",
                f"LEDGER_WRITE_ALLOW_ROOTS 不得包含禁用路徑：{resolved}（與 {blocked} 重疊）",
                exit_code=2,
            )
    return resolved


def _write_roots(value: str) -> tuple[str, ...]:
    roots: list[str] = []
    for member in value.split(os.pathsep):
        text = member.strip()
        if not text:
            continue
        resolved = _write_root(text)
        if resolved not in roots:
            roots.append(resolved)
    return tuple(roots)


def _under_roots(db_path: str, roots: tuple[str, ...]) -> bool:
    target = os.path.realpath(db_path)
    return any(target == root or target.startswith(root + os.sep) for root in roots)


def _max_body_bytes(value: str) -> int:
    text = value.strip()
    if not text:
        return DEFAULT_MAX_BODY_BYTES
    try:
        limit = int(text)
    except ValueError as exc:
        raise ConfigError("WRITE_CONFIG_INVALID", "LEDGER_MAX_BODY_BYTES 必須是整數", exit_code=2) from exc
    if not 0 < limit <= MAX_BODY_CEILING:
        raise ConfigError(
            "WRITE_CONFIG_INVALID",
            f"LEDGER_MAX_BODY_BYTES 必須介於 1 與 {MAX_BODY_CEILING}",
            exit_code=2,
        )
    return limit


def _request_timeout(value: str) -> float:
    """§4.1: seconds a socket read may block; invalid values fail at startup."""

    text = value.strip()
    if not text:
        return DEFAULT_REQUEST_TIMEOUT
    try:
        seconds = float(text)
    except ValueError as exc:
        raise ConfigError("CONFIG_ERROR", "LEDGER_REQUEST_TIMEOUT 必須是數字", exit_code=2) from exc
    if not 0 < seconds <= MAX_REQUEST_TIMEOUT or seconds != seconds:  # NaN-safe
        raise ConfigError(
            "CONFIG_ERROR",
            f"LEDGER_REQUEST_TIMEOUT 必須介於 0 與 {MAX_REQUEST_TIMEOUT:g} 秒",
            exit_code=2,
        )
    return seconds


def _actor_header(value: str) -> str | None:
    text = value.strip()
    if not text:
        return None
    if not is_header_name(text):
        raise ConfigError("WRITE_CONFIG_INVALID", "LEDGER_ACTOR_HEADER 必須是合法的 HTTP header 名稱", exit_code=2)
    return text


def _token_digest(value: str) -> bytes | None:
    """Read ``LEDGER_WRITE_TOKEN_FILE`` and keep only its SHA-256 digest.

    The file itself must be private: group/other permission bits are refused,
    the same rule §4.1 applies to ``~/.config/ledger-sandbox/env``.  A token in
    the environment is never accepted — that is the file the appendix forbids
    holding one.
    """

    text = value.strip()
    if not text:
        return None
    if not os.path.isabs(text):
        raise ConfigError("WRITE_CONFIG_INVALID", f"{TOKEN_FILE_ENV} 必須是絕對路徑", exit_code=2)
    if ".." in text.split(os.sep):
        raise ConfigError("WRITE_CONFIG_INVALID", f"{TOKEN_FILE_ENV} 不可包含 ..", exit_code=2)
    if not os.path.isfile(text):
        raise ConfigError("WRITE_CONFIG_INVALID", f"{TOKEN_FILE_ENV} 不是檔案：{text}", exit_code=2)
    mode = os.stat(text).st_mode & 0o777
    if mode & 0o077:
        raise ConfigError(
            "WRITE_CONFIG_INVALID",
            f"{TOKEN_FILE_ENV} 權限必須是 0600（目前 {mode:04o}）",
            exit_code=2,
        )
    with open(text, "rb") as handle:
        raw = handle.read(MAX_TOKEN_LENGTH + 1)
    if len(raw) > MAX_TOKEN_LENGTH:
        raise ConfigError("WRITE_CONFIG_INVALID", f"{TOKEN_FILE_ENV} 內容過長", exit_code=2)
    try:
        token = raw.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise ConfigError("WRITE_CONFIG_INVALID", f"{TOKEN_FILE_ENV} 必須是 UTF-8", exit_code=2) from exc
    if not MIN_TOKEN_LENGTH <= len(token) <= MAX_TOKEN_LENGTH or any(ord(character) < 0x21 for character in token):
        raise ConfigError(
            "WRITE_CONFIG_INVALID",
            f"{TOKEN_FILE_ENV} 內容必須是 {MIN_TOKEN_LENGTH}..{MAX_TOKEN_LENGTH} 個可視字元",
            exit_code=2,
        )
    return token_sha256(token)


def write_settings(
    values: Mapping[str, str], *, db_path: str, allow_production_readonly: bool
) -> WriteSettings:
    """Resolve §4.1's write variables, failing closed before a listener exists."""

    raw_enabled = values.get("LEDGER_WRITE_ENABLED", "").strip()
    if raw_enabled not in WRITE_ENABLED_VALUES:
        raise ConfigError("WRITE_CONFIG_INVALID", "LEDGER_WRITE_ENABLED 只接受 0 或 1", exit_code=2)
    enabled = raw_enabled == "1"
    if enabled and allow_production_readonly:
        # §13.4: the sandbox must never aim at the production ledger, and the
        # read-only escape hatch must not become a write switch.
        raise ConfigError(
            "WRITE_CONFIG_INVALID",
            "LEDGER_WRITE_ENABLED=1 不得搭配 LEDGER_ALLOW_PRODUCTION_READONLY=1",
            exit_code=2,
        )
    roots = _write_roots(values.get("LEDGER_WRITE_ALLOW_ROOTS", ""))
    if enabled and not roots:
        # §4.1/§4.3.1: fail closed.  An empty allow-list authorises nothing, so
        # starting a write service with one would be a silent lie.
        raise ConfigError(
            "WRITE_CONFIG_INVALID",
            "LEDGER_WRITE_ENABLED=1 時 LEDGER_WRITE_ALLOW_ROOTS 不可為空（fail closed）",
            exit_code=2,
        )
    if enabled and not _under_roots(db_path, roots):
        raise ConfigError(
            "WRITE_CONFIG_INVALID",
            f"LEDGER_DB_PATH 不在 LEDGER_WRITE_ALLOW_ROOTS 之內：{db_path}",
            exit_code=2,
        )
    return WriteSettings(
        enabled=enabled,
        max_body_bytes=_max_body_bytes(values.get("LEDGER_MAX_BODY_BYTES", "")),
        allow_roots=roots,
        actor_header=_actor_header(values.get("LEDGER_ACTOR_HEADER", "")),
        token_sha256=_token_digest(values.get(TOKEN_FILE_ENV, "")),
    )



_ACCESS_ENV = {
    'LEDGER_CF_ACCESS_TEAM_DOMAIN', 'LEDGER_CF_ACCESS_AUD',
    'LEDGER_CF_ACCESS_EMAILS', 'LEDGER_EXTERNAL_ORIGIN',
}
_REMOTE_ENV = _ACCESS_ENV | {
    'LEDGER_AUTH_MODE', 'LEDGER_DB_PATH', 'LEDGER_PORT', 'LEDGER_STATIC_DIR',
    'LEDGER_WRITE_ENABLED', 'LEDGER_WRITE_ALLOW_ROOTS', 'LEDGER_MAX_BODY_BYTES',
    'LEDGER_REQUEST_TIMEOUT', 'LEDGER_ALLOW_PRODUCTION_READONLY',
    'LEDGER_BROWSER_AUTH_ENABLED', 'LEDGER_BROWSER_CREDENTIAL_FILE',
    'LEDGER_BROWSER_SESSION_SECONDS', 'LEDGER_WRITE_TOKEN_FILE', 'LEDGER_ACTOR_HEADER',
    'LEDGER_TRUST_PROXY', 'LEDGER_ALLOWED_ORIGINS',
}


def _access_settings(values: Mapping[str, str]) -> AccessSettings:
    mode = values.get('LEDGER_AUTH_MODE', '')
    if mode not in ('', 'legacy', 'cf-access-sandbox'):
        raise ConfigError('ACCESS_CONFIG_INVALID', '未知的驗證模式', exit_code=2)
    enabled = mode == 'cf-access-sandbox'
    for key in values:
        if (key.startswith(('LEDGER_CF_', 'LEDGER_EXTERNAL_', 'LEDGER_AUTH_'))
                and key not in _REMOTE_ENV):
            raise ConfigError('ACCESS_CONFIG_INVALID', '未知的安全設定', exit_code=2)
        if enabled and key.startswith('LEDGER_') and key not in _REMOTE_ENV:
            raise ConfigError('ACCESS_CONFIG_INVALID', '未知的安全設定', exit_code=2)
    if not enabled:
        if any(values.get(key, '') for key in _ACCESS_ENV):
            raise ConfigError('ACCESS_CONFIG_INVALID', '遠端設定需明確啟用 Access 模式', exit_code=2)
        return AccessSettings()
    # No secret files are even read on a contradictory configuration.
    if (values.get('LEDGER_BROWSER_AUTH_ENABLED', '') not in ('', '0')
            or values.get('LEDGER_ALLOW_PRODUCTION_READONLY', '') not in ('', '0')
            or values.get('LEDGER_TRUST_PROXY', '') not in ('', '0')
            or any(values.get(key, '') for key in (
                'LEDGER_BROWSER_CREDENTIAL_FILE', 'LEDGER_BROWSER_SESSION_SECONDS',
                'LEDGER_WRITE_TOKEN_FILE', 'LEDGER_ACTOR_HEADER', 'LEDGER_ALLOWED_ORIGINS'))):
        raise ConfigError('ACCESS_CONFIG_INVALID', 'Access 模式不可混用本機驗證或代理信任設定', exit_code=2)
    try:
        return AccessSettings(
            enabled=True,
            team_domain=values.get('LEDGER_CF_ACCESS_TEAM_DOMAIN', ''),
            audience=values.get('LEDGER_CF_ACCESS_AUD', ''),
            emails=tuple(values.get('LEDGER_CF_ACCESS_EMAILS', '').split(',')),
            external_origin=values.get('LEDGER_EXTERNAL_ORIGIN', ''),
        )
    except (ValueError, TypeError):
        raise ConfigError('ACCESS_CONFIG_INVALID', 'Access 身分與 HTTPS 來源設定不完整或無效', exit_code=2) from None


def check_access_configuration(config: Config) -> None:
    """Recheck Python-constructed configs before any DB open, trust fetch or bind."""
    if not config.access.enabled:
        return
    if (config.browser.enabled or config.writes.has_credential
            or config.writes.actor_header is not None or config.allow_production_readonly):
        raise ConfigError('ACCESS_CONFIG_INVALID', 'Access 模式不可混用其他驗證', exit_code=2)
    target = os.path.realpath(config.db_path)
    try:
        unsafe = (not os.path.isabs(config.db_path) or '..' in config.db_path.split(os.sep)
                  or os.path.islink(config.db_path) or os.stat(config.db_path).st_nlink != 1
                  or is_production_path(config.db_path)
                  or any(_overlaps(target, blocked, descendants=True)
                         for blocked, descendants in FORBIDDEN_WRITE_ROOTS if descendants))
    except OSError:
        unsafe = True
    if unsafe:
        raise ConfigError('ACCESS_CONFIG_INVALID', 'Access 僅接受獨立沙盒資料庫', exit_code=2)


def load_config(env: Mapping[str, str] | None = None) -> Config:
    values = os.environ if env is None else env
    access = _access_settings(values)
    raw_path = values.get("LEDGER_DB_PATH", DEFAULT_DB_PATH).strip()
    if not raw_path:
        raise ConfigError(
            "CONFIG_ERROR",
            "LEDGER_DB_PATH 未設定；請指向已遷移（schema_version==2）的私有複本",
            exit_code=2,
        )
    if not os.path.isabs(raw_path):
        raise ConfigError("CONFIG_ERROR", "LEDGER_DB_PATH 必須是絕對路徑", exit_code=2)
    if ".." in raw_path.split(os.sep):
        raise ConfigError("CONFIG_ERROR", "LEDGER_DB_PATH 不可包含 ..", exit_code=2)
    if not os.path.isfile(raw_path):
        raise ConfigError("DB_NOT_FOUND", f"資料庫不存在：{raw_path}", exit_code=3)

    raw_port = values.get("LEDGER_PORT", str(DEFAULT_PORT)).strip() or str(DEFAULT_PORT)
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise ConfigError("CONFIG_ERROR", "LEDGER_PORT 必須是整數", exit_code=2) from exc
    if not 0 <= port <= 65535:
        raise ConfigError("CONFIG_ERROR", "LEDGER_PORT 必須介於 0 與 65535", exit_code=2)

    allow_production = values.get("LEDGER_ALLOW_PRODUCTION_READONLY", "") == "1"
    if is_production_path(raw_path) and not allow_production:
        raise ConfigError(
            "PRODUCTION_PATH_REFUSED",
            "LEDGER_DB_PATH 指向正式資料庫；本 API 只接受私有複本"
            "（若確實要唯讀開啟正式庫，需明確設定 LEDGER_ALLOW_PRODUCTION_READONLY=1）",
            exit_code=2,
        )

    raw_static = values.get("LEDGER_STATIC_DIR", "").strip()
    static_dir: str | None = None
    if raw_static:
        # Validated here so a broken deployment fails before the socket exists;
        # StaticRoot.open() also normalises the path (realpath) for containment.
        if not os.path.isabs(raw_static):
            raise ConfigError("CONFIG_ERROR", "LEDGER_STATIC_DIR 必須是絕對路徑", exit_code=2)
        if ".." in raw_static.split(os.sep):
            raise ConfigError("CONFIG_ERROR", "LEDGER_STATIC_DIR 不可包含 ..", exit_code=2)
        if not os.path.isdir(raw_static):
            raise ConfigError("STATIC_DIR_INVALID", f"LEDGER_STATIC_DIR 不是目錄：{raw_static}", exit_code=2)
        if not os.path.isfile(os.path.join(raw_static, "index.html")):
            raise ConfigError(
                "STATIC_DIR_INVALID", f"LEDGER_STATIC_DIR 缺少 index.html：{raw_static}", exit_code=2
            )
        static_dir = os.path.realpath(raw_static)
    writes = write_settings(values, db_path=raw_path, allow_production_readonly=allow_production)
    browser_enabled = values.get('LEDGER_BROWSER_AUTH_ENABLED', '').strip()
    if browser_enabled not in ('', '0', '1'):
        raise ConfigError('CONFIG_ERROR', 'LEDGER_BROWSER_AUTH_ENABLED 只接受 0 或 1', exit_code=2)
    browser = BrowserSettings()
    if browser_enabled == '1':
        if port != 4177 or not writes.enabled or not writes.has_credential or allow_production:
            raise ConfigError('CONFIG_ERROR', '瀏覽器登入僅限 4177 可寫本機沙盒，需獨立 bearer', exit_code=2)
        digest = _token_digest(values.get('LEDGER_BROWSER_CREDENTIAL_FILE', ''))
        if digest is None or digest == writes.token_sha256:
            raise ConfigError('CONFIG_ERROR', '瀏覽器登入需不同於 bearer 的私人憑證檔', exit_code=2)
        try:
            seconds = int(values.get('LEDGER_BROWSER_SESSION_SECONDS', '900'))
            browser = BrowserSettings(True, digest, seconds)
        except ValueError:
            raise ConfigError('CONFIG_ERROR', '瀏覽器 session 秒數必須為 5..900', exit_code=2) from None
    config = Config(
        db_path=raw_path,
        port=port,
        allow_production_readonly=allow_production,
        static_dir=static_dir,
        writes=writes,
        browser=browser,
        access=access,
        request_timeout=_request_timeout(values.get("LEDGER_REQUEST_TIMEOUT", "")),
    )
    check_access_configuration(config)
    return config


def check_schema_version(connection: sqlite3.Connection) -> int:
    try:
        row = connection.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    except sqlite3.Error as exc:
        raise ConfigError(
            "SCHEMA_VERSION_UNSUPPORTED", f"無法讀取 meta.schema_version：{exc}"
        ) from exc
    if row is None:
        raise ConfigError("SCHEMA_VERSION_UNSUPPORTED", "資料庫缺少 meta.schema_version")
    try:
        version = int(row[0])
    except (TypeError, ValueError) as exc:
        raise ConfigError("SCHEMA_VERSION_UNSUPPORTED", "meta.schema_version 不是整數") from exc
    if version != 2:
        raise ConfigError(
            "SCHEMA_VERSION_UNSUPPORTED",
            f"需要 schema_version==2，實際為 {version}；請先對複本執行遷移",
        )
    return version
