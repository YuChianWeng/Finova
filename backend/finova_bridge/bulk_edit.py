"""Versioned owner-only category and tag changes to selected TWD entries."""
import json
import re

from finance_core import accounts_write as a, write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import KEY
from finova_v1.store import SAFE_ID_MAX

from .lifecycle import subject
from .web_transaction import choices

LIMIT = 50
FIELDS = {'ids', 'action', 'value'}
ACTIONS = ('category', 'add-tag', 'remove-tag')


def prepare(c, body, stamp=None):
    if (type(body) is not dict or set(body) != FIELDS or body['action'] not in ACTIONS
            or not isinstance(body['value'], str) or not body['value']
            or type(body['ids']) is not list or not 1 <= len(body['ids']) <= LIMIT
            or any(type(tx_id) is not int or not 1 <= tx_id <= SAFE_ID_MAX for tx_id in body['ids'])
            or len(set(body['ids'])) != len(body['ids'])):
        w._invalid('request', '請選擇 1 至 50 筆不同的紀錄，以及一項分類或標籤操作')
    action, key = body['action'], body['value']
    if action == 'category':
        if key not in choices(c)[1]:
            w._invalid('category', '請選擇目前開放的分類')
        item = a.rows(c, 'SELECT * FROM categories WHERE category_key=?', (key,))[0]
    else:
        matches = a.rows(c, 'SELECT * FROM tags WHERE tag_id=?', (key,))
        if not matches:
            w._invalid('tag', '找不到這個標籤')
        item = matches[0]
    planned, evidence, changes = [], [], []
    for tx_id in body['ids']:
        row = subject(c, tx_id)
        if row['transaction_type'] not in ('income', 'expense') or row['fee_of_transaction_id'] is not None:
            w._invalid('id', '批次整理只支援已確認的一般收支，轉帳、卡費與手續費請整組處理')
        tags = w._fetch_tags(c, tx_id)
        after, after_tags = dict(row), tags
        if action == 'category':
            if row['transaction_type'] != item['kind']:
                w._invalid('category', '選取的每筆收支都須符合新分類類型')
            after['category_key'] = key
        elif action == 'add-tag' and key not in tags:
            after_tags = (*tags, key)
            if len(after_tags) > w.TAG_LIMIT:
                w._invalid('tag', '有紀錄加入後會超過標籤上限，整批未更新')
        elif action == 'remove-tag':
            after_tags = tuple(tag for tag in tags if tag != key)
        category = c.execute('SELECT display_name FROM categories WHERE category_key=?', (row['category_key'],)).fetchone()
        effective = row != after or tags != after_tags
        if effective:
            after.update(version=w._version_of(row)+1, updated_at=stamp)
            changes.append(w._Change(before=row,before_tags=tags,after=after,after_tags=after_tags))
        planned.append({'id': tx_id, 'date': row['date'], 'name': row['merchant'] or '',
                        'category': category[0] if category else '', 'changes': effective})
        evidence.append({'row': row, 'tags': tags, 'category': category[0] if category else ''})
    return {
        'proof': a.digest({'inputs': body, 'item': item, 'records': evidence}),
        'name': item['display_name'] if action == 'category' else item['name'],
        'affected': len(changes),
        'rows': planned,
    }, changes


def mutate(c, body, *, now, origin, check_enabled):
    if (type(body) is not dict or set(body) != FIELDS | {'expected_preview', 'idempotency_key'}
            or not isinstance(body['idempotency_key'],str) or not KEY.fullmatch(body['idempotency_key'])
            or not isinstance(body['expected_preview'],str) or not re.fullmatch('[a-f0-9]{64}',body['expected_preview'])):
        w._invalid('request','請先預覽後再確認整批分類或標籤')
    key = 'bulk-edit:' + body['idempotency_key']
    stamp = w._stamp_now(now)
    org = w._origin({'origin':origin})
    w._begin(c)
    try:
        check_enabled()
        prior = c.execute('SELECT payload_json FROM raw_events WHERE idempotency_key=?',(key,)).fetchall()
        if prior:
            saved = json.loads(prior[0][0])
            if len(prior)!=1 or saved.get('request') != body:
                raise w._conflict(key)
            check_enabled()
            c.commit()
            return {'status':'duplicate', 'ids':saved['ids']}
        meta = w._metadata(c)
        w._refuse_if_unsupported(c,meta,request_id=org.request_id)
        plan, changes = prepare(c,{field:body[field] for field in FIELDS},stamp)
        if plan['proof'] != body['expected_preview']:
            raise WriteError('VERSION_CONFLICT','預覽的分類、標籤或紀錄已有變更，整批未更新')
        if not changes:
            w._invalid('request','所選紀錄已符合設定，沒有變更')
        ids = [row_id for row_id,_ in w._apply_changes(c,changes,action=w.ACTION_UPDATE,origin=org,stamp=stamp)]
        w._insert_raw_event(c,key=key,source=org.source,event_type=w.EVENT_TYPE_UPDATE,stamp=stamp,
                            payload={'operation':'bulk_metadata','request':body,'ids':ids,
                                     'actor':org.actor,'client':org.client,'request_id':org.request_id})
        w._refuse_if_unsupported(c,meta,ids=ids,request_id=org.request_id)
        check_enabled()
        c.commit()
        return {'status':'updated','ids':ids}
    except BaseException as error:
        w._rollback(c)
        mapped = w._map_failure(error)
        if mapped is error:
            raise
        raise mapped from error
