"""iPhone bank-notification drafts kept in namespaced meta records.

A draft is not a ledger entry. It never touches balances, reports or raw
events, so the notification text leaves the ledger once the owner confirms or
discards it. Confirming reuses the ordinary web expense write with the stable
idempotency key ``web:<draft id>``; a draft whose key already committed is
treated as confirmed and pruned on the next write.
"""
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
import unicodedata
import uuid

from finance_core import write as w
from finance_core.errors import WriteError
from ledger_api.meta import load_metadata
from finova_v1.store import TAIPEI, visible_text
from .web_transaction import choices

PREFIX = 'finova.notification-draft.v1:'
RULE_PREFIX = 'finova.notification-rule.v1:'
LIMIT = 200
SAME_NOTICE = timedelta(minutes=2)
ID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')
FIELDS = {'app', 'title', 'body'}
SIZES = {'app': 60, 'title': 200, 'body': 1000}
STORED = {'id', 'received_at', 'occurred_at', 'app', 'title', 'body', 'amount', 'currency', 'merchant',
          'card_hint', 'bank', 'refund', 'ambiguous', 'fingerprint'}

# At most ten integer digits, matching the web amount limit; longer runs are not amounts.
NUMBER = r'(?<![0-9.,])([0-9]{1,3}(?:,[0-9]{3}){1,3}(?:\.[0-9]{1,4})?|[0-9]{1,10}(?:\.[0-9]{1,4})?)(?![0-9])(?!\s*[%％])'
MAXIMUM = Decimal('9999999999.9999')
CURRENCY_WORDS = (
    (r'NT\$|NTD|TWD|新臺幣|新台幣|臺幣|台幣', 'TWD'), (r'US\$|USD|美元|美金', 'USD'),
    (r'JPY|日圓|日幣|円', 'JPY'), (r'EUR|歐元|€', 'EUR'), (r'HK\$|HKD|港幣', 'HKD'),
    (r'CNY|RMB|人民幣', 'CNY'), (r'KRW|韓元|₩', 'KRW'), (r'GBP|英鎊|£', 'GBP'),
)
# (pattern, currency, explicit): explicit patterns name the currency next to the number.
AMOUNT_PATTERNS = tuple(
    (re.compile(r'(?:' + words + r')\s*' + NUMBER, re.I), code, True) for words, code in CURRENCY_WORDS
) + tuple(
    # `12:30 NT$1,280` or `末四碼1234 NT$500`: a currency word followed by a number belongs to that number.
    (re.compile(r'(?<![0-9][:：])' + NUMBER + r'\s*(?:' + words + r')(?![A-Za-z])(?!\s*[0-9])', re.I), code, True)
    for words, code in CURRENCY_WORDS
) + ((re.compile(NUMBER + r'\s*(?:元|圓)'), 'TWD', False),
     (re.compile(r'(?:金額|消費額|交易額)\s*[:：]?\s*' + NUMBER), 'TWD', False),
     (re.compile(r'(?<![A-Za-z])\$\s*' + NUMBER), 'TWD', False))
FOREIGN = re.compile(r'(?<![A-Za-z])(?:' + '|'.join(words for words, code in CURRENCY_WORDS if code != 'TWD') + r')(?![A-Za-z])', re.I)
REFUND = re.compile(r'退款|退刷|退貨|取消交易|交易取消|沖正|撤銷')
# A charge notice names the spending. Marketing (`最高回饋5,875元`, `滿3,000元`, `NT$1,000即贈`) and bills
# (`應繳金額`, `帳款NT$8,000`) put their cue right next to the number; a cue further back is a merchant name
# (`熊貓外送消費NT$250`) and must not drop the charge.
SPENDING = re.compile(r'刷卡|消費|交易|扣款|支付|付款|授權|簽帳|請款|核准|款項|charge|purchase|spent|transaction', re.I)
# Statements list spending already counted by each charge notice.
BILL = re.compile(r'帳單|已出帳|繳款截止')
PROMO_BEFORE = re.compile(r'(?:(?:回饋|最高|最低|現折|折扣|優惠|紅利|點數|應繳|帳單|帳款|繳款|額度|累計|累積|首刷)[^\s0-9]{0,2}|[滿達贈])\s*$')
PROMO_AFTER = re.compile(r'\s*(?:元|圓)?\s*[，,]?\s*(?:以上|即贈|即可|即享|起)')
CARD = (re.compile(r'(?:末四碼|末4碼|末四位|末4位|尾碼|尾數|末碼)\D{0,4}([0-9]{4})'),
        re.compile(r'[*＊xX•·]{2,}\s*-?\s*([0-9]{4})(?![0-9])'))
