"""Bank notifications become owner drafts without touching the ledger."""
from contextlib import closing, nullcontext
from datetime import datetime
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sqlite3

import pytest

from backend.tests.test_consumer_entries import Gate
from backend.tests.test_legacy_bridge import templates, payload
from backend.tests.test_owner_v2 import ledger
from finance_core.errors import WriteError
from finova_bridge import notification_drafts as drafts
from finova_bridge.web_transaction import parse
from finova_v1.errors import ApiError
from finova_v1.store import TAIPEI
from finova_v2.consumers import dispatch
from finova_v2.portal import BASE, read, route
from ledger_api.integrity import audit

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 1, 12, 40, tzinfo=TAIPEI)
CUBE = {'app': 'CUBE', 'title': '國泰世華銀行 刷卡通知',
        'body': '您的信用卡末四碼1234於12/01 12:34在全家便利商店消費NT$1,280元'}
ESUN = {'app': '玉山Wallet', 'title': '消費通知', 'body': '卡號 ****5678 交易金額 TWD 88 商店：路易莎咖啡'}


def notice(**data):
    return {'channel': 'iphone', 'action': 'notification', 'data': data}


def put(store, data, now=NOW):
    with closing(store._open(write=True)) as c:
        return drafts.add(c, data, now=now, check_enabled=lambda: None)


def counts(store):
    with store.reading() as c:
        return tuple(c.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                     for table in ('transactions', 'raw_events', 'transaction_history'))


@pytest.mark.parametrize('app,title,body,expected', [
    (CUBE['app'], CUBE['title'], CUBE['body'],
     {'amount': '1280', 'currency': 'TWD', 'merchant': '全家便利商店', 'card_hint': '1234', 'bank': '國泰',
      'refund': False, 'ambiguous': False, 'occurred_at': '2026-12-01T12:34:00+08:00'}),
    (ESUN['app'], ESUN['title'], ESUN['body'],
     {'amount': '88', 'currency': 'TWD', 'merchant': '路易莎咖啡', 'card_hint': '5678', 'bank': '玉山',
      'refund': False, 'ambiguous': False, 'occurred_at': NOW.isoformat()}),
    ('CUBE', '海外消費', '末4碼9999 於 AMAZON.COM 交易 USD 12.50', {'amount': '12.50', 'currency': 'USD',
     'merchant': 'AMAZON.COM', 'card_hint': '9999', 'bank': '國泰', 'refund': False, 'ambiguous': False,
     'occurred_at': NOW.isoformat()}),
    ('玉山Wallet', '退款通知', '商店：路易莎咖啡，退刷 $88，另有 NT$ 10 折抵', {'amount': '88', 'currency': 'TWD', 'merchant': '路易莎咖啡',
     'card_hint': None, 'bank': '玉山', 'refund': True, 'ambiguous': True, 'occurred_at': NOW.isoformat()}),
])
def test_reads_amount_merchant_card_and_time(app, title, body, expected):
    assert drafts.read_notice(app, title, body, NOW) == expected


@pytest.mark.parametrize('body', ['已於 LINE POINTS：國泰人壽獲得1點點數', '您的帳單已出帳，請於 12/25 前繳款', '本月刷卡滿額享好禮'])
def test_notices_without_money_are_ignored_and_not_stored(ledger, body):
    assert dispatch(ledger, Gate(), notice(app='CUBE', title='國泰世華', body=body))['status'] == 'ignored'
    with ledger.reading() as c:
        assert drafts.listing(c)['rows'] == []


def test_draft_is_kept_outside_ledger_and_repeated_notice_is_one(ledger):
    before = counts(ledger)
    first = put(ledger, CUBE)
    assert (first['status'], first['amount'], first['merchant']) == ('created', '1280', '全家便利商店')
    assert put(ledger, CUBE) == {**first, 'status': 'duplicate'}
    assert put(ledger, CUBE, NOW.replace(minute=45))['status'] == 'created'
    assert dispatch(ledger, Gate(), notice(**ESUN))['status'] == 'created'
    assert counts(ledger) == before
    with ledger.reading() as c:
        rows = drafts.listing(c)['rows']
        assert audit(c).ok
    assert sorted(row['app'] for row in rows) == ['CUBE', 'CUBE', '玉山Wallet']
    cube = next(row for row in rows if row['app'] == 'CUBE')
    assert cube['idempotency_key'] == 'web:' + cube['id'] and cube['possible_duplicate'] is None


