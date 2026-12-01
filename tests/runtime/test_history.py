"""Real v1 DDL, synthetic rows only; no production paths or credentials."""
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'runtime'))
from finova_v1.errors import ApiError
from finova_v1.history import HistoryReader, capabilities
from finova_v1.store import TAIPEI

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=TAIPEI)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.executescript(Path(__file__).with_name('schema-v1.sql').read_text())
        self.reader = HistoryReader(lambda: NOW)
        for key, currency, kind, active, debt, bucket in (
            ('Wallet', 'TWD', 'cash', 1, 0, 'living'), ('Cash2', 'TWD', 'cash', 1, 0, 'living'),
            ('Card', 'TWD', 'credit_card', 1, 1, 'living'), ('Foreign', 'USD', 'cash', 1, 0, 'living'),
            ('Dormant', 'TWD', 'cash', 0, 0, 'living'), ('Invest', 'TWD', 'cash', 1, 0, 'investment'),
        ):
            self.db.execute('INSERT INTO accounts(account_key,display_name,currency,account_type,is_active,is_debt,bucket,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
                            (key,key,currency,kind,active,debt,bucket,NOW.isoformat(),NOW.isoformat()))
        for key in ('food', 'income', 'loan_interest', 'other'):
            self.db.execute('INSERT INTO categories(category_key,display_name,created_at,updated_at) VALUES(?,?,?,?)',
                            (key,key,NOW.isoformat(),NOW.isoformat()))

    def tearDown(self):
        self.db.close()

    def add(self, *, stamp='2026-11-30T11:00:00+08:00', account='Wallet', typ='expense',
            category='food', amount=0.1, currency='TWD', status='confirmed'):
        values = {'idempotency_key': 'synthetic:'+str(self.db.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]),
                  'timestamp':stamp, 'date':stamp[:10], 'time':stamp[11:19], 'account_key':account,
                  'transaction_type':typ, 'category_key':category, 'amount':amount, 'signed_amount':-amount,
                  'currency':currency, 'status':status, 'merchant':'合成記錄', 'client':'synthetic',
                  'source':'telegram-hermes', 'data_quality':'user_entered', 'created_at':NOW.isoformat(), 'updated_at':NOW.isoformat()}
        return self.db.execute('INSERT INTO transactions('+','.join(values)+') VALUES('+','.join('?' for _ in values)+')',
                               list(values.values())).lastrowid

    def page(self, **params):
        return self.reader.page(self.db, urlencode({'from':'2026-11-01','to':'2026-11-30',**params}))

    def test_capabilities_do_not_enable_unimplemented_writers(self):
        result = capabilities()
        self.assertEqual({k for k,v in result['features'].items() if v},
                         {'cash_expense_create','transaction_detail','cash_expense_history'})
        self.assertEqual(result['write_scope']['types'], ['expense'])

    def test_stable_pages_exclude_new_and_backdated_inserts(self):
        ids = [self.add() for _ in range(71)]
        first = self.page(limit=25)
        self.assertEqual(len(first['rows']), 25)
        self.add(stamp='2026-11-15T10:00:00+08:00')
        self.add(stamp='2026-11-30T11:30:00+08:00')
        pages = [first]
        while pages[-1]['next_cursor']:
            pages.append(self.page(limit=25, cursor=pages[-1]['next_cursor']))
        actual = [r['id'] for p in pages for r in p['rows']]
        self.assertEqual(actual, list(reversed(ids)))
        self.assertTrue(pages[-1]['coverage']['complete'])
        self.assertTrue(all(p['coverage']['id_ceiling'] == 71 for p in pages))
        self.assertTrue(all(p['coverage']['as_of'] == first['coverage']['as_of'] for p in pages))

    def test_scope_and_canonical_account_filter(self):
        wallet = self.add()
        other = self.add(account='Cash2')
        for change in ({'typ':'income','category':'income'}, {'account':'Card'}, {'account':'Foreign','currency':'USD'},
                       {'account':'Dormant'}, {'account':'Invest'}, {'category':'loan_interest'}, {'status':'pending'}):
            self.add(**change)
        self.assertEqual({r['id'] for r in self.page()['rows']}, {wallet,other})
        self.assertEqual([r['id'] for r in self.page(account='Cash2')['rows']], [other])
        with self.assertRaises(ApiError):
            self.page(account='Card')

    def test_filters_and_server_lifetime_are_bound_to_cursor(self):
        for _ in range(3): self.add()
        cursor = self.page(limit=1)['next_cursor']
        for change in ({'limit':2}, {'account':'Cash2'}, {'to':'2026-11-29'}):
            with self.subTest(change=change), self.assertRaises(ApiError):
                self.page(limit=change.get('limit',1), cursor=cursor, **{k:v for k,v in change.items() if k!='limit'})
        with self.assertRaises(ApiError):
            self.page(limit=1,cursor=cursor[:-1]+('0' if cursor[-1]!='0' else '1'))
        with self.assertRaises(ApiError):
            HistoryReader(lambda:NOW).page(self.db,urlencode({'from':'2026-11-01','to':'2026-11-30','limit':1,'cursor':cursor}))

    def test_invalid_queries_are_rejected(self):
        bad = ['', 'from=2026-11-01', 'from=2026-11-01&to=2026-11-30&from=2026-11-02',
               'from=2026-02-30&to=2026-11-30', 'from=2025-01-01&to=2026-11-30',
               'from=2026-12-01&to=2026-12-02', 'from=2026-11-30&to=2026-11-01',
               'from=2026-11-01&to=2026-11-30&limit=0', 'from=2026-11-01&to=2026-11-30&limit=101',
               'from=2026-11-01&to=2026-11-30&account=', 'from=2026-11-01&to=2026-11-30&account=%FF',
               'from=2026-11-01&to=2026-11-30&account=%ZZ', 'from=2026-11-01&to=2026-11-30&q=anything',
               'from=2026-11-01&to=2026-11-30&account=Wallet%27%20OR%201%3D1']
        for query in bad:
            with self.subTest(query=query), self.assertRaises(ApiError) as error:
                self.reader.page(self.db,query)
            self.assertEqual(error.exception.code,'VALIDATION_ERROR')

    def test_invalid_rows_are_disclosed_and_empty_pages_still_advance(self):
        good = self.add()
        for _ in range(3):
            row = self.add()
            self.db.execute('UPDATE transactions SET signed_amount=amount WHERE id=?',(row,))
        pages = [self.page(limit=2)]
        self.assertEqual(pages[0]['rows'], [])
        while pages[-1]['next_cursor']:
            pages.append(self.page(limit=2,cursor=pages[-1]['next_cursor']))
        self.assertEqual([r['id'] for p in pages for r in p['rows']], [good])
        self.assertEqual(pages[-1]['coverage']['excluded_invalid'], 3)
        self.assertFalse(pages[-1]['coverage']['complete'])

    def test_taipei_date_and_asof_boundaries(self):
        previous = self.add(stamp='2026-11-28T16:30:00+00:00')
        same = self.add(stamp='2026-11-29T16:00:00+00:00')
        self.add(stamp='2026-11-30T12:01:00+08:00')
        result = self.page(**{'from':'2026-11-30','to':'2026-11-30'})
        self.assertEqual([r['id'] for r in result['rows']], [same])
        self.assertNotIn(previous,[r['id'] for r in result['rows']])
        self.assertEqual(result['rows'][0]['date'], '2026-11-30')

    def test_read_has_no_side_effects_or_partial_financial_summary(self):
        self.add()
        before = self.db.total_changes
        result = self.page()
        self.assertEqual(self.db.total_changes,before)
        self.assertNotIn('summary',result)
        self.assertIsNone(result['rows'][0]['balance_after'])
        self.assertEqual(result['rows'][0]['amount']['amount'],'0.10')
        empty = self.page(**{'from':'2026-11-01','to':'2026-11-02'})
        self.assertEqual(empty['rows'],[])
        self.assertTrue(empty['coverage']['complete'])


if __name__ == '__main__':
    unittest.main()