MERCHANT = (
    re.compile(r'(?:消費店家|消費商店|特約商店|特店名稱|特店|商店名稱|商店|商家|店家|收款方|交易對象)\s*[:：]\s*([^\n，,。;；]{1,60})'),
    re.compile(r'(?:於|在)\s*([^\s，,。;；0-9][^\n，,。;；]{0,59}?)\s*(?:消費|刷卡|交易|付款|扣款|支付)'),
)
WHEN = re.compile(r'(?<![0-9])(?:(20[0-9]{2})[/-])?([01]?[0-9])[/-]([0-3]?[0-9])\D{0,3}?([0-2]?[0-9]):([0-5][0-9])')
BANKS = (('國泰', ('國泰', 'cube', 'cathay')), ('玉山', ('玉山', 'e.sun', 'esun')),
         ('中國信託', ('中國信託', '中信', 'ctbc')), ('台新', ('台新', 'taishin')),
         ('永豐', ('永豐', 'sinopac')), ('富邦', ('富邦', 'fubon')), ('LINE Bank', ('line bank', '連線銀行')))
CATEGORY_HINTS = ((r'餐|便當|飯|麵|咖啡|飲料|早午餐|麥當勞|星巴克|摩斯|全家|7-?ELEVEN|統一超商|萊爾富', 'food'),
                  (r'捷運|公車|高鐵|台鐵|臺鐵|計程車|Uber|停車|悠遊卡|一卡通|加油|中油', 'transport'),
                  (r'診所|醫院|藥局|藥|眼鏡', 'medical'), (r'Netflix|Spotify|Apple\.com|iCloud|YouTube|訂閱', 'subscription'))


def _text(data, field):
    value = data.get(field)
    if value is None:
        return ''
    if not isinstance(value, str) or '\0' in value:
        w._invalid(field, '通知欄位須為文字')
    value = unicodedata.normalize('NFKC', value).strip()
    if len(value) > SIZES[field]:
        w._invalid(field, '通知內容過長')
    return value


def _decimal(raw):
    try:
        value = Decimal(raw.replace(',', ''))
    except InvalidOperation:
        return None
    return value if 0 < value <= MAXIMUM else None


def _when(text, received):
    match = WHEN.search(text)
    if not match:
        return received
    year, month, day, hour, minute = match.groups()
    try:
        moment = datetime(int(year or received.year), int(month), int(day), int(hour), int(minute), tzinfo=TAIPEI)
    except ValueError:
        return received
    if year is None and moment > received + timedelta(days=1):
        moment = moment.replace(year=moment.year - 1)
    if moment > received + timedelta(minutes=5) or received - moment > timedelta(days=45):
        return received
    return moment


def read_notice(app, title, body, received):
    """Return parsed fields, or None when the notice is not a charge with a money amount."""
    text = '\n'.join(part for part in (title, body) if part)
    if not SPENDING.search(text) and not REFUND.search(text) or BILL.search(text):
        return None
    found, skipped = [], False
    for pattern, code, explicit in AMOUNT_PATTERNS:
        for match in pattern.finditer(text):
            if PROMO_BEFORE.search(text, max(0, match.start() - 8), match.start()) or PROMO_AFTER.match(text, match.end()):
                skipped = True
                continue
            value = _decimal(match[1])
            if value is not None:
                found.append((match.start(), value, code, explicit))
    if not found:
        return None
    found.sort(key=lambda item: item[0])
    _, amount, currency, explicit = found[0]
    if not explicit:
        # `$4.99 USD` or `金額 12.50 USD`: a named foreign currency beats the TWD fallback.
        amount, currency = next(((value, code) for _, value, code, named in found if named and code != 'TWD'),
                                (amount, currency))
    # Several amounts, or a TWD reading next to a foreign currency word, must be checked by hand.
    # A skipped reward or bill amount also means the notice mixes in other figures.
    unsure = (skipped or len({value for _, value, _, _ in found}) > 1
              or currency == 'TWD' and bool(FOREIGN.search(text)))
    merchant = None
    for pattern in MERCHANT:
        if match := pattern.search(text):
            merchant = ' '.join(match[1].split()).strip(' :：-')[:60] or None
            if merchant:
                break
    card = next((match[1] for pattern in CARD if (match := pattern.search(text))), None)
    folded = (app + '\n' + text).casefold()
    bank = next((name for name, words in BANKS if any(word in folded for word in words)), None)
    return {'amount': format(amount, 'f'), 'currency': currency, 'merchant': merchant, 'card_hint': card,
            'bank': bank, 'refund': bool(REFUND.search(text)), 'ambiguous': unsure,
            'occurred_at': _when(text, received).isoformat(timespec='seconds')}


