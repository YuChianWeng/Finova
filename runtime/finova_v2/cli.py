"""Allowlisted local commands backed by the same Store and projection as Web."""
from contextlib import nullcontext
from datetime import datetime
from urllib.parse import urlencode
from uuid import uuid4
import re

from finova_v1.errors import ApiError
from finova_v1.store import SAFE_ID_MAX, TAIPEI

from . import portal
from .projection import Projection


READS = {
    'accounts': 'accounts', 'balance-series': 'balance-series',
    'search': 'search', 'export': 'export', 'report': 'report',
    'settings': 'settings', 'trash': 'trash', 'metadata': 'metadata',
    'suggestions': 'suggestions', 'templates': 'templates',
    'account-operations': 'account-operations', 'organization': 'organization',
    'cards': 'cards', 'card-statement': 'card-statement', 'fx': 'fx',
    'planning': 'planning', 'budget': 'budget', 'project-detail': 'project-detail',
    'reminders': 'reminders', 'receipt-info': 'record-extras',
    'receipt-photo': 'receipt-photo', 'obligations': 'obligations',
    'trash-schedule': 'trash-schedule', 'notification-drafts': 'notification-drafts',
}
DETAIL_READS = {'tx-detail', 'tx-recent', 'tx-history', 'tx-changes', 'tx-copy',
                'template-draft', 'catalog', 'capabilities'}
QUERIES = {
    'balance-series', 'search', 'export', 'report', 'suggestions',
    'card-statement', 'budget', 'project-detail', 'receipt-info', 'receipt-photo',
}
WRITES = {
    'tx-update': 'transactions/{id}/update',
    'tx-delete': 'transactions/{id}/delete',
    'tx-restore': 'transactions/{id}/restore',
    'transfer-create': 'transfers',
    'account-create': 'accounts/create', 'account-update': 'accounts/update',
    'account-archive': 'accounts/archive',
    'opening-confirm': 'opening/confirm', 'opening-batch-confirm': 'opening-batch/confirm',
    'reconcile-confirm': 'reconcile/confirm',
    'cleanup-confirm': 'account-cleanup/confirm',
    'bulk-confirm': 'bulk-edit/confirm',
    'organization-confirm': 'organization/confirm',
    'trash-schedule-set': 'organization/schedule',
    'category-create': 'categories/create', 'category-update': 'categories/update',
    'category-structure': 'categories/structure',
    'tag-create': 'tags/create', 'tag-update': 'tags/update', 'tag-delete': 'tags/delete',
    'template-create': 'templates/create', 'template-update': 'templates/update',
    'template-delete': 'templates/delete',
    'card-refund': 'cards/refund', 'card-import': 'cards/import',
    'card-match': 'cards/match', 'card-unmatch': 'cards/unmatch',
    'card-ignore': 'cards/ignore', 'card-finalize': 'cards/finalize', 'card-reopen': 'cards/reopen',
    'fx-confirm': 'fx/confirm', 'fx-account-create': 'fx/account',
    'budget-set': 'planning/budget', 'budget-remove': 'planning/budget-remove',
    'project-set': 'planning/project', 'project-budget-set': 'planning/project-budget',
    'project-budget-remove': 'planning/project-budget-remove',
    'goal-set': 'planning/goal', 'goal-entry': 'planning/goal-entry',
    'reminder-settings-set': 'planning/reminder-settings', 'rule-set': 'planning/rule',
    'rule-confirm': 'planning/rule-confirm', 'rule-skip': 'planning/rule-skip',
    'receipt-info-set': 'record-extras/edit', 'receipt-attach': 'record-extras/attachment',
    'receipt-remove': 'record-extras/remove-attachment',
    'obligation-open': 'obligations/open', 'obligation-settle': 'obligations/settle',
    'obligation-reverse': 'obligations/reverse',
    'notification-dismiss': 'notification-drafts/dismiss',
}
# These Web POST endpoints only prepare plans. Their CLI equivalents open a
# read-only connection, including when the shared writer gate is off.
PREVIEWS = {
    'opening-preview': 'opening/preview', 'opening-batch-preview': 'opening-batch/preview',
    'reconcile-preview': 'reconcile/preview', 'account-impact': 'accounts/impact',
    'cleanup-preview': 'account-cleanup/preview', 'bulk-preview': 'bulk-edit/preview',
    'organization-preview': 'organization/preview', 'card-preview': 'cards/preview',
    'fx-preview': 'fx/preview',
}
APPROVALS = {
    'cleanup-request': 'cleanup-confirm',
    'organization-request': 'organization-confirm',
    'trash-schedule-request': 'trash-schedule-set',
}

