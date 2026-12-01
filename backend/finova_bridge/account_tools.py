"""Schema-preserving account tools; explicit atomic openings and read-only plans."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import re
from urllib.parse import parse_qsl

from finance_core import accounts_write as a, write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import KEY
from ledger_api.timeutil import TAIPEI

MAX_ACCOUNTS = 50
MAX_EVENTS = 20000


def bounded(c, key):
    from .account_state import ensure_visible
    ensure_visible(c,key)
    if c.execute('SELECT COUNT(*) FROM transactions WHERE account_key=?', (key,)).fetchone()[0] > MAX_EVENTS:
        w._invalid('account', '此帳戶超過 20,000 筆變動，本批工具暫不處理；未截斷計算')


def batch_preview(c, body, *, now=None):
    if type(body) is not dict or set(body) != {'as_of', 'rows'} or type(body['rows']) is not list or not 1 <= len(body['rows']) <= MAX_ACCOUNTS:
        w._invalid('request', '請選擇 1–50 個帳戶並填寫各自的日初餘額')
    result = []
    seen = set()
    for item in body['rows']:
        if type(item) is not dict or set(item) != {'id', 'opening_date', 'amount'} or not isinstance(item['id'], str) or item['id'] in seen:
            w._invalid('rows', '期初帳戶不可重複，且須逐項填寫日期及金額')
        seen.add(item['id'])
        bounded(c, item['id'])
        preview = a.preview(c, 'opening', dict(item, as_of=body['as_of']), now=now)
        result.append(dict(preview, id=item['id'], name=a.account(c, item['id'])['display_name'],
                           opening_date=item['opening_date'], opening_amount=a.text(a.money(item['amount']))))
    return {'proof': a.digest({'kind': 'opening-batch', 'body': body, 'rows': result}),
            'rows': result, 'as_of': body['as_of'], 'notice': a.NOTICE}


def confirm_batch(c, body, *, now, origin, check_enabled):
    required = {'as_of', 'rows', 'expected_preview', 'idempotency_key'}
    if type(body) is not dict or set(body) != required or not isinstance(body['idempotency_key'], str) or not KEY.fullmatch(body['idempotency_key']):
        w._invalid('request', '批次期初確認格式錯誤')
    if not isinstance(body['expected_preview'], str) or not re.fullmatch('[a-f0-9]{64}', body['expected_preview']):
        w._invalid('expected_preview', '請先取得完整預覽')
    request = {'action': 'opening-batch', 'body': body}
    key = 'opening-batch:' + body['idempotency_key']
    stamp = w._stamp_now(now)
    org = w._origin({'origin': origin})
    w._begin(c)
    try:
        check_enabled()
        prior = c.execute('SELECT payload_json FROM raw_events WHERE idempotency_key=?', (key,)).fetchall()
        if prior:
            if len(prior) != 1 or json.loads(prior[0][0]).get('request') != request:
                raise w._conflict(key)
            check_enabled()
            c.commit()
            return {'status': 'duplicate', 'id': 'batch', 'updated': [r['id'] for r in body['rows']]}
        w._refuse_if_unsupported(c, w._metadata(c), request_id=org.request_id)
        preview = batch_preview(c, {'as_of': body['as_of'], 'rows': body['rows']}, now=now)
        if preview['proof'] != body['expected_preview']:
            raise WriteError('VERSION_CONFLICT', '預覽後有帳戶或交易變更，請重新預覽；整批均未寫入')
        before = [a.account(c, row['id']) for row in body['rows']]
        for row in body['rows']:
            c.execute('UPDATE accounts SET opening_date=?,opening_balance_minor=?,updated_at=? WHERE account_key=?',
                      (row['opening_date'], a.money(row['amount']), stamp, row['id']))
        after = [a.account(c, row['id']) for row in body['rows']]
        w._insert_raw_event(c, key=key, source=org.source, event_type='finance_account', stamp=stamp,
                            payload={'request': request, 'before': before, 'after': after, 'preview': preview,
                                     'actor': org.actor, 'client': org.client, 'request_id': org.request_id})
        w._refuse_if_unsupported(c, w._metadata(c), request_id=org.request_id)
        check_enabled()
        c.commit()
        return {'status': 'updated', 'id': 'batch', 'updated': [r['id'] for r in body['rows']]}
    except BaseException as exc:
        w._rollback(c)
        mapped = w._map_failure(exc)
        if mapped is exc:
            raise
        raise mapped from exc


def series(c, query, *, now=None):
    now = (now or datetime.now(TAIPEI)).astimezone(TAIPEI)
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=3)
        if len(pairs) != 3 or {k for k, _ in pairs} != {'account', 'from', 'to'}:
            raise ValueError()
        q = dict(pairs)
        first, last = date.fromisoformat(q['from']), date.fromisoformat(q['to'])
        if first.isoformat() != q['from'] or last.isoformat() != q['to'] or not 0 <= (last-first).days < 366 or last > now.date():
            raise ValueError()
    except (ValueError, TypeError):
        w._invalid('range', '請選擇有效日期，最多 366 天，結束日期不可晚於今天')
    account = a.account(c, q['account'])
    bounded(c, q['account'])
    reason = ''
    points = []
    try:
        events = sorted(a.events(account, a.context(c, account)))
        # Validate the anchor and magnitude using the exact same balance rules.
        a.balance(account, events, now)
        start = datetime.combine(date.fromisoformat(account['opening_date']), datetime.min.time(), TAIPEI) if account['opening_date'] is not None and account['opening_balance_minor'] is not None else None
        running = account['opening_balance_minor']
        if start is None or running is None:
            reason = '請先設定並確認期初'
            start = None
        pos = 0
        for offset in range((last-first).days+1):
            day = first + timedelta(days=offset)
            end = min(datetime.combine(day, datetime.max.time(), TAIPEI), now)
            while pos < len(events) and events[pos][0] <= end:
                when, value = events[pos]
                if start is not None and when >= start:
                    running += value
                pos += 1
            value = running if start is not None and end >= start else None
            if value is not None and abs(value) > a.CAP:
                w._invalid('balance', '餘額超過本版可顯示範圍')
            points.append({'date': day.isoformat(), 'amount': a.text(value)})
    except WriteError as error:
        reason = error.message
        points = [{'date': (first+timedelta(days=i)).isoformat(), 'amount': None} for i in range((last-first).days+1)]
    begin, end = points[0]['amount'], points[-1]['amount']
    return {'account': account['account_key'], 'name': account['display_name'], 'from': q['from'], 'to': q['to'],
            'as_of': now.replace(microsecond=0).isoformat(), 'points': points, 'reason': reason,
            'change': a.text(int(Decimal(end)*100)-int(Decimal(begin)*100)) if begin is not None and end is not None else None,
            'notice': a.NOTICE}


def dependency_counts(c, key):
    counts = {}
    for table, column in [('transactions', 'account_key'), ('transactions_trash', 'account_key'),
                          ('account_aliases', 'account_key'), ('balance_snapshots', 'account_key'),
                          ('reconciliations', 'account_key'), ('loans', 'linked_account_key'),
                          ('loan_payments', 'payment_account_key'), ('savings_goals', 'linked_account_key')]:
        counts[table] = c.execute(f'SELECT COUNT(*) FROM {table} WHERE {column}=?', (key,)).fetchone()[0]
    from .templates import snapshot
    counts['templates'] = sum(t['template']['account_key'] == key for t in snapshot(c)['rows'])
    def references(value):
        if isinstance(value, dict):
            return any((k in ('account_key', 'from_account_key', 'to_account_key', 'linked_account_key') and v == key) or references(v) for k, v in value.items())
        return isinstance(value, list) and any(references(v) for v in value)
    counts['recurring_rules'] = 0
    for (raw,) in c.execute('SELECT template_json FROM recurring_rules'):
        try:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError()
            if references(parsed):
                counts['recurring_rules'] += 1
        except (ValueError, TypeError):
            w._invalid('recurring_rules', '有無法解析的週期設定，暫不提供不完整的影響預覽')
    counts['transfer_groups'] = c.execute('SELECT COUNT(DISTINCT transfer_group_id) FROM transactions WHERE account_key=? AND transfer_group_id IS NOT NULL', (key,)).fetchone()[0]
    return counts


def impact(c, body):
    if type(body) is not dict or set(body) != {'id', 'target'} or not isinstance(body['id'], str) or body['target'] is not None and not isinstance(body['target'], str):
        w._invalid('request', '請選擇來源帳戶及選填合併目標')
    from .account_state import ensure_visible
    ensure_visible(c,body['id'])
    if body['target'] is not None:ensure_visible(c,body['target'])
    source = a.account(c, body['id'])
    target = a.account(c, body['target']) if body['target'] is not None else None
    if target and target['account_key'] == source['account_key']:
        w._invalid('target', '合併目標須為另一個帳戶')
    key = source['account_key']
    counts = dependency_counts(c, key)
    target_counts = dependency_counts(c, target['account_key']) if target else None
    counts['self_transfer_groups_after_merge'] = 0
    if target:
        counts['self_transfer_groups_after_merge'] = c.execute('SELECT COUNT(DISTINCT s.transfer_group_id) FROM transactions s JOIN transactions t ON t.transfer_group_id=s.transfer_group_id WHERE s.account_key=? AND t.account_key=? AND s.transfer_group_id IS NOT NULL', (key, target['account_key'])).fetchone()[0]
    delete_reasons = []
    if any(counts[k] for k in counts if k not in ('transfer_groups', 'self_transfer_groups_after_merge')):
        delete_reasons.append('存在帳務、待復原紀錄或其他參照，不能當作空帳戶刪除')
    if source['opening_date'] is not None or source['opening_balance_minor'] is not None:
        delete_reasons.append('已設定期初，需要明確處理期初資料')
    merge_reasons = []
    if not target:
        merge_reasons.append('尚未選擇合併目標')
    else:
        if source['account_group'] != target['account_group'] or source['currency'] != target['currency']:
            merge_reasons.append('來源與目標的帳戶類型及幣別必須相同')
        if not target['is_active']:
            merge_reasons.append('目標已封存，請先恢復帳戶')
        if counts['self_transfer_groups_after_merge']:
            merge_reasons.append('兩帳戶之間有轉帳／卡費，合併後會形成同帳戶轉帳')
        if source['opening_date'] is not None or target['opening_date'] is not None:
            merge_reasons.append('已有期初，須另核對合併起點與金額，不能直接相加')
        if any(counts[k] or target_counts[k] for k in ('transactions_trash', 'reconciliations', 'loans', 'loan_payments', 'savings_goals', 'recurring_rules', 'templates', 'balance_snapshots')):
            merge_reasons.append('有其他關聯資料，須先制定並預覽各自遷移方式')
    return {'id': key, 'name': source['display_name'], 'target': target['account_key'] if target else None,
            'target_name': target['display_name'] if target else None, 'counts': counts, 'target_counts': target_counts,
            'empty_delete_blockers': delete_reasons, 'merge_blockers': merge_reasons,
            'execution_available': False,
            'notice': '這是唯讀影響評估；需要執行時請前往刪除／合併與復原，依該頁支援範圍重新預覽確認。封存可在帳戶管理操作，歷史及餘額會保留。交易修改紀錄與原始稽核須持續保留。'}