def _fingerprint(app, title, body):
    return hashlib.sha256('\0'.join((app, title, body)).encode()).hexdigest()


def _rule_key(app, bank, card):
    return RULE_PREFIX + hashlib.sha256(json.dumps([bank or app, card], ensure_ascii=False).encode()).hexdigest()[:32]


def stored(c):
    rows = []
    for key, value in c.execute('SELECT key,value FROM meta WHERE substr(key,1,?)=? ORDER BY key', (len(PREFIX), PREFIX)):
        try:
            data = json.loads(value)
            if type(data) is not dict or set(data) != STORED or PREFIX + data['id'] != key or not ID.fullmatch(data['id']):
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            raise WriteError('VALIDATION_ERROR', '通知草稿格式不符，請先核對設定') from None
        rows.append(data)
    return rows


def _confirmed(c, ids):
    if not ids:
        return {}
    marks = ','.join('?' for _ in ids)
    return {key.removeprefix('web:'): tx for key, tx in c.execute(
        f'SELECT idempotency_key,id FROM transactions WHERE idempotency_key IN ({marks})', ['web:' + i for i in ids])}


def _remember_and_prune(c, rows, stamp):
    """Delete drafts whose web entry committed, keeping the card→account choice."""
    done = _confirmed(c, [row['id'] for row in rows])
    for row in rows:
        tx = done.get(row['id'])
        if tx is None:
            continue
        if row['card_hint'] or row['bank']:
            account = c.execute('SELECT account_key FROM transactions WHERE id=?', (tx,)).fetchone()
            if account:
                c.execute('INSERT INTO meta(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE '
                          'SET value=excluded.value,updated_at=excluded.updated_at',
                          (_rule_key(row['app'], row['bank'], row['card_hint']),
                           w._canonical_json({'account_key': account[0]}), stamp))
        c.execute('DELETE FROM meta WHERE key=?', (PREFIX + row['id'],))
    return [row for row in rows if row['id'] not in done]


def _write(c, now, check_enabled, change):
    w._begin(c)
    try:
        check_enabled()
        result = change(w._stamp_now(now))
        check_enabled()
        c.commit()
        return result
    except BaseException as exc:
        w._rollback(c)
        mapped = w._map_failure(exc)
        if mapped is exc:
            raise
        raise mapped from exc


def add(c, data, *, now, check_enabled):
    if type(data) is not dict or not set(data) <= FIELDS:
        w._invalid('notification', '通知欄位錯誤')
    app, title, body = (_text(data, field) for field in ('app', 'title', 'body'))
    if not body and not title:
        w._invalid('body', '通知沒有內容')
    received = now.astimezone(TAIPEI).replace(microsecond=0)
    parsed = read_notice(app, title, body, received)
    if parsed is None:
        return {'status': 'ignored', 'reason': '通知裡沒有金額，未建立草稿'}
    fingerprint = _fingerprint(app, title, body)

    def change(stamp):
        rows = _remember_and_prune(c, stored(c), stamp)
        for row in rows:
            if row['fingerprint'] == fingerprint and abs(received - datetime.fromisoformat(row['received_at'])) <= SAME_NOTICE:
                return {'status': 'duplicate', 'id': row['id']}
        if len(rows) >= LIMIT:
            w._invalid('notification', f'通知草稿已達 {LIMIT} 筆，請先在 Finova 整理')
        draft = {'id': str(uuid.uuid4()), 'received_at': received.isoformat(), 'app': app, 'title': title,
                 'body': body, 'fingerprint': fingerprint, **parsed}
        c.execute('INSERT INTO meta(key,value,updated_at) VALUES(?,?,?)',
                  (PREFIX + draft['id'], w._canonical_json(draft), stamp))
        return {'status': 'created', 'id': draft['id']}

    result = _write(c, now, check_enabled, change)
    return {**result, 'amount': parsed['amount'], 'currency': parsed['currency'], 'merchant': parsed['merchant']}