def test_only_iphone_channel_with_writes_on_may_add(ledger):
    with pytest.raises(ApiError):
        dispatch(ledger, Gate(), {**notice(**CUBE), 'channel': 'cli'})
    gate = Gate()
    gate.enabled = False
    with pytest.raises(ApiError) as error:
        dispatch(ledger, gate, notice(**CUBE))
    assert error.value.code == 'METHOD_NOT_ALLOWED'
    for bad in ({**CUBE, 'amount': '1'}, {**CUBE, 'body': 'x' * 1001}, {'app': 'CUBE'}):
        with pytest.raises(WriteError):
            put(ledger, bad)


def test_confirm_uses_web_key_once_then_remembers_card_account(ledger):
    with sqlite3.connect(ledger.path) as c:
        c.execute("UPDATE accounts SET display_name='國泰CUBE 1234' WHERE account_key='Second'")
    draft_id = put(ledger, CUBE)['id']
    with ledger.reading() as c:
        row = drafts.listing(c)['rows'][0]
    assert row['suggested_account_key'] == 'Second' and row['suggested_category_key'] == 'food'
    body = payload(idempotency_key=row['idempotency_key'], amount=row['amount'], account_key='Bank',
                   merchant=row['merchant'], occurred_at=row['occurred_at'])
    assert ledger.create(parse(body), lambda: None, nullcontext)['status'] == 'created'
    assert ledger.create(parse(body), lambda: None, nullcontext)['status'] == 'duplicate'
    with ledger.reading() as c:
        assert drafts.listing(c)['rows'] == []
        tx = c.execute('SELECT idempotency_key FROM transactions').fetchall()
    assert [r[0] for r in tx] == ['web:' + draft_id]
    with sqlite3.connect(ledger.path) as c:
        assert drafts.dismiss(c, {'id': draft_id}, now=NOW, check_enabled=lambda: None)['status'] == 'confirmed'
        assert drafts.dismiss(c, {'id': draft_id}, now=NOW, check_enabled=lambda: None)['status'] == 'confirmed'
    later = {**CUBE, 'body': '您的信用卡末四碼1234於12/01 12:38在全家便利商店消費NT$55元'}
    put(ledger, later)
    with ledger.reading() as c:
        row = drafts.listing(c)['rows'][0]
        assert c.execute("SELECT COUNT(*) FROM meta WHERE key LIKE 'finova.notification-draft.v1:%'").fetchone()[0] == 1
    assert row['suggested_account_key'] == 'Bank' and row['possible_duplicate'] is None


def test_possible_duplicate_and_dismiss(ledger):
    assert ledger.create(parse(payload(amount='1280.00', occurred_at='2026-12-01T04:00:00Z')), lambda: None, nullcontext)
    draft_id = put(ledger, CUBE)['id']
    with ledger.reading() as c:
        assert drafts.listing(c)['rows'][0]['possible_duplicate']['merchant'] == '合成午餐'
    with sqlite3.connect(ledger.path) as c:
        assert drafts.dismiss(c, {'id': draft_id}, now=NOW, check_enabled=lambda: None)['status'] == 'dismissed'
        with pytest.raises(WriteError):
            drafts.dismiss(c, {'id': 'not-a-draft'}, now=NOW, check_enabled=lambda: None)
    with ledger.reading() as c:
        assert drafts.listing(c)['rows'] == []


def test_portal_routes_and_read():
    assert route(BASE + 'notification-drafts', 'GET', '') == ('read', 'notification-drafts', None)
    assert route(BASE + 'notification-drafts/dismiss', 'POST', '') == ('write', 'notification-drafts', 'dismiss')
    with pytest.raises(ApiError):
        route(BASE + 'notification-drafts/dismiss', 'GET', '')


def test_portal_read_rejects_query(ledger):
    with ledger.reading() as c:
        assert read(c, ('read', 'notification-drafts', None), '') == {'rows': [], 'limit': drafts.LIMIT}


def test_intake_translates_notification_only_with_known_fields():
    import sys
    sys.path.insert(0, str(ROOT / 'integrations/consumer-entries'))
    spec = spec_from_file_location('intake_for_notice', ROOT / 'integrations/consumer-entries/finance_intake_server.py')
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.translate({'event_type': 'finance_notification', **CUBE}) == ('notification', CUBE)
    with pytest.raises(ValueError):
        module.translate({'event_type': 'finance_notification', **CUBE, 'amount': '1'})


