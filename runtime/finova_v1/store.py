"""Finance v1 only: one SQLite writer transaction for validation, audit and expense.

The pinned finance_add.py resolves aliases and owns BEGIN/COMMIT itself. This
implements its exact ordinary-expense row/audit contract instead, so eligibility
and idempotency are atomic with both inserts. Never invokes or modifies the CLI.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import stat
import unicodedata

from .errors import ApiError, router_not_found
from .pins import SCHEMA_SHA256

TAIPEI = timezone(timedelta(hours=8))  # same as the pinned v1 CLI
SOURCE = 'finova-pwa'
EVENT = 'finance_transaction'
WEB_PREFIX = 'finova:web:'
KEY = re.compile(r'web:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', re.ASCII)
AMOUNT = re.compile(r'(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,2})?', re.ASCII)
FIELD = re.compile(r'[A-Za-z0-9_.:-]{1,80}', re.ASCII)
ISO = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])', re.ASCII)
BASE = {'idempotency_key', 'type', 'currency', 'amount', 'account_key', 'category_key', 'occurred_at'}
OPTIONAL = {'merchant', 'note', 'project_id', 'tag_ids'}
CATEGORIES = {'food': 'food', 'transport': 'bus', 'shopping': 'bag', 'medical': 'med',
              'school': 'book', 'subscription': 'repeat', 'entertainment': 'play', 'other': 'dots'}
RECENT_LIMIT = 25
SAFE_ID_MAX = 9_007_199_254_740_991


def invalid(message='只接受一般新臺幣現金支出'):
    return ApiError('VALIDATION_ERROR', message)


def conflict():
    return ApiError('IDEMPOTENCY_CONFLICT', '原識別鍵已存在，但交易或稽核資料不符；請勿另建同一筆')


def unavailable():
    return ApiError('WRITE_SERVICE_UNAVAILABLE', '無法確認入帳，請保留原紀錄並用同一識別鍵重試')


def _pairs(items):
    out = {}
    for k, v in items:
        if k in out:
            raise ValueError('duplicate JSON member')
        out[k] = v
    return out


def _constant(_):
    raise ValueError('non-JSON value')


def strict_json(data):
    if isinstance(data, bytes):
        data = data.decode('utf-8', 'strict')
    return json.loads(data, object_pairs_hook=_pairs, parse_constant=_constant, parse_float=Decimal)


def iso_datetime(value):
    if not isinstance(value, str) or not ISO.fullmatch(value) or value.endswith('-00:00'):
        raise ValueError('explicit ISO offset required')
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def visible_text(value, max_chars):
    return type(value) is str and len(value) <= max_chars and not any(
        unicodedata.category(c) in {'Cc', 'Cs'} for c in value)


def label(value):
    return visible_text(value, 160) and bool(value.strip())


@dataclass(frozen=True)
class Expense:
    key: str
    minor: int
    account: str
    category: str
    timestamp: str
    merchant: str
    note: str

    @property
    def amount(self):
        return f'{self.minor // 100}.{self.minor % 100:02d}'

    def payload(self, category_name):
        # Legacy CLI's exact amount spelling: '73', '73.2', '73.21'.
        amount = self.amount.rstrip('0').rstrip('.')
        return {'account': self.account, 'amount': amount, 'category': category_name,
                'client': SOURCE, 'currency': 'TWD', 'event_type': EVENT, 'idempotency_key': self.key,
                'merchant': self.merchant, 'note': self.note, 'timestamp': self.timestamp,
                'transaction_type': 'expense'}


def expense_from(payload):
    if type(payload) is not dict or not BASE <= payload.keys() <= BASE | OPTIONAL:
        raise invalid('請求欄位錯誤')
    if (payload['type'] != 'expense' or payload['currency'] != 'TWD' or payload.get('project_id') is not None
            or payload.get('tag_ids') not in (None, [])):
        raise invalid()

    def match(field, pattern):
        v = payload[field]
        if type(v) is not str or not pattern.fullmatch(v):
            raise invalid('支出格式不符')
        return v

    def text(field, size):
        value = payload.get(field)
        if value is None:
            return ''
        if not visible_text(value, size):
            raise invalid('支出文字格式不符')
        return value.strip()

    money = match('amount', AMOUNT)
    minor = int(Decimal(money) * 100)  # regex already proved <= 2 decimal places; no binary float
    if minor <= 0:
        raise ApiError('AMOUNT_NOT_POSITIVE', '金額必須大於零')
    try:
        parsed = iso_datetime(payload['occurred_at']).astimezone(TAIPEI)
        if parsed > datetime.now(TAIPEI) + timedelta(minutes=5):
            raise ValueError('time in future')
        ts = parsed.replace(microsecond=0).isoformat()
    except (ValueError, OverflowError):
        raise invalid('請輸入有效的 ISO 日期時間及時區') from None
    return Expense('finova:' + match('idempotency_key', KEY), minor,
                   match('account_key', FIELD), match('category_key', FIELD), ts,
                   text('merchant', 120) or '未命名支出', text('note', 500))


def schema_signature(connection):
    rows = [tuple(r) for r in connection.execute(
        'SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY type,name')]
    return hashlib.sha256(json.dumps(rows, separators=(',', ':'), ensure_ascii=True).encode()).hexdigest()


def money_minor(value):
    """Only for *stored* v1 REAL-affinity numbers; never for HTTP values."""
    if type(value) not in (int, float):
        raise ValueError('unexpected stored money type')
    try:
        n = Decimal(str(value)) * 100
        if not n.is_finite() or abs(n) > 99_999_999_999_999 or n != n.to_integral_value():
            raise ValueError('invalid stored money')
        return int(n)
    except InvalidOperation:
        raise ValueError('invalid stored money') from None


def format_minor(amount):
    return ('-' if amount < 0 else '') + f'{abs(amount) // 100}.{abs(amount) % 100:02d}'


def catalog_choices(c):
    """One policy for the catalog, recent and new writes (including under lock).

    Use canonical keys, not aliases. Hide keys/labels colliding with another
    active account's identity or another account's alias to avoid ambiguous
    selection and legacy sort/order-dependent explicit-account resolution.
    """
    accounts = {}
    for a in c.execute('''SELECT a.account_key,a.display_name FROM accounts a
        WHERE a.is_active=1 AND a.account_type='cash' AND a.bucket='living'
          AND a.currency='TWD' AND a.is_debt=0
          AND NOT EXISTS (SELECT 1 FROM accounts b
            WHERE b.is_active=1 AND b.account_key<>a.account_key
            AND (b.display_name IN (a.account_key,a.display_name) OR b.account_key=a.display_name))
          AND NOT EXISTS (SELECT 1 FROM account_aliases x
            WHERE x.alias IN (a.account_key,a.display_name) AND x.account_key<>a.account_key)
        ORDER BY a.display_name,a.account_key'''):
        key, name = a
        if isinstance(key, str) and FIELD.fullmatch(key) and label(name):
            accounts[key] = name
    cats = {r[0]: r[1] for r in c.execute(
        'SELECT category_key,display_name FROM categories WHERE is_active=1')
        if r[0] in CATEGORIES and label(r[1])}
    return accounts, cats


def catalog(c):
    accounts, cats = catalog_choices(c)
    return {'currencies': [{'code':'TWD','name':'新臺幣','symbol':'NT$','decimals':2}],
            'accounts': [{'account_key':k,'name':n,'group':'cash','currency':'TWD','icon':'wallet',
                          'aliases':[],'is_archived':False,'can_record':True} for k, n in accounts.items()],
            'categories': [{'category_key':k,'name':cats[k],'kind':'expense','icon':icon,'is_hidden':False,
                            'sort_order':i,'children':[]} for i, (k, icon) in enumerate(CATEGORIES.items()) if k in cats],
            'tags': [], 'projects_active': [],
            'frequent': {'expense_categories':[],'income_categories':[],'accounts':[]}}


def transaction_view(row, name, category_name):
    occurred = iso_datetime(row['timestamp'])
    if row['date'] != occurred.date().isoformat() or row['time'] != occurred.strftime('%H:%M:%S'):
        raise ValueError('inconsistent v1 date or time')
    if not 1 <= row['id'] <= SAFE_ID_MAX or not label(name) or not label(category_name):
        raise ValueError('cannot safely project row')
    amount = money_minor(row['amount'])
    if amount <= 0 or money_minor(row['signed_amount']) != -amount:
        raise ValueError('unexpected stored direction')
    for k in ('merchant', 'note'):
        if row[k] is not None and not visible_text(row[k], 2000):
            raise ValueError('cannot safely project text')
    at = occurred.astimezone(TAIPEI).isoformat()
    source = row['source']
    return {'id':row['id'],'version':1,'type':'expense','direction':'out',
            'amount':{'amount':format_minor(amount),'currency':'TWD'},'occurred_at':at,'date':at[:10],
            'account':{'account_key':row['account_key'],'name':name,'group':'cash'},
            'category':{'main':{'category_key':row['category_key'],'name':category_name,
                                'icon':CATEGORIES[row['category_key']]},'sub':None},
            'merchant':row['merchant'],'note':row['note'],'tags':[],'project':None,
            'source':('web' if source == SOURCE else 'chat_bot' if source in ('telegram','telegram-hermes','chat','chat_bot') else 'other'),
            'transfer':None,'recurring_rule_id':None,'balance_after':None,
            'created_at':iso_datetime(row['created_at']).astimezone(TAIPEI).isoformat(),
            'updated_at':iso_datetime(row['updated_at']).astimezone(TAIPEI).isoformat()}


def recent(c):
    accounts, cats = catalog_choices(c)
    rows, total = [], 0
    if accounts and cats:
        # Constant SQL and parameterized keys. SQLite orders by actual instant,
        # not lexicographic timezone offsets. Bound corrupt-row scan for UI.
        marks = lambda x: ','.join('?' for _ in x)
        query = f'''SELECT * FROM transactions WHERE transaction_type='expense' AND status='confirmed'
            AND currency='TWD' AND account_key IN ({marks(accounts)}) AND category_key IN ({marks(cats)})
            AND julianday(timestamp) IS NOT NULL
            ORDER BY julianday(timestamp) DESC,id DESC LIMIT 250'''
        for row in c.execute(query, (*accounts, *cats)):
            try:
                item = transaction_view(row, accounts[row['account_key']], cats[row['category_key']])
            except (ValueError, OverflowError, TypeError):
                continue  # malformed and unsupported legacy records are never widened into scope
            total += money_minor(row['amount'])
            rows.append(item)
            if len(rows) == RECENT_LIMIT:
                break
    return {'rows':rows,'next_cursor':None, 'summary':{'count':len(rows),'income':{},
            'expense':{'TWD':format_minor(total)} if rows else {}, 'net':{'TWD':format_minor(-total)} if rows else {}}}


def detail(c, row_id):
    accounts, cats = catalog_choices(c)
    row = c.execute("SELECT * FROM transactions WHERE id=? AND transaction_type='expense' AND status='confirmed' AND currency='TWD'",
                    (row_id,)).fetchone()
    if row is not None and row['account_key'] in accounts and row['category_key'] in cats:
        try:
            return transaction_view(row, accounts[row['account_key']], cats[row['category_key']])
        except (ValueError, TypeError, OverflowError):
            pass
    raise router_not_found()


def verify_existing(c, e):
    row = c.execute('SELECT * FROM transactions WHERE idempotency_key=?', (e.key,)).fetchone()
    audit = c.execute('SELECT * FROM raw_events WHERE idempotency_key=? ORDER BY id LIMIT 2', (e.key,)).fetchall()
    if row is None and not audit:
        return None
    if row is None or len(audit) != 1 or audit[0]['id'] != row['raw_event_id']:
        raise conflict()
    raw = audit[0]
    tx_fields = {'transaction_type':'expense','account_key':e.account,'category_key':e.category,
                 'currency':'TWD','merchant':e.merchant,'note':e.note or None,'timestamp':e.timestamp,
                 'date':e.timestamp[:10],'time':e.timestamp[11:19],'source':SOURCE,'client':SOURCE,
                 'status':'confirmed','data_quality':'user_entered','legacy_md_path':None,
                 'created_at':e.timestamp,'updated_at':e.timestamp}
    raw_fields = {'idempotency_key':e.key,'source':SOURCE,'event_type':EVENT,'status':'created',
                  'error':None,'received_at':e.timestamp,'created_at':e.timestamp}
    if any(row[k] != v for k,v in tx_fields.items()) or any(raw[k] != v for k,v in raw_fields.items()):
        raise conflict()
    account = c.execute('SELECT display_name FROM accounts WHERE account_key=?', (e.account,)).fetchone()
    category = c.execute('SELECT display_name FROM categories WHERE category_key=?', (e.category,)).fetchone()
    if (account is None or category is None or e.category not in CATEGORIES or not label(category[0])
            or c.execute('SELECT 1 FROM transactions WHERE raw_event_id=? AND id<>? LIMIT 1',
                         (raw['id'], row['id'])).fetchone()):
        raise conflict()
    try:
        if (money_minor(row['amount']) != e.minor or money_minor(row['signed_amount']) != -e.minor
                or strict_json(raw['payload_json']) != e.payload(category[0])):
            raise ValueError('audit mismatch')
        return transaction_view(row, account[0], category[0])
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise conflict() from None


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.identity = self._identity()

    def _identity(self):
        st = self.path.lstat()
        if self.path.resolve(strict=True) != self.path or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ValueError('database must be a single-link file on the fixed path')
        return st.st_dev, st.st_ino

    def _open(self, *, write=False):
        if self._identity() != self.identity:
            raise ValueError('database inode changed; operator must revalidate before restart')
        c = sqlite3.connect(self.path.as_uri() + ('?mode=rw' if write else '?mode=ro'),
                            uri=True, isolation_level=None, timeout=2.5)
        try:
            c.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
            c.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
            c.execute('PRAGMA trusted_schema=OFF')
            c.execute('PRAGMA foreign_keys=ON')
            if write:
                c.execute('PRAGMA synchronous=FULL')  # connection-local; never change journal mode
            else:
                c.execute('PRAGMA query_only=ON')
            if c.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
                raise ValueError('existing WAL mode required')
            c.row_factory = sqlite3.Row
            return c
        except BaseException:
            c.close()
            raise

    @staticmethod
    def _verify_schema(c):
        if (schema_signature(c) != SCHEMA_SHA256 or
                [tuple(r) for r in c.execute("SELECT value FROM meta WHERE key='schema_version'")] != [('1',)]):
            raise ValueError('unexpected v1 schema')

    @contextmanager
    def reading(self):
        with closing(self._open()) as c:
            c.execute('BEGIN')
            self._verify_schema(c)
            yield c

    def validate(self):
        with self.reading():
            pass

    def create(self, expense, check_enabled, authorized):
        check_enabled()
        status = 'duplicate'
        with closing(self._open(write=True)) as c:
            # One write lock serializes us with every other SQLite writer,
            # including the unchanged CLI; no check/write gap for eligibility.
            c.execute('BEGIN IMMEDIATE')
            try:
                with authorized():
                    check_enabled()
                    self._verify_schema(c)
                    prior = verify_existing(c, expense)
                    if prior is None:
                        accounts, cats = catalog_choices(c)
                        if expense.account not in accounts:
                            raise ApiError('UNKNOWN_ACCOUNT', '帳戶不屬於目前可記帳的現金帳戶')
                        if expense.category not in cats:
                            raise ApiError('UNKNOWN_CATEGORY', '分類不屬於目前可記帳的一般支出分類')
                        st = expense.timestamp
                        audit_id = c.execute('''INSERT INTO raw_events(received_at,source,event_type,
                            idempotency_key,payload_json,status,error,created_at) VALUES(?,?,?,?,?,?,?,?)''',
                            (st, SOURCE, EVENT, expense.key,
                             json.dumps(expense.payload(cats[expense.category]), ensure_ascii=False, sort_keys=True),
                             'created', None, st)).lastrowid
                        row_id = c.execute('''INSERT INTO transactions(idempotency_key,timestamp,date,time,transaction_type,
                            account_key,amount,signed_amount,currency,category_key,merchant,note,client,source,status,
                            data_quality,raw_event_id,legacy_md_path,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                            (expense.key, st, st[:10], st[11:19], 'expense', expense.account,
                             expense.amount, '-' + expense.amount, 'TWD', expense.category, expense.merchant,
                             expense.note or None, SOURCE, SOURCE, 'confirmed', 'user_entered', audit_id, None, st, st)).lastrowid
                        if verify_existing(c, expense)['id'] != row_id:
                            raise unavailable()
                        check_enabled()
                        c.commit()
                        status = 'created'
                    else:
                        row_id = prior['id']
                        c.rollback()  # no writes for a retry
            except BaseException:
                if c.in_transaction:
                    c.rollback()
                raise
        # Re-open read-only for exact, committed proof before any ACK. If this
        # fails, the API preserves uncertainty (the client keeps the same key).
        with self.reading() as c:
            try:
                committed = verify_existing(c, expense)
            except ApiError:
                raise unavailable() from None
            if committed is None or committed['id'] != row_id:
                raise unavailable()
        return {'status':status,'transaction':committed}

    def web_fingerprint(self):
        """Counts/max IDs and opaque content digests; no rows/keys leave process."""
        with self.reading() as c:
            selector = "idempotency_key GLOB 'finova:web:*' OR source=?"
            specs = {'transactions':f'SELECT * FROM transactions WHERE ({selector}) ORDER BY id',
                     'raw_events':f'''SELECT * FROM raw_events WHERE ({selector}) OR id IN
                         (SELECT raw_event_id FROM transactions WHERE ({selector})) ORDER BY id'''}
            result = {}
            for table, query in specs.items():
                digest = hashlib.sha256()
                n, high = 0, None
                for row in c.execute(query, (SOURCE,) if table == 'transactions' else (SOURCE, SOURCE)):
                    digest.update((json.dumps(list(row), ensure_ascii=True, separators=(',', ':'),
                                             default=lambda v: {'blob': v.hex()}) + '\n').encode())
                    n, high = n + 1, row['id']
                result[table] = {'rows':n,'max_id':high,'sha256':digest.hexdigest()}
            return result