PROJECTION = Projection()


def bad_input(message='CLI 請求格式錯誤'):
    return ApiError('VALIDATION_ERROR', message)


def commands():
    return {
        'read': sorted(set(READS) | DETAIL_READS),
        'preview': sorted(PREVIEWS),
        'apply': sorted(set(WRITES) | {'tx-create'}),
        'owner_approval': sorted(APPROVALS),
    }


def query_from(data):
    if any(type(value) not in (str, int, bool) for value in data.values()):
        raise bad_input('查詢條件須為純量')
    return urlencode({
        key: str(value).lower() if type(value) is bool else value
        for key, value in data.items()
    })


def transaction_id(data):
    value = data.get('id')
    if type(value) not in (str, int) or not re.fullmatch('[1-9][0-9]{0,15}', str(value)):
        raise bad_input('請提供有效的交易 id')
    number = int(value)
    if number > SAFE_ID_MAX:
        raise bad_input('請提供有效的交易 id')
    return number


def portal_match(suffix, method):
    matched = portal.route(portal.BASE + suffix, method, '')
    if matched is None:
        raise RuntimeError('CLI command is missing its Web operation')
    return matched


def copy_draft(connection, row):
    if row.get('linked_fee') or row.get('card_refund_of') or 'transfer_accounts_archived' in row or row.get('obligation_id'):
        raise bad_input('這筆交易不支援複製')
    now = datetime.now(TAIPEI).replace(microsecond=0).isoformat()
    data = {'type': row['type'], 'occurred_at': now, 'note': row['note'],
            'idempotency_key': 'web:' + str(uuid4())}
    transfer = row.get('transfer')
    if transfer:
        other = transfer['counterpart']
        leg = {'account_key': row['account']['account_key'], 'amount': row['amount']}
        out, incoming = (leg, other) if transfer['leg'] == 'out' else (other, leg)
        data.update(from_account_key=out['account_key'], to_account_key=incoming['account_key'],
                    amount_out=out['amount']['amount'], amount_in=incoming['amount']['amount'])
        if transfer.get('fee'):
            data['fee'] = {'amount': transfer['fee']['amount'], 'category_key': transfer['fee_category_key']}
        return {'command': 'transfer-create', 'data': data}
    category = row['category']
    project = row.get('project')
    project_id = project['project_id'] if project else None
    if project_id and not any(item['project_id'] == project_id
                              for item in PROJECTION.catalog(connection)['projects_active']):
        project_id = None
    if category is None:
        raise bad_input('請先為原紀錄分類')
    data.update(amount=row['amount']['amount'], currency=row['amount']['currency'],
                account_key=row['account']['account_key'],
                category_key=(category['sub'] or category['main'])['category_key'],
                merchant=row['merchant'], tag_ids=[tag['tag_id'] for tag in row['tags']],
                project_id=project_id)
    return {'command': 'tx-create', 'data': data}


def template_draft(connection, data):
    if 'id' not in data or set(data) - {'id', 'amount', 'occurred_at'} or type(data['id']) is not str:
        raise bad_input('請提供範本 id，可另指定金額與發生時間')
    listing = portal.read(connection, portal_match('templates', 'GET'), '')
    row = next((item for item in listing['rows'] if item['id'] == data['id']), None)
    if row is None:
        raise ApiError('NOT_FOUND', '找不到這個範本')
    if not row['available']:
        raise bad_input(row['unavailable_reason'])
    draft = row['template'] | {
        'idempotency_key': 'web:' + str(uuid4()),
        'occurred_at': data.get('occurred_at', datetime.now(TAIPEI).replace(microsecond=0).isoformat()),
    }
    if 'amount' in data:
        draft['amount'] = data['amount']
    return {'command': 'tx-create', 'data': draft}


