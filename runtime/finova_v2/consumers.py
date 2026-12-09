"""Local consumer transport sharing the owner Store, writer gate and core."""
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import socketserver
import sqlite3
import stat
from threading import Thread
from urllib.parse import urlencode
from uuid import uuid4

from finance_core import write as core
from finance_core.errors import WriteError
from finova_bridge.account_state import deleted_keys
from finova_v1.errors import ApiError
from finova_v1.store import TAIPEI
from ledger_api.money import exact_minor, format_minor
from .portal import report

PRODUCTION_DB = Path('/home/ubuntu/data/finance/finance.db')
SOCKET_NAME = 'ledger.sock'
DIRECTORY = '.finova-consumers'
CLI_SIGNERS = Path('/etc/finova-instance/credentials/cli-allowed-signers')
LIMIT = 16384
TRANSFERS = ('transfer', 'credit_card_payment')
LOANS = ('loan_interest_payment', 'loan_principal_repayment')
SINGLES = ('expense', 'income', 'investment_settlement', 'adjustment', *LOANS)
ORIGINS = {'cli': ('finance-add', 'finance-add'), 'mcp': ('mcp-8765', 'deployment-personal-mcp'),
           'iphone': ('n8n-iphone', 'n8n-finance-intake')}
KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9:_.-]{0,127}\Z')
TEXT_FIELDS = {'account', 'to_account', 'category', 'currency', 'currency_in', 'amount', 'amount_in',
               'type', 'idempotency_key', 'timestamp', 'merchant', 'note', 'side', 'loan_key', 'phrase'}
CATEGORY_ALIASES = {'餐飲': 'food', '吃飯': 'food', '食物': 'food', '醫藥': 'medical',
                    '還本金': 'loan_principal', '利息': 'loan_interest', '本金': 'loan_principal'}
CATEGORY_HINTS = ((r'餐|便當|飯|咖啡|飲料', 'food'), (r'捷運|公車|高鐵|計程車|停車', 'transport'),
                  (r'診所|醫院|藥|眼鏡', 'medical'), (r'訂閱|Netflix|Spotify', 'subscription'))


def validate(request):
    if not isinstance(request, dict) or set(request) - TEXT_FIELDS:
        core._invalid('request', '請核對入口欄位')
    for field, value in request.items():
        limit = 500 if field in ('note', 'phrase') else 128
        if value is not None and (not isinstance(value, str) or len(value) > limit or '\0' in value):
            core._invalid(field, '欄位須為有效文字')


