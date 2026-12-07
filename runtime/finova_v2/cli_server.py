"""Versioned local CLI socket and owner-signed approval tickets."""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from secrets import token_urlsafe
from tempfile import NamedTemporaryFile
from threading import Thread
from time import monotonic
import json
import os
import re
import socketserver
import sqlite3
import stat
import subprocess

from finance_core.errors import WriteError
from finova_v1.errors import ApiError
from finova_v1.store import strict_json

from . import cli


MAX_REQUEST = 100 * 1024
MAX_RESPONSE = 64 * 1024 * 1024
APPROVAL_SECONDS = 10 * 60
MAX_TICKETS = 32


@dataclass
class Ticket:
    command: str
    body: dict
    preview: dict
    expires: float
    result: dict | None = None


def verify_signature(allowed_signers, ticket, signature):
    if (type(signature) is not str or not signature.isascii() or len(signature) > 8192
            or not signature.startswith('-----BEGIN SSH SIGNATURE-----\n')):
        return False
    with NamedTemporaryFile(prefix='finova-approval-') as file:
        file.write(signature.encode('ascii'))
        file.flush()
        result = subprocess.run(
            ['/usr/bin/ssh-keygen', '-Y', 'verify', '-f', str(allowed_signers),
             '-I', 'finova-owner', '-n', 'finova-cli-v1', '-s', file.name],
            input=ticket.encode('ascii'), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=5, check=False,
        )
    return result.returncode == 0


class CommandSession:
    def __init__(self, store, gate, allowed_signers):
        self.store, self.gate, self.allowed_signers = store, gate, allowed_signers
        # The Unix server processes one request at a time. Approval state is
        # scoped to this listener and is discarded on restart.
        self.tickets: dict[str, Ticket] = {}

    def expire_tickets(self):
        now = monotonic()
        self.tickets = {key: value for key, value in self.tickets.items() if value.expires > now}

    def prepare(self, command, data):
        if len(self.tickets) >= MAX_TICKETS:
            raise ApiError('APPROVAL_QUEUE_FULL', '待審核操作已滿，請稍後重試')
        command, body, preview = cli.prepare_approval(self.store, command, data)
        if body is None:
            return {'status': 'blocked', 'preview': preview}
        ticket = token_urlsafe(32)
        self.tickets[ticket] = Ticket(command, body, preview, monotonic() + APPROVAL_SECONDS)
        return {'status': 'awaiting_owner', 'ticket': ticket, 'expires_in': APPROVAL_SECONDS,
                'command': command, 'preview': preview, 'idempotency_key': body['idempotency_key']}

    def approval(self, command, data):
        fields = {'ticket', 'signature'} if command == 'apply-approval' else {'ticket'}
        key = data.get('ticket')
        if (set(data) != fields or type(key) is not str
                or not re.fullmatch(r'[A-Za-z0-9_-]{43}', key)):
            raise cli.bad_input('請提供有效的審核識別碼')
        ticket = self.tickets.get(key)
        if ticket is None:
            raise ApiError('APPROVAL_EXPIRED', '審核已逾期或測試服務已重啟，請重新預覽')
        if command == 'approval-review':
            return {'command': ticket.command, 'data': ticket.body, 'preview': ticket.preview,
                    'status': 'applied' if ticket.result is not None else 'awaiting_owner'}
        if not verify_signature(self.allowed_signers, key, data['signature']):
            raise ApiError('FORBIDDEN', '需使用帳本擁有人核准金鑰')
        if ticket.result is None:
            ticket.result = cli.apply(self.store, self.gate, ticket.command, ticket.body, approved=True)
        return ticket.result

    def dispatch(self, request):
        if (type(request) is not dict or set(request) != {'version', 'command', 'data', 'apply'}
                or type(request['version']) is not int or request['version'] != 1
                or type(request['command']) is not str or type(request['data']) is not dict
                or type(request['apply']) is not bool):
            raise cli.bad_input()
        command, data, write = request['command'], request['data'], request['apply']
        self.expire_tickets()
        if command == 'commands':
            if data or write:
                raise cli.bad_input()
            return cli.commands()
        if command in ('approval-review', 'apply-approval'):
            if write != (command == 'apply-approval'):
                raise cli.bad_input()
            return self.approval(command, data)
        if command in cli.WRITES or command == 'tx-create':
            if not write:
                raise ApiError('APPLY_REQUIRED', '送出寫入須明確指定 --apply')
            return cli.apply(self.store, self.gate, command, data)
        if write:
            raise cli.bad_input('此命令不接受 --apply')
        if command in cli.APPROVALS:
            return self.prepare(command, data)
        if command in cli.PREVIEWS:
            return cli.preview(self.store, command, data)
        if command in cli.READS or command in cli.DETAIL_READS:
            return cli.read(self.store, command, data)
        raise ApiError('NOT_FOUND', '未知的 CLI 命令，請使用 commands 查詢')


def failure(code, message, **extra):
    return {'version': 1, 'ok': False, 'error': {'code': code, 'message': message, **extra}}


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(8)
        try:
            raw = self.rfile.readline(MAX_REQUEST + 1)
            if len(raw) > MAX_REQUEST or not raw.endswith(b'\n'):
                raise cli.bad_input('請求逾時或超過大小限制')
            try:
                request = strict_json(raw)
            except (ValueError, RecursionError):
                raise cli.bad_input('JSON 格式錯誤') from None
            response = {'version': 1, 'ok': True, 'data': self.server.session.dispatch(request)}
            payload = json.dumps(response, ensure_ascii=False, allow_nan=False).encode()
            if len(payload) >= MAX_RESPONSE:
                response = failure('OUTPUT_TOO_LARGE', '請縮短日期或增加篩選條件')
        except ApiError as error:
            response = {'version': 1, 'ok': False, 'error': error.body()['error']}
        except WriteError as error:
            extra = {k: getattr(error, k) for k in ('details', 'current') if getattr(error, k, None) is not None}
            response = failure(error.code, error.message, **extra)
        except (sqlite3.Error, OSError, ValueError, subprocess.SubprocessError):
            response = failure('SERVICE_UNAVAILABLE', '結果未確認。請重新查詢；有識別鍵的操作請保留原識別鍵')
        except (TypeError, KeyError, OverflowError, RecursionError):
            response = failure('VALIDATION_ERROR', 'CLI 欄位格式錯誤')
        else:
            if response['ok']:
                try:
                    self.wfile.write(payload + b'\n')
                except OSError:
                    pass
                return
        try:
            self.wfile.write(json.dumps(response, ensure_ascii=False).encode() + b'\n')
        except OSError:
            pass


@contextmanager
def listen_cli(path: Path, store, gate, allowed_signers: Path):
    """Listen on an explicit, private local socket. Never replace another listener."""
    directory = path.parent.lstat()
    if (path.parent.resolve(strict=True) != path.parent or not stat.S_ISDIR(directory.st_mode)
            or directory.st_uid != os.getuid() or directory.st_mode & 0o077):
        raise ValueError('CLI socket directory must be private')
    if not allowed_signers.is_file():
        raise ValueError('CLI owner public key is required')
    with socketserver.UnixStreamServer(str(path), Handler) as server:
        path.chmod(0o600)
        server.session = CommandSession(store, gate, allowed_signers)
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': .1})
        worker.start()
        try:
            yield
        finally:
            server.shutdown()
            worker.join()
            path.unlink()