def test_notification_shortcut_is_silent_and_signs_only_the_notice():
    spec = spec_from_file_location('build_shortcut_notice', ROOT / 'integrations/iphone/build-shortcut.py')
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    import plistlib
    workflow = plistlib.loads(plistlib.dumps(module.build_notification(), fmt=plistlib.FMT_BINARY))
    actions = workflow['WFWorkflowActions']
    identifiers = [a['WFWorkflowActionIdentifier'].removeprefix('is.workflow.actions.') for a in actions]
    assert identifiers == ['gettext', 'gettext', 'gettext', 'dictionary', 'base64encode', 'gettext', 'hash', 'downloadurl']
    assert workflow['WFWorkflowHasShortcutInputVariables'] is True
    notice_text = actions[2]['WFWorkflowActionParameters']['WFTextActionText']['Value']
    assert list(notice_text['attachmentsByRange'].values()) == [{'Type': 'ExtensionInput'}]
    items = actions[3]['WFWorkflowActionParameters']['WFItems']['Value']['WFDictionaryFieldValueItems']
    assert [item['WFKey']['Value']['string'] for item in items] == ['event_type', 'body']
    assert items[0]['WFValue']['Value']['string'] == 'finance_notification'


def test_waiting_drafts_appear_in_owner_reminders(ledger):
    from finova_bridge.reminders import listing
    put(ledger, CUBE)
    with ledger.reading() as c:
        rows = listing(c, NOW)['rows']
    assert {'kind': 'notification', 'name': '1 筆通知草稿待確認', 'detail': 'iPhone 刷卡通知'} in rows


@pytest.mark.parametrize('body,amount,currency,ambiguous', [
    ('外幣金額 12.50 USD', '12.50', 'USD', False),
    ('消費金額 1,000 JPY', '1000', 'JPY', False),
    ('於 APPLE.COM/BILL 消費 $4.99 USD', '4.99', 'USD', False),
    ('消費 12.50美金', '12.50', 'USD', False),
    ('海外消費 1,000円', '1000', 'JPY', False),
    ('消費 NT$380（原幣 USD）', '380', 'TWD', True),
])
def test_foreign_currency_after_the_number_is_not_read_as_twd(body, amount, currency, ambiguous):
    parsed = drafts.read_notice('CUBE', '刷卡通知', body, NOW)
    assert (parsed['amount'], parsed['currency'], parsed['ambiguous']) == (amount, currency, ambiguous)


def test_oversized_numbers_are_not_amounts_and_cannot_break_listing(ledger):
    assert drafts.read_notice('CUBE', '', '消費NT$1234567890123456789012', NOW) is None
    assert drafts.read_notice('CUBE', '', '交易序號 12345678901234 金額 NT$99', NOW)['amount'] == '99'
    assert put(ledger, {'app': 'CUBE', 'body': '消費 NT$9,999,999,999.99'})['status'] == 'created'
    with ledger.reading() as c:
        assert drafts.listing(c)['rows'][0]['amount'] == '9999999999.99'
        assert drafts.waiting(c) == 1


def test_date_after_at_word_is_not_a_merchant():
    assert drafts.read_notice('CUBE', '', '於 2026/12/01 12:30 消費 NT$100', NOW)['merchant'] is None


@pytest.mark.parametrize('body,amount,currency', [
    ('12/01 12:30 NT$1,280 全家', '1280', 'TWD'), ('12/01 12:30 TWD 88', '88', 'TWD'),
    ('2026/12/01 12:30 USD 12.50', '12.50', 'USD'), ('末四碼1234 NT$500', '500', 'TWD'),
    ('消費金額：12.50 USD', '12.50', 'USD'), ('金額:12.50 USD', '12.50', 'USD'), ('交易金額：1,000 日圓', '1000', 'JPY'),
])
def test_time_or_card_digits_before_currency_are_not_amounts(body, amount, currency):
    parsed = drafts.read_notice('CUBE', '刷卡通知', body, NOW)
    assert (parsed['amount'], parsed['currency'], parsed['ambiguous']) == (amount, currency, False)


def test_foreign_words_inside_names_do_not_warn():
    assert drafts.read_notice('CUBE', '', '於 EUROPA CAFE 消費 NT$120', NOW)['ambiguous'] is False