def _suggest_account(c, row, accounts):
    remembered = c.execute('SELECT value FROM meta WHERE key=?',
                           (_rule_key(row['app'], row['bank'], row['card_hint']),)).fetchone()
    if remembered:
        try:
            key = json.loads(remembered[0])['account_key']
        except (ValueError, TypeError, KeyError):
            key = None
        if key in accounts:
            return key
    aliases = {}
    for alias, key in c.execute('SELECT alias,account_key FROM account_aliases'):
        aliases.setdefault(key, []).append(alias)
    labels = {key: ' '.join([key, name, *aliases.get(key, [])]).casefold() for key, name in accounts.items()}
    # A charge notice is a card charge: the bank's only card account (`玉山 Unicard`, `Cube 信用卡`) beats
    # its deposit accounts, and any of the bank's words (`國泰` or `cube`) may name it.
    cards = {key for key, in c.execute("SELECT account_key FROM accounts WHERE account_group='credit_card'")}
    words = next((words for name, words in BANKS if name == row['bank']), ())
    searches = ((row['card_hint'],), labels), (words, {key: label for key, label in labels.items() if key in cards}),
    searches += ((row['bank'] and row['bank'].casefold(),), labels),
    for needles, pool in searches:
        hits = {key for key, label in pool.items() for needle in needles if needle and needle in label}
        if len(hits) == 1:
            return hits.pop()
    return None


def _suggest_category(c, merchant, categories):
    if not merchant:
        return None
    for (key,) in c.execute("""SELECT category_key FROM transactions WHERE status='confirmed' AND transaction_type='expense'
                               AND merchant=? ORDER BY julianday(timestamp) DESC,id DESC LIMIT 5""", (merchant,)):
        if key in categories:
            return key
    hint = next((key for pattern, key in CATEGORY_HINTS if re.search(pattern, merchant, re.I)), None)
    return hint if hint in categories else None


def _possible_duplicate(c, row, meta):
    if not c.execute('SELECT 1 FROM currencies WHERE code=?', (row['currency'],)).fetchone():
        return None
    scaled = Decimal(row['amount']).scaleb(meta.exponent(row['currency']))
    if scaled != scaled.to_integral_value():
        return None
    minor = int(scaled)
    if not -2**63 < minor < 2**63:
        return None
    day = datetime.fromisoformat(row['occurred_at']).date()
    hit = c.execute("""SELECT id,merchant,date FROM transactions WHERE status='confirmed'
                       AND transaction_type IN ('expense','income') AND currency=? AND amount_minor=?
                       AND date BETWEEN ? AND ? AND idempotency_key<>? ORDER BY id DESC LIMIT 1""",
                    (row['currency'], minor, (day - timedelta(days=1)).isoformat(),
                     (day + timedelta(days=1)).isoformat(), 'web:' + row['id'])).fetchone()
    return {'id': hit[0], 'merchant': hit[1], 'date': hit[2]} if hit else None


def waiting(c):
    rows = stored(c)
    return len(rows) - len(_confirmed(c, [row['id'] for row in rows]))


def listing(c):
    rows = stored(c)
    done = _confirmed(c, [row['id'] for row in rows])
    accounts, categories = choices(c, cards=True, foreign=True)
    meta = load_metadata(c)
    result = []
    for row in rows:
        if row['id'] in done:
            continue
        merchant = row['merchant'] if row['merchant'] and visible_text(row['merchant'], 120) else None
        result.append({
            'id': row['id'], 'received_at': row['received_at'], 'occurred_at': row['occurred_at'],
            'app': row['app'], 'title': row['title'], 'body': row['body'], 'amount': row['amount'],
            'currency': row['currency'], 'merchant': merchant, 'card_hint': row['card_hint'], 'bank': row['bank'],
            'refund': row['refund'], 'ambiguous': row['ambiguous'],
            'idempotency_key': 'web:' + row['id'],
            'suggested_account_key': _suggest_account(c, row, accounts),
            'suggested_category_key': _suggest_category(c, merchant, categories),
            'possible_duplicate': _possible_duplicate(c, row, meta),
        })
    result.sort(key=lambda item: (item['received_at'], item['id']), reverse=True)
    return {'rows': result, 'limit': LIMIT}


def dismiss(c, body, *, now, check_enabled):
    if type(body) is not dict or set(body) != {'id'} or not isinstance(body['id'], str) or not ID.fullmatch(body['id']):
        w._invalid('id', '請選擇一筆通知草稿')
    target = body['id']

    def change(stamp):
        rows = stored(c)
        exists = any(row['id'] == target for row in rows)
        confirmed = target in _confirmed(c, [target])
        _remember_and_prune(c, rows, stamp)
        if exists and not confirmed:
            c.execute('DELETE FROM meta WHERE key=?', (PREFIX + target,))
        return {'status': 'confirmed' if confirmed else ('dismissed' if exists else 'missing'), 'id': target}

    return _write(c, now, check_enabled, change)