def parsed(connection, request, now):
    meta = core._metadata(connection)
    key = request.get('idempotency_key') or 'entry:' + str(uuid4())
    if not KEY.fullmatch(key) or key.startswith(('web:', 'finova:', 'obligation:')):
        core._invalid('idempotency_key', '入口識別鍵格式錯誤')
    kind = request.get('type') or 'expense'
    if kind not in (*SINGLES, *TRANSFERS):
        core._invalid('type', '不支援的記帳類型')
    previous = core._existing_rows(connection, (key, key+'#out'))
    old = previous.get(key) or previous.get(key+'#out')
    if old and bool(old['transfer_group_id']) != (kind in TRANSFERS):
        raise core._conflict(key)
    timestamp = request.get('timestamp')
    if not timestamp and old:
        timestamp = core._semantic_timestamp(old['timestamp'])
    if not timestamp:
        timestamp = now.isoformat(timespec='seconds')
    try:
        dt = datetime.fromisoformat(timestamp)
        timestamp = dt.replace(tzinfo=TAIPEI).isoformat() if dt.tzinfo is None else dt.isoformat()
    except ValueError:
        core._invalid('timestamp', '請輸入 ISO 日期時間')
    stamp = core._occurred_at({'occurred_at': timestamp})
    phrase = (request.get('phrase') or '').strip()
    amount, account = request.get('amount'), request.get('account')
    if amount is None and phrase:
        match = re.search(r'(?:NT\$|NTD|TWD|\$)\s*([0-9]+(?:\.[0-9]+)?)', phrase, re.I) or re.search(r'([0-9]+(?:\.[0-9]+)?)', phrase)
        if not match:
            core._invalid('amount', '找不到金額')
        amount = match[1]
        phrase = phrase[:match.start()] + ' ' + phrase[match.end():]
    if not account and phrase:
        aliases = sorted({label for a in meta.accounts.values() if a.is_active
                          for label in (a.key, a.name, *a.aliases) if label}, key=lambda label: (-len(label), label))
        label = next((label for label in aliases if label in phrase), None)
        if label:
            account = label
            phrase = phrase.replace(label, '', 1)
    if not account and request.get('phrase'):
        account = 'Wallet_TWD'
    account = core._resolve_account(meta, account, 'account', allow_inactive=bool(old))
    hidden = deleted_keys(connection)
    if account.key in hidden and not old:
        core._invalid('account', '帳戶已移至最近整理')
    currency = core._currency(meta, request.get('currency') or account.currency, account)
    value, minor = core._parse_amount(amount, 'amount', meta.exponent(currency))
    memo = request.get('note') or None
    if kind in TRANSFERS:
        target = core._resolve_account(meta, request.get('to_account'), 'to_account', allow_inactive=bool(old))
        if target.key in hidden and not old:
            core._invalid('to_account', '帳戶已移至最近整理')
        if target.key == account.key:
            core._invalid('to_account', '轉入與轉出帳戶必須不同', 'TRANSFER_SAME_ACCOUNT')
        if (target.group == 'credit_card') != (kind == 'credit_card_payment'):
            core._invalid('to_account', '請選擇適用的信用卡或轉帳類型')
        code_in = core._currency(meta, request.get('currency_in') or target.currency, target)
        received = request.get('amount_in')
        if not received and currency != code_in:
            core._invalid('amount_in', '跨幣別轉帳須填入實際轉入金額')
        in_value, _ = core._parse_amount(received or amount, 'amount_in', meta.exponent(code_in))
        payload = {'idempotency_key': key, 'type': kind, 'occurred_at': stamp,
                   'from_account_key': account.key, 'to_account_key': target.key,
                   'currency_out': currency, 'currency_in': code_in,
                   'amount_out': str(value), 'amount_in': str(in_value), 'note': memo}
        preview = {'transaction_type': kind, 'account_key': account.key, 'account_label': account.name,
                   'amount': str(value), 'signed_amount': str(-value), 'currency': currency, 'timestamp': stamp,
                   'to_account': target.key, 'currency_in': code_in, 'amount_in': str(in_value),
                   'note': memo, 'idempotency_key': key}
        return meta, payload, preview, None

    merchant = request.get('merchant') or ' '.join(phrase.strip(' ：:，,').split()) or None
    category = request.get('category')
    if not category:
        category = {'income': 'income', 'investment_settlement': 'investment',
                    'loan_interest_payment': 'loan_interest', 'loan_principal_repayment': 'loan_principal'}.get(kind)
    if not category:
        category = next((label for pattern, label in CATEGORY_HINTS if re.search(pattern, merchant or '', re.I)), 'other')
    category = CATEGORY_ALIASES.get(category, category)
    category = core._resolve_category(connection, meta, category, kind='income' if kind=='income' else 'expense')
    if category.is_hidden and not old:
        core._invalid('category', '分類已隱藏')
    side = request.get('side')
    if kind == 'investment_settlement' and side not in ('buy','sell'):
        core._invalid('side', '交割須指定 buy 或 sell')
    loan = request.get('loan_key')
    if loan is not None and kind not in LOANS:
        core._invalid('loan_key', '只有貸款支出可連結貸款')
    if loan is not None and not old:
        validate_loan(connection, loan, currency, minor if kind==LOANS[1] else 0, meta)
    sign = 1 if kind == 'income' or side == 'sell' and kind == 'investment_settlement' else -1
    row = core._Row(key, stamp, kind, account.key, value, minor, value*sign, minor*sign, currency,
                    category_key=category.key, merchant=merchant, note=memo)
    payload = {'idempotency_key': key, 'type': kind, 'occurred_at': stamp, 'account_key': account.key,
               'currency': currency, 'amount': str(value), 'category_key': category.key, 'merchant': merchant, 'note': memo}
    preview = {**row.record(), 'account_label': account.name, 'category_label': category.name}
    return meta, payload, preview, row


def validate_loan(connection, key, currency, reduction, meta):
    loan = connection.execute('SELECT currency,principal_current FROM loans WHERE loan_key=? AND status=?',
                              (key, 'active')).fetchone()
    precision = meta.exponent(currency)
    balance = exact_minor(None, loan[1], precision) if loan and loan[0] == currency else None
    if balance is None or balance < reduction:
        core._invalid('loan_key', '貸款狀態、幣別或剩餘本金須核對')
    return Decimal(format_minor(balance - reduction, precision))