def read(store, command, data):
    with store.reading() as connection:
        if command in READS:
            if data and command not in QUERIES:
                raise bad_input('此命令不接受查詢條件')
            return portal.read(connection, portal_match(READS[command], 'GET'), query_from(data))
        if command == 'template-draft':
            return template_draft(connection, data)
        if command == 'tx-history':
            return PROJECTION.history.page(connection, query_from(data))
        if command in ('tx-detail', 'tx-changes', 'tx-copy'):
            if set(data) != {'id'}:
                raise bad_input('請提供交易 id')
            row_id = transaction_id(data)
            if command == 'tx-changes':
                return portal.read(connection, portal_match(f'transactions/{row_id}/history', 'GET'), '')
            row = PROJECTION.detail(connection, row_id)
            return copy_draft(connection, row) if command == 'tx-copy' else row
        if data:
            raise bad_input('此命令不接受查詢條件')
        if command == 'tx-recent':
            return PROJECTION.recent(connection)
        if command == 'catalog':
            return PROJECTION.catalog(connection)
        return PROJECTION.capabilities()


def preview(store, command, data):
    return store.preview(portal_match(PREVIEWS[command], 'POST'), data)


def requires_approval(command, data):
    if command == 'cleanup-confirm':
        return data.get('kind') != 'restore'
    if command == 'organization-confirm':
        return data.get('action') != 'bulk-undo'
    return command == 'trash-schedule-set' and data.get('enabled') is not False


def prepare_approval(store, request, data):
    command = APPROVALS[request]
    data = dict(data)
    if not requires_approval(command, data):
        raise bad_input('此操作可直接使用對應的 confirm 或 set 命令')
    if request == 'trash-schedule-request':
        from finova_bridge.trash_maintenance import CONFIRM
        if set(data) - {'enabled', 'hour', 'idempotency_key'} or data.get('enabled') is not True or (
            type(data.get('hour')) is not int or not 0 <= data['hour'] <= 23
        ):
            raise bad_input('請提供 enabled=true 與 0 到 23 的 hour')
        current = read(store, 'trash-schedule', {})
        plan = {'current': current, 'new': {'enabled': True, 'hour': data['hour']},
                'notice': '台北時間到達指定小時後，排程可永久清理符合條件的到期整組交易。'}
        data.update(expected_revision=current['revision'], confirmation=CONFIRM)
    else:
        if request == 'cleanup-request':
            data.setdefault('operation_id', 'webop:' + str(uuid4()))
        plan = preview(store, request.removesuffix('-request') + '-preview',
                       {key: value for key, value in data.items() if key != 'idempotency_key'})
        if plan.get('blockers') or not plan.get('can_confirm', True):
            return command, None, plan
        data['expected_preview'] = plan['proof']
        if request == 'cleanup-request':
            data['confirm_name'] = plan['source_name']
        else:
            data['confirmation'] = plan['confirm']
    data.setdefault('idempotency_key', 'web:' + str(uuid4()))
    from finance_core.metadata_write import KEY
    if type(data['idempotency_key']) is not str or not KEY.fullmatch(data['idempotency_key']):
        raise bad_input('請使用 finova key 產生的識別鍵')
    return command, data, plan


def apply(store, gate, command, data, *, approved=False):
    if requires_approval(command, data) and not approved:
        raise ApiError('APPROVAL_REQUIRED', '請先用對應的 request 命令預覽，交由帳本擁有人批准')
    with gate.admit() as enabled:
        if command == 'tx-create':
            return store.create(PROJECTION.parse(data), enabled, nullcontext, actor='cli:owner')
        suffix = WRITES[command]
        if '{id}' in suffix:
            suffix = suffix.format(id=transaction_id(data))
            data = {key: value for key, value in data.items() if key != 'id'}
        return store.mutate(portal_match(suffix, 'POST'), data, enabled, nullcontext, actor='cli:owner')
