"""Plan an account merge that can include opening balances and transfer groups."""
from datetime import date, datetime, time, timedelta

from finance_core import accounts_write as a, write as w
from finance_core.errors import WriteError
from finova_v1.errors import ApiError
from ledger_api.money import exact_minor
from ledger_api.timeutil import TAIPEI

from .lifecycle import subject

TRANSFERS = ('transfer', 'credit_card_payment')
LINKS = (
    ('loan_payments', 'transaction_id'),
    ('reconciliations', 'adjustment_transaction_id'),
    ('savings_goal_entries', 'linked_transaction_id'),
    ('recurring_occurrences', 'transaction_id'),
)
MAX_ROWS = 500


def opening(source, target, source_rows, target_rows, now):
    fields = ('opening_date', 'opening_balance_minor')
    old_source = [source[field] for field in fields]
    old_target = [target[field] for field in fields]
    if old_source == old_target == [None, None]:
        return None
    day, left = old_source
    other_day, right = old_target
    try:
        valid_day = day == other_day and date.fromisoformat(day).isoformat() == day
    except (ValueError, TypeError):
        valid_day = False
    if not valid_day or day > now.astimezone(TAIPEI).date().isoformat() or type(left) is not int or type(right) is not int:
        w._invalid('opening_date', '兩邊須有同一台北日期的已確認期初，才能合併期初')
    source_events = a.events(source, source_rows)
    target_events = a.events(target, target_rows)
    combined = dict(target, opening_balance_minor=left + right)
    a.balance(source, source_events, now)
    a.balance(target, target_events, now)
    a.balance(combined, source_events + target_events, now)
    return {'date': day, 'source': a.text(left), 'target': a.text(right), 'combined': a.text(left + right)}


def amount(row, field, exponent=2):
    return exact_minor(row[field + '_minor'], row[field], exponent)


def aligned_opening(source, target, source_rows, target_rows, now):
    """Roll the earlier confirmed opening to the later Taipei midnight."""
    values = []
    for account, rows in ((source, source_rows), (target, target_rows)):
        day, base = account['opening_date'], account['opening_balance_minor']
        if not isinstance(day, str) or type(base) is not int:
            w._invalid('opening_date', '兩邊都須設定已確認的期初，才能對齊期初')
        events = a.events(account, rows)
        a.balance(account, events, now)
        if day > now.astimezone(TAIPEI).date().isoformat():
            w._invalid('opening_date', '期初日期不可晚於今天')
        values.append((day, base, events))
    later_day = max(day for day, _, _ in values)
    earlier_day = min(day for day, _, _ in values)
    if earlier_day == later_day:
        w._invalid('opening_date', '同一天的期初請使用進階合併')
    midnight = datetime.combine(date.fromisoformat(later_day), time.min, TAIPEI)
    before_boundary = midnight - timedelta(microseconds=1)
    amounts = [
        base if day == later_day else a.balance(account, events, before_boundary)
        for account, (day, base, events) in zip((source, target), values)
    ]
    combined = sum(amounts)
    combined_account = dict(target, opening_date=later_day, opening_balance_minor=combined)
    a.balance(combined_account, values[0][2]+values[1][2], now)
    return {
        'date':later_day,
        'source':a.text(values[0][1]), 'target':a.text(values[1][1]),
        'source_date':values[0][0], 'target_date':values[1][0],
        'source_movement':a.text(amounts[0]-values[0][1]),
        'target_movement':a.text(amounts[1]-values[1][1]),
        'combined':a.text(combined),
    }


