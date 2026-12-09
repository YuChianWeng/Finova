"""Logical account removal preserves keys and blocks delayed writes to them."""
import json
from finance_core import accounts_write as a, write as w
from finance_core.errors import WriteError

PREFIX = 'finova.account-state.v1:'


def states(c):
    result = {}
    for key, raw in c.execute('SELECT key,value FROM meta WHERE substr(key,1,?)=?', (len(PREFIX), PREFIX)):
        try:
            value = json.loads(raw)
            if (type(value) is not dict or set(value) != {'id','deleted','operation_id','updated_at'}
                    or value['id'] != key[len(PREFIX):] or type(value['deleted']) is not bool
                    or not isinstance(value['operation_id'],str) or not isinstance(value['updated_at'],str)):
                raise ValueError()
            result[value['id']] = value
        except (TypeError,ValueError,KeyError):
            raise WriteError('VALIDATION_ERROR','帳戶整理狀態需要核對，暫不開放不完整資料') from None
    return result


def deleted_keys(c):
    return {key for key,value in states(c).items() if value['deleted']}


def ensure_visible(c, key):
    if not isinstance(key,str):w._invalid('id','帳戶識別碼格式錯誤')
    if key in deleted_keys(c):
        raise WriteError('ACCOUNT_INACTIVE','這個帳戶已移至最近整理，請先預覽復原')


def snapshot(c):
    from .fx import listing
    data = a.snapshot(c)
    hidden = deleted_keys(c)
    data['accounts'] = [row for row in data['accounts'] if row['id'] not in hidden]
    data['foreign_accounts'] = listing(c,foreign_only=True,include_archived=True)['accounts']
    return data


def mutate(c, action, body, *, now, origin, check_enabled):
    def guard():
        check_enabled()
        # The core proves a durable exact replay itself. A previously
        # acknowledged management action must never reactivate an account.
        prior = isinstance(body,dict) and isinstance(body.get('idempotency_key'),str) and c.execute(
            'SELECT 1 FROM raw_events WHERE idempotency_key=?', ('accounts:'+body['idempotency_key'],)).fetchone()
        if not prior and isinstance(body,dict):
            ensure_visible(c,body.get('id'))
    return a.mutate(c,action,body,now=now,origin=origin,check_enabled=guard)