def add_special(connection, meta, row, origin, loan, *, now, check):
    stamp = core._stamp_now(now)
    org = core._origin({'origin': origin})
    # Caller owns this lock so prior-row and loan checks are atomic with the new row.
    prior = core._existing_rows(connection, (row.idempotency_key,)).get(row.idempotency_key)
    if prior:
        prior_loan = connection.execute('SELECT loan_key FROM loan_payments WHERE transaction_id=?', (prior['id'],)).fetchone()
        if core._row_semantics(connection, meta, prior) != row.semantics() or (prior_loan[0] if prior_loan else None) != loan:
            raise core._conflict(row.idempotency_key)
        return core.CreateResult(core.STATUS_DUPLICATE, (prior['id'],), core._version_of(prior))
    remaining = None
    if loan:
        remaining = validate_loan(connection, loan, row.currency,
                                 row.amount_minor if row.transaction_type == LOANS[1] else 0, meta)
    core._refuse_if_unsupported(connection, meta, request_id=org.request_id)
    raw_id = core._insert_raw_event(connection, key=row.idempotency_key, source=org.source, stamp=stamp,
                                    payload={'operation': 'create_transaction', 'request_id': org.request_id,
                                             'actor': org.actor, 'request': row.record(), 'loan_key': loan})
    tx_id = core._insert_row(connection, row, source=org.source, client=org.client, raw_event_id=raw_id, stamp=stamp)
    core._insert_history(connection, tx_id, action=core.ACTION_CREATE, actor=org.actor, request_id=org.request_id,
                         before=None, after=row.record(), changed=None, stamp=stamp)
    if remaining is not None:
        connection.execute('UPDATE loans SET principal_current=?,updated_at=? WHERE loan_key=?',
                           (core._real(remaining), stamp, loan))
        amount = core._real(row.amount)
        interest = row.transaction_type == LOANS[0]
        connection.execute('''INSERT INTO loan_payments(loan_key, transaction_id, payment_date, payment_account_key,
                              total_payment, interest_component, principal_component, principal_remaining_after,
                              note, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                           (loan, tx_id, row.date, row.account_key, amount, amount if interest else 0,
                            0 if interest else amount, core._real(remaining), row.note, stamp, stamp))
    core._refuse_if_unsupported(connection, meta, request_id=org.request_id)
    check()
    return core.CreateResult(core.STATUS_CREATED, (tx_id,), 1, raw_id)


def guard(connection, row, payload):
    key = payload['idempotency_key']
    account_fields = ('account_key',) if row else ('from_account_key', 'to_account_key')
    active_keys = {payload[field] for field in account_fields}
    prior = core._existing_rows(connection, (key, key+'#out', key+'#in'))
    if bool(key in prior and not row or row and any(k != key for k in prior)):
        raise core._conflict(key)
    if not prior and active_keys & deleted_keys(connection):
        core._invalid('account', '帳戶已移至最近整理')
    if not prior and connection.execute('SELECT 1 FROM raw_events WHERE idempotency_key=?', (key,)).fetchone():
        raise core._conflict(key)


def transact(store, gate, envelope):
    request = envelope.get('data')
    validate(request)
    source, client = ORIGINS[envelope['channel']]
    now = datetime.now(TAIPEI)
    if envelope['action'] == 'preview':
        with store.reading() as connection:
            _, _, preview, _ = parsed(connection, request, now)
        return {'status': 'dry_run', 'preview': {**preview, 'source': source}}
    origin = {'source': source, 'client': client, 'actor': source + ':owner', 'request_id': str(uuid4())}
    with gate.admit() as check, closing(store._open(write=True)) as connection:
        store._verify_schema(connection)
        meta, payload, preview, row = parsed(connection, request, now)
        def validate_locked(db):
            guard(db, row, payload)
        if row is None:
            result = core.create_transfer(connection, {**payload, 'origin': origin}, now=now,
                                          locked_guard=validate_locked, before_commit=check, allow_inactive_replay=True)
        elif row.transaction_type in core.CREATE_TYPES:
            result = core.create_transaction(connection, {**payload, 'origin': origin}, now=now,
                                             replay_guard=validate_locked, before_commit=check)
        else:
            core._begin(connection)
            try:
                meta, payload, preview, row = parsed(connection, request, now)
                validate_locked(connection)
                result = add_special(connection, meta, row, origin, request.get('loan_key'), now=now, check=check)
                check()
                connection.commit()
            except BaseException:
                core._rollback(connection)
                raise
    with store.reading() as connection:
        ids = tuple(r[0] for r in connection.execute(
            'SELECT id FROM transactions WHERE idempotency_key IN (?,?,?) ORDER BY id',
            (payload['idempotency_key'], payload['idempotency_key']+'#out', payload['idempotency_key']+'#in')))
        if ids != result.ids:
            raise ApiError('WRITE_SERVICE_UNAVAILABLE', '請用原識別鍵重試')
    return {'status': result.status, 'transaction_id': result.ids[0], 'ids': list(result.ids),
            'idempotency_key': payload['idempotency_key'], 'raw_event_id': result.raw_event_id,
            'transaction': {**preview, 'source': source}}


def notify(store, gate, data):
    from finova_bridge.notification_drafts import add
    with gate.admit() as check, closing(store._open(write=True)) as connection:
        store._verify_schema(connection)
        return add(connection, data, now=datetime.now(TAIPEI), check_enabled=check)


def dispatch(store, gate, request):
    if not isinstance(request, dict) or set(request) != {'channel', 'action', 'data'}:
        raise ApiError('VALIDATION_ERROR', '入口請求格式錯誤')
    channel, action, data = request['channel'], request['action'], request['data']
    if not isinstance(channel, str) or channel not in ORIGINS:
        raise ApiError('FORBIDDEN', '入口來源未開放')
    if action in ('preview', 'record'):
        return transact(store, gate, request)
    if action == 'notification' and channel == 'iphone':
        return notify(store, gate, data)
    if action == 'report' and channel != 'iphone' and isinstance(data, dict) and set(data) == {'from', 'to', 'currency'}:
        with store.reading() as connection:
            return report(connection, urlencode(data))
    raise ApiError('VALIDATION_ERROR', '入口操作未開放')


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(8)
        try:
            raw = self.rfile.readline(LIMIT + 1)
            if len(raw) > LIMIT or not raw.endswith(b'\n'):
                raise ValueError()
            data = json.loads(raw)
            result = {'ok': True, **dispatch(self.server.store, self.server.gate, data)}
        except (ApiError, WriteError) as error:
            result = {'ok': False, 'status': 'error', 'code': error.code, 'error': error.message}
        except (ValueError, UnicodeError, TypeError, TimeoutError):
            result = {'ok': False, 'status': 'error', 'code': 'VALIDATION_ERROR', 'error': '入口請求格式錯誤'}
        except (OSError, sqlite3.Error):
            result = {'ok': False, 'status': 'error', 'code': 'WRITE_SERVICE_UNAVAILABLE', 'error': '請用原識別鍵重試'}
        try:
            self.wfile.write(json.dumps(result, ensure_ascii=False).encode() + b'\n')
        except OSError:
            pass


class Broker(socketserver.UnixStreamServer):
    def __init__(self, path, store, gate):
        self.store, self.gate = store, gate
        # One peer at a time. The schema-checked Web and local consumers share the
        # same SQLite lock and in-process writer gate.
        super().__init__(str(path), Handler)


@contextmanager
def listen(path, store, gate):
    directory = path.parent.lstat()
    if path.parent.resolve(strict=True) != path.parent or not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or directory.st_mode & 0o077:
        raise ValueError('consumer socket directory must be private')
    try:
        st = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
            raise ValueError('consumer socket path occupied')
        path.unlink()
    with Broker(path, store, gate) as server:
        path.chmod(0o600)
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': .1})
        worker.start()
        try:
            yield
        finally:
            server.shutdown()
            worker.join()
            path.unlink()


@contextmanager
def production_listener(store, gate):
    directory = PRODUCTION_DB.parent / DIRECTORY
    if store.path != PRODUCTION_DB or not directory.exists():
        yield
        return
    with ExitStack() as stack:
        stack.enter_context(listen(directory / SOCKET_NAME, store, gate))
        # The new socket is opt-in and shares this process's Store and gate.
        try:
            signers = CLI_SIGNERS.lstat()
        except FileNotFoundError:
            pass
        else:
            if (CLI_SIGNERS.resolve(strict=True) != CLI_SIGNERS or not stat.S_ISREG(signers.st_mode)
                    or signers.st_uid != 0 or signers.st_mode & 0o022):
                raise ValueError('CLI owner signers must be managed by the operator')
            from .cli_server import listen_cli
            stack.enter_context(listen_cli(directory / 'cli.sock', store, gate, CLI_SIGNERS))
        yield