def supplied_opening(source, target, source_rows, target_rows, now, amount):
    accounts = (source, target)
    missing = [index for index, account in enumerate(accounts)
               if account['opening_date'] is None and account['opening_balance_minor'] is None]
    if len(missing) != 1:
        w._invalid('opening_date','須恰有一邊缺少期初；兩邊都有期初時請使用原合併方式')
    missing_index = missing[0]
    known = accounts[1-missing_index]
    day = known['opening_date']
    existing = known['opening_balance_minor']
    if not isinstance(day,str) or type(existing) is not int or day > now.astimezone(TAIPEI).date().isoformat():
        w._invalid('opening_date','另一邊須有完整且有效的已確認期初')
    provided = a.money(amount)
    amounts = [existing, existing]
    amounts[missing_index] = provided
    events = [a.events(account, rows) for account,rows in zip(accounts,(source_rows,target_rows))]
    for account, base, movements in zip(accounts, amounts, events):
        a.balance(dict(account,opening_date=day,opening_balance_minor=base),movements,now)
    combined = sum(amounts)
    a.balance(dict(target,opening_date=day,opening_balance_minor=combined),events[0]+events[1],now)
    return {'date':day,'source':a.text(amounts[0]),'target':a.text(amounts[1]),
            'combined':a.text(combined),'provided_for':('source','target')[missing_index]}


def eligible(row,exponent=2,*,allow_project=False):
    if (row['transfer_group_id'] or '').startswith('obligation:'):
        w._invalid('account','涉及應收應付時，請先核對原款項')
    if (row['project_id'] is not None and not allow_project) or row['recurring_rule_id'] is not None:
        w._invalid('account', '有專案或週期交易的紀錄須另行核對')
    unsigned = amount(row, 'amount',exponent)
    signed = amount(row, 'signed_amount',exponent)
    negative = row['transaction_type'] == 'expense' or row['transfer_leg'] == 'out'
    if unsigned is None or unsigned <= 0 or signed != (-unsigned if negative else unsigned):
        w._invalid('account', '交易金額或正負方向不一致，須先核對原紀錄')


def transfer_rows(c, row, source, target, *, allow_foreign=False):
    group = row['transfer_group_id']
    legs = w._fetch_group(c, group)
    if len(legs) != 2 or {leg['transfer_leg'] for leg in legs} != {'out', 'in'}:
        w._invalid('account', '轉帳配對不完整，無法合併')
    out, incoming = w._ordered_legs(legs)
    if any(leg['fee_of_transaction_id'] is not None for leg in legs):
        w._invalid('account', '轉帳腿不能同時是手續費')
    if (any(out[field]!=incoming[field] for field in ('transaction_type','date','timestamp'))
            or out['currency']==incoming['currency'] and amount(out,'amount',currency_precision(c,out['currency']))!=
               amount(incoming,'amount',currency_precision(c,incoming['currency']))):
        w._invalid('account', '轉帳／卡費兩腿的時間、類型或金額不一致')
    if not allow_foreign and (out['currency']!='TWD' or incoming['currency']!='TWD'):
        w._invalid('account','涉及跨幣別轉帳，請使用複雜關聯合併')
    accounts = [target if target is not None and leg['account_key'] == source else leg['account_key']
                for leg in (out, incoming)]
    if accounts[0] == accounts[1]:
        w._invalid('account', '合併後會形成同帳戶轉帳／卡費，請選擇其他目標')
    if allow_foreign:
        from .web_transaction import choices
        permitted,_=choices(c,readable=True,cards=True,foreign=True)
        if any(key not in permitted for key in accounts):
            w._invalid('account','轉帳對手帳戶不支援此整理')
        payer,payee=[a.rows(c,'SELECT * FROM accounts WHERE account_key=?',(key,))[0] for key in accounts]
        if (payer['currency'],payee['currency'])!=(out['currency'],incoming['currency']):
            w._invalid('account','整理須保留轉帳兩端原幣')
    else:
        payer, payee = [a.account(c, key) for key in accounts]
    if payer['is_debt'] or bool(payee['is_debt']) != (out['transaction_type'] == 'credit_card_payment'):
        w._invalid('account', '不符合轉帳或繳卡費的帳戶類型')
    fees = w._linked_fees(c, legs)
    if len({w._version_of(item) for item in legs + fees}) != 1:
        w._invalid('account', '轉帳與手續費版本不一致，須先核對原紀錄')
    if any(fee['date'] != out['date'] or fee['timestamp'] != out['timestamp'] for fee in fees):
        w._invalid('account', '手續費與原轉帳時間不一致')
    return legs + fees


def currency_precision(c,code):
    row=c.execute('SELECT minor_exponent FROM currencies WHERE code=?',(code,)).fetchone()
    if row is None:w._invalid('currency','找不到交易幣別精度')
    return row[0]


