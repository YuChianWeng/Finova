"""Change the parent or sort order of an owner category without remapping IDs."""
import json
import re

from finance_core import accounts_write as a, write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import KEY, revision

CATEGORY_KEY = re.compile(r'[A-Za-z0-9_.:-]{1,100}')


def change(c, body, *, now, origin, check_enabled):
    if (type(body) is not dict or set(body) != {'id','parent_key','sort_order','expected_revision','idempotency_key'}
            or not isinstance(body['id'],str) or not CATEGORY_KEY.fullmatch(body['id'])
            or body['parent_key'] is not None and (not isinstance(body['parent_key'],str) or not CATEGORY_KEY.fullmatch(body['parent_key']))
            or type(body['sort_order']) is not int or not -9999<=body['sort_order']<=9999
            or not isinstance(body['expected_revision'],str) or not re.fullmatch('[0-9a-f]{64}',body['expected_revision'])
            or not isinstance(body['idempotency_key'],str) or not KEY.fullmatch(body['idempotency_key'])):
        w._invalid('request','請選擇有效主分類及 −9999 至 9999 的整數排序')
    item, parent, order = body['id'], body['parent_key'], body['sort_order']
    key = 'category-structure:' + body['idempotency_key']
    org = w._origin({'origin':origin})
    stamp = w._stamp_now(now)
    w._begin(c)
    try:
        check_enabled()
        prior = c.execute('SELECT payload_json FROM raw_events WHERE idempotency_key=?',(key,)).fetchall()
        if prior:
            if len(prior)!=1 or json.loads(prior[0][0]).get('request')!=body:
                raise w._conflict(key)
            check_enabled()
            c.commit()
            return {'status':'duplicate','id':item}
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        found = a.rows(c,'SELECT * FROM categories WHERE category_key=?',(item,))
        if not found or not found[0]['is_active'] or found[0]['kind'] not in ('income','expense'):
            w._invalid('id','找不到可調整的分類')
        before = found[0]
        if revision(before)!=body['expected_revision']:
            raise WriteError('VERSION_CONFLICT','分類已變更，請重新讀取')
        if item==parent:
            w._invalid('parent_key','分類不能成為自己的主分類')
        if parent is not None and parent!=before['parent_category']:
            found = a.rows(c,'SELECT * FROM categories WHERE category_key=?',(parent,))
            if (not found or found[0]['kind']!=before['kind'] or not found[0]['is_active']
                    or found[0]['is_hidden'] or found[0]['parent_category'] is not None):
                w._invalid('parent_key','請選擇同類型、啟用且未隱藏的主分類')
            if c.execute('SELECT 1 FROM categories WHERE parent_category=? LIMIT 1',(item,)).fetchone():
                w._invalid('parent_key','有子分類的主分類只能調整排序')
        if parent!=before['parent_category'] and c.execute(
                'SELECT 1 FROM categories WHERE category_key<>? AND parent_category IS ? AND kind=? AND is_active=1 AND display_name=?',
                (item,parent,before['kind'],before['display_name'])).fetchone():
            w._invalid('parent_key','目標層級已有相同名稱的分類')
        if (parent,order)!=(before['parent_category'],before['sort_order']):
            c.execute('UPDATE categories SET parent_category=?,sort_order=?,updated_at=? WHERE category_key=?',(parent,order,stamp,item))
        after = a.rows(c,'SELECT * FROM categories WHERE category_key=?',(item,))[0]
        w._insert_raw_event(c,key=key,source=org.source,event_type='finance_metadata',stamp=stamp,
                            payload={'operation':'category_structure','request':body,'before':before,'after':after,
                                     'actor':org.actor,'client':org.client,'request_id':org.request_id})
        w._refuse_if_unsupported(c,w._metadata(c),request_id=org.request_id)
        check_enabled()
        c.commit()
        return {'status':'updated','id':item}
    except BaseException as error:
        w._rollback(c)
        mapped = w._map_failure(error)
        if mapped is error:
            raise
        raise mapped from error
