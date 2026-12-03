"""Bounded authenticated history for the existing TWD cash-expense scope.

The v1 website writer is append-only. A cursor fixes the first request's id
ceiling and as-of, and is bound to the exact filters and this server lifetime.
No summary or account balance is inferred from this projection.
"""
from datetime import date, datetime
from urllib.parse import parse_qsl
import base64
import hashlib
import hmac
import json
import re
import secrets

from .errors import ApiError
from .store import SAFE_ID_MAX, TAIPEI, catalog_choices, transaction_view

MAX_DAYS = 366
MAX_LIMIT = 100
DEFAULT_LIMIT = 25
SCOPE = 'supported-twd-cash-expenses'


def capabilities():
    return {
        'schema_version': 1,
        'features': {
            'cash_expense_create': True, 'transaction_detail': True, 'cash_expense_history': True,
            'income_create': False, 'bank_expense_create': False, 'transfer_create': False,
            'credit_card': False, 'transaction_update': False, 'transaction_delete': False,
            'transaction_restore': False, 'bulk_write': False, 'accounts_write': False,
            'account_balance': False, 'reconcile': False, 'reports': False,
            'budgets': False, 'projects': False, 'goals': False, 'recurring': False,
            'categories_write': False, 'tags_write': False, 'attachments': False,
        },
        'history': {'endpoint': '/api/ledger/history', 'max_days': MAX_DAYS,
                    'max_limit': MAX_LIMIT, 'default_limit': DEFAULT_LIMIT, 'scope': SCOPE},
        'write_scope': {'types': ['expense'], 'account_groups': ['cash'], 'currencies': ['TWD']},
    }


def invalid(message='歷史查詢參數不符，請重新查詢'):
    return ApiError('VALIDATION_ERROR', message)


class HistoryReader:
    def __init__(self, now=None, *, choices=catalog_choices, view=None,
                 scope=SCOPE, types=('expense',), context=lambda c:None, uncategorized_types=(), currency='TWD'):
        self.uncategorized_types=uncategorized_types
        self.currency=currency
        self._secret = secrets.token_bytes(32)
        self._now = now or (lambda: datetime.now(TAIPEI))
        self.choices,self.view,self.scope,self.types,self.context=choices,view,scope,types,context

    def _encode(self, payload):
        raw = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()
        body = base64.urlsafe_b64encode(raw).rstrip(b'=')
        return (body+b'.'+hmac.new(self._secret, body, hashlib.sha256).hexdigest().encode()).decode()

    def _decode(self, value):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,1400}\.[a-f0-9]{64}', value):
            raise invalid('分頁已失效，請重新查詢')
        body, signature = value.encode().split(b'.')
        if not hmac.compare_digest(hmac.new(self._secret, body, hashlib.sha256).hexdigest().encode(), signature):
            raise invalid('分頁已失效，請重新查詢')
        return json.loads(base64.urlsafe_b64decode(body+b'='*((-len(body)) % 4)))

    def page(self, connection, query):
        try:
            if len(query) > 1800 or re.search(r'%(?![0-9a-fA-F]{2})', query):
                raise ValueError()
            pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True,
                              encoding='utf-8', errors='strict', max_num_fields=5)
            params = dict(pairs)
            if len(params) != len(pairs) or not {'from', 'to'} <= params.keys() <= {'from', 'to', 'limit', 'account', 'cursor'}:
                raise ValueError()
            if any(not re.fullmatch(r'\d{4}-\d{2}-\d{2}', params[k]) for k in ('from', 'to')):
                raise ValueError()
            first, last = date.fromisoformat(params['from']), date.fromisoformat(params['to'])
            now = self._now().astimezone(TAIPEI)
            if not 0 <= (last-first).days < MAX_DAYS or last > now.date():
                raise ValueError()
            limit_text = params.get('limit', str(DEFAULT_LIMIT))
            if not re.fullmatch(r'[1-9][0-9]{0,2}', limit_text) or not 1 <= int(limit_text) <= MAX_LIMIT:
                raise ValueError()
            limit = int(limit_text)
            if any(not v for v in params.values()):
                raise ValueError()
        except (ValueError, UnicodeError):
            raise invalid('請選擇有效日期，區間最多 366 天且不可晚於今天') from None
        accounts, categories = self.choices(connection)
        context = self.context(connection)
        account = params.get('account')
        if account is not None and account not in accounts:
            raise invalid('帳戶不屬於目前可查詢的帳戶')
        filters = {'from': params['from'], 'to': params['to'], 'account': account, 'limit': limit}
        if 'cursor' in params:
            cursor = self._decode(params['cursor'])
            if cursor.get('v') != 1 or cursor.get('filters') != filters:
                raise invalid('查詢條件已改變，請重新查詢')
        else:
            high = connection.execute('SELECT COALESCE(MAX(id),0) FROM transactions').fetchone()[0]
            if not 0 <= high <= SAFE_ID_MAX:
                raise ApiError('DB_BUSY', '帳本包含無法安全查詢的識別碼')
            cursor = {'v': 1, 'filters': filters, 'high': high, 'as_of': now.isoformat(), 'after': None, 'skipped': 0}
        raw = []
        if accounts and categories:
            selected = [account] if account is not None else list(accounts)
            marks = lambda values: ','.join('?' for _ in values)
            category_clause=f"category_key IN ({marks(categories)})"
            if self.uncategorized_types:
                category_clause=f"({category_clause} OR (category_key IS NULL AND transaction_type IN ({marks(self.uncategorized_types)})))"
            currency_clause=' AND currency=?' if self.currency is not None else ''
            sql = f'''SELECT *, COALESCE(julianday(timestamp),0.0) AS history_sort FROM transactions
                WHERE transaction_type IN ({marks(self.types)}) AND status='confirmed'{currency_clause}
                AND account_key IN ({marks(selected)}) AND {category_clause}
                AND COALESCE(date(timestamp,'+8 hours'),date)>=?
                AND COALESCE(date(timestamp,'+8 hours'),date)<=? AND id<=?
                AND (julianday(timestamp) IS NULL OR julianday(timestamp)<=julianday(?))'''
            values = [*self.types, *([self.currency] if self.currency is not None else []), *selected, *categories, *self.uncategorized_types, params['from'], params['to'], cursor['high'], cursor['as_of']]
            if cursor['after'] is not None:
                instant, row_id = cursor['after']
                sql += ' AND (COALESCE(julianday(timestamp),0.0)<? OR (COALESCE(julianday(timestamp),0.0)=? AND id<?))'
                values += [instant, instant, row_id]
            sql += ' ORDER BY history_sort DESC,id DESC LIMIT ?'
            raw = connection.execute(sql, [*values, limit+1]).fetchall()
        has_more, rows, invalid_rows = len(raw) > limit, [], 0
        scanned = raw[:limit]
        for row in scanned:
            try:
                rows.append(self.view(row,context) if self.view else transaction_view(row, accounts[row['account_key']], categories[row['category_key']]))
            except (ValueError, TypeError, OverflowError):
                invalid_rows += 1
        cursor['skipped'] += invalid_rows
        next_cursor = None
        if has_more:
            cursor['after'] = [scanned[-1]['history_sort'], scanned[-1]['id']]
            next_cursor = self._encode(cursor)
        return {'rows': rows, 'next_cursor': next_cursor,
                'coverage': {'scope': self.scope, 'from': params['from'], 'to': params['to'], 'account_key': account,
                             'as_of': cursor['as_of'], 'id_ceiling': cursor['high'], 'has_more': has_more,
                             'excluded_invalid': cursor['skipped'], 'complete': not has_more and cursor['skipped'] == 0}}