def plan_rows(c, source_rows, source, target, *, complex_links=False):
    rows = {}
    # Read original transfer legs first so a fee always resolves through its parent.
    for item in source_rows:
        if item['id'] in rows or item['fee_of_transaction_id'] is not None:
            continue
        row = subject(c, item['id'])
        if row['transaction_type'] in TRANSFERS:
            unit = transfer_rows(c, row, source, target,allow_foreign=complex_links)
        else:
            unit = [row]
        for member in unit:
            checked = subject(c, member['id'], allow_fee=True)
            eligible(checked,currency_precision(c,checked['currency']) if complex_links else 2,
                     allow_project=complex_links)
            rows[checked['id']] = checked
            if len(rows) > MAX_ROWS:
                w._invalid('account', '含轉帳兩腿及手續費的完整整理超過 500 筆')
    if any(row['id'] not in rows for row in source_rows):
        w._invalid('account', '有找不到完整原轉帳的手續費，無法合併')
    return [rows[key] for key in sorted(rows)]


def validate_references(rows, evidence):
    if {row['id'] for row in evidence.get('rows', [])} != {row['id'] for row in rows}:
        w._invalid('account', '有額外的轉帳或手續費連結，須先核對整組紀錄')
    if any(evidence.get('links', {}).values()) or evidence.get('trash'):
        w._invalid('account', '有交易被其他功能連結或同組紀錄待復原，須另行核對')


def related(c, rows, *, limited):
    """Bind rows outside the accounts and references from other features."""
    ids = [row['id'] for row in rows]
    if not ids:
        return {}
    marks = ','.join('?' for _ in ids)
    groups = sorted({row['transfer_group_id'] for row in rows if row['transfer_group_id'] is not None})
    result = {'links': {}}
    for table, column in LINKS:
        result['links'][table] = limited(c, f'SELECT * FROM {table} WHERE {column} IN ({marks}) ORDER BY rowid', ids)
    group_clause = ''
    if groups:
        group_clause = ' OR transfer_group_id IN (' + ','.join('?' for _ in groups) + ')'
    result['rows'] = limited(c, f'SELECT * FROM transactions WHERE id IN ({marks}) OR fee_of_transaction_id IN ({marks}){group_clause} ORDER BY id', (*ids, *ids, *groups))
    result['trash'] = limited(c, f"SELECT * FROM transactions_trash WHERE id IN ({marks}) OR json_extract(row_json,'$.fee_of_transaction_id') IN ({marks}){group_clause} ORDER BY id", (*ids, *ids, *groups))
    result['tags'] = limited(c, f'SELECT * FROM transaction_tags WHERE transaction_id IN ({marks}) ORDER BY transaction_id,tag_id', ids)
    result['history'] = limited(c, f'SELECT * FROM transaction_history WHERE transaction_id IN ({marks}) ORDER BY id', ids)
    keys = sorted({row['account_key'] for row in result['rows']})
    result['accounts'] = limited(c, 'SELECT * FROM accounts WHERE account_key IN (' + ','.join('?' for _ in keys) + ') ORDER BY account_key', keys)
    return result


def preview(c, source, target, source_rows, target_rows, now, *, limited, align=False, missing_amount=None,complex_links=False):
    blockers = []
    if source['is_debt'] and any(source[field] is not None and source[field] != target[field]
                                 for field in ('statement_day', 'due_day', 'credit_limit_minor')):
        blockers.append('來源信用卡的結帳日、繳款日或額度和目標不同，須先核對')
    try:
        if missing_amount is not None:
            proposed = supplied_opening(source,target,source_rows,target_rows,now,missing_amount)
        else:
            calculate = aligned_opening if align else opening
            proposed = calculate(source, target, source_rows, target_rows, now)
    except WriteError as error:
        proposed = None
        blockers.append(error.message)
    try:
        rows = plan_rows(c, source_rows, source['account_key'], target['account_key'],complex_links=complex_links)
        evidence = related(c, rows, limited=limited)
        validate_references(rows, evidence)
    except (WriteError, ApiError) as error:
        rows, evidence = [], {}
        blockers.append(error.message)
    return rows, evidence, proposed, blockers