@pytest.mark.parametrize('title, body, expected', [
    ('國泰世華', '【刷卡通知】金額NT$695元\n卡號末四碼1234於 2026/12/01 12:32在\nOPENAI *CHATGPT SUBSCR 刷卡。'
     '立即以點數即時折抵，最高可折抵消費金額30%，點擊查看消費明細',
     {'amount': '695', 'currency': 'TWD', 'merchant': 'OPENAI *CHATGPT SUBSCR', 'card_hint': '1234',
      'bank': '國泰', 'refund': False, 'ambiguous': False, 'occurred_at': '2026-12-01T12:32:00+08:00'}),
    ('玉山銀行', '信用卡消費135元通知',
     {'amount': '135', 'currency': 'TWD', 'merchant': None, 'card_hint': None, 'bank': '玉山',
      'refund': False, 'ambiguous': False, 'occurred_at': '2026-12-01T12:40:00+08:00'}),
])
def test_reads_real_cube_and_esun_wallet_notices(title, body, expected):
    """Shapes copied from real notifications; a percentage is never a second amount."""
    assert drafts.read_notice('', title, body, NOW) == expected


@pytest.mark.parametrize('body', [
    '玉山雙12購物盛典,給今年一個完美Ending\n最高回饋5,875元或現折萬元!2026年最後一檔網購活動,無論是交換禮物或是寵愛自己玉山都能滿足您!',
    '國泰世華\n本月刷卡滿3,000元享5%回饋，最高回饋300元',
    '帳單已出爐，本期應繳金額NT$12,345',
    '信用卡帳單：本期消費總額請參考，帳單金額NT$8,000',
    '信用卡帳款NT$8,000已於12/09自動扣款成功',
    '您本期帳單消費金額NT$8,000，繳款截止日12/25',
    '信用卡帳單已出帳，帳單消費金額 NT$8,000',
    '新戶首刷禮！活動期間刷卡NT$1,000即贈好禮',
    '累積消費達NT$5,000，即可獲得星巴克券',
    '單筆刷卡NT$3,000以上，分期0利率',
])
def test_marketing_and_statement_amounts_are_not_charges(body):
    """A real promo once became a draft; rewards, thresholds and bills are not spending."""
    assert drafts.read_notice('', '', body, NOW) is None


def test_points_offset_keeps_the_charge_and_asks_for_a_check():
    body = '卡號末四碼1234於OPENAI刷卡交易，交易時間2026-12-01 12:32:49。點數每1點可折抵NT$1刷卡消費'
    parsed = drafts.read_notice('', '【可折抵刷卡通知】約NT$695', body, NOW)
    assert (parsed['amount'], parsed['ambiguous']) == ('695', True)


@pytest.mark.parametrize('body, amount, ambiguous', [
    ('您的玉山卡於12/09 15:32在熊貓外送消費NT$250', '250', False),
    ('卡號末四碼1234於12/09在Uber Eats外送 消費NT$320', '320', False),
    ('於Foodpanda外送刷卡250元', '250', False),
    ('卡號末四碼1234於享溫馬消費NT$500', '500', False),
    ('卡號末四碼1234於滿福堡店消費NT$99', '99', False),
    ('紅利折抵後消費NT$900', '900', False),
    ('卡號末四碼1234於熊貓外送消費NT$250，本月累計消費NT$3,000', '250', True),
])
def test_merchant_words_that_look_like_promos_keep_the_charge(body, amount, ambiguous):
    """Only a cue right before or after the number marks it as marketing; a skipped figure asks for a check."""
    parsed = drafts.read_notice('', '刷卡通知', body, NOW)
    assert (parsed['amount'], parsed['ambiguous']) == (amount, ambiguous)


def test_bank_notice_without_card_digits_suggests_the_bank_card_account(ledger):
    """玉山 notices carry no card digits and CUBE ones never say 國泰 in the account name; deposit accounts lose."""
    with sqlite3.connect(ledger.path) as c:
        for key, name, card in (('Bank', '玉山銀行', 0), ('Second', '玉山 Unicard', 1),
                                ('Wallet', '國泰投資交割戶', 0), ('Invest', 'Cube 信用卡', 1)):
            c.execute("UPDATE accounts SET display_name=?, bucket='living', is_debt=?, account_type=?, "
                      "account_group=? WHERE account_key=?",
                      (name, card, 'debt' if card else 'cash', 'credit_card' if card else 'bank', key))
    put(ledger, {'title': '玉山銀行', 'body': '信用卡消費135元通知'})
    put(ledger, {'title': '國泰世華', 'body': '【刷卡通知】金額NT$695元\n卡號末四碼1234於 2026/12/01 12:32在\nOPENAI 刷卡。'})
    with ledger.reading() as c:
        rows = {row['amount']: row['suggested_account_key'] for row in drafts.listing(c)['rows']}
    assert rows == {'135': 'Second', '695': 'Invest'}
