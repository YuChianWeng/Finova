"""Purge expired complete transaction groups while retaining the original audit."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime
import json

from finance_core import accounts_write as a,write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import KEY

from . import account_cleanup,account_delete,account_merge,account_state,planning


SCHEDULE_KEY='finova.trash-schedule.v1:settings'
LAST_KEY='finova.trash-schedule.v1:last'
SCHEDULE_DEFAULT={'enabled':False,'hour':3}
CONFIRM='啟用到期清理'


def groups(c,now):
    items=account_cleanup.limited(c,'SELECT * FROM transactions_trash ORDER BY id')
    decoded={row['id']:w._decode_trash(row) for row in items}
    partitions=defaultdict(list)
    for item in items:
        original=decoded[item['id']]
        reason=item['delete_reason'] or ''
        if reason.startswith(account_delete.REASON_PREFIX):
            key=('account',reason.removeprefix(account_delete.REASON_PREFIX))
        elif original['transfer_group_id'] is not None:
            key=('transfer',original['transfer_group_id'])
        elif original['fee_of_transaction_id'] in decoded:
            parent=decoded[original['fee_of_transaction_id']]
            key=('transfer',parent['transfer_group_id'])
        else:
            continue
        if key[1]:partitions[key].append((item,original))
    ready=[]
    blocked=0
    deferred=0
    visible=account_state.states(c)
    for (kind,key),pieces in partitions.items():
        if any(now<a.instant(row['purge_after']) for row,_ in pieces):
            continue
        records=[record for _,record in pieces]
        ids={row['id'] for row in records}
        if len(records)>500:
            blocked+=1
            continue
        if kind=='account':
            operation=account_cleanup.stored(c,key)
            state=visible.get(operation['source']) if operation else None
            if (not operation or operation['kind']!='delete-linked' or operation['restored_at']
                    or now<a.instant(operation['purge_after']) or set(operation['transaction_ids'])!=ids
                    or not state or not state['deleted'] or state['operation_id']!=key):
                blocked+=1
                continue
        else:
            legs=[row for row in records if row['transfer_group_id']==key]
            if len(legs)!=2 or {row['transfer_leg'] for row in legs}!={'out','in'} or len(records)>3:
                blocked+=1
                continue
            out=next(row for row in legs if row['transfer_leg']=='out')
            if (any(row['transaction_type'] not in account_merge.TRANSFERS or row['transaction_type']!=out['transaction_type']
                    or row['timestamp']!=out['timestamp'] for row in legs)
                    or any(row['transfer_group_id']!=key and row['fee_of_transaction_id']!=out['id'] for row in records)):
                blocked+=1
                continue
        linked=account_merge.related(c,records,limited=account_cleanup.limited)
        if linked['rows'] or any(linked['links'].values()) or {row['id'] for row in linked['trash']}!=ids:
            blocked+=1
            continue
        if len(ready)==20 or sum(len(rows) for _,_,rows in ready)+len(pieces)>500:
            deferred+=1
            continue
        ready.append((kind,key,pieces))
    return ready,blocked,deferred


def apply(c,plan,*,org,stamp):
    from .record_extras import purge
    ids=[]
    for _,_,items in plan:
        for row,_ in items:
            key=row['id']
            c.execute('DELETE FROM transactions_trash WHERE id=?',(key,))
            purge(c,key)
            w._insert_history(c,key,action='purge',actor=org.actor,request_id=org.request_id,
                              before=None,after=None,changed=None,stamp=stamp)
            ids.append(key)
    return ids


def get(c,key,default):
    row=c.execute('SELECT value FROM meta WHERE key=?',(key,)).fetchone()
    return json.loads(row[0]) if row else default


def put(c,key,data,stamp):
    c.execute("""INSERT INTO meta(key,value,updated_at) VALUES(?,?,?)
                 ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
              (key,w._canonical_json(data),stamp))


def schedule(c):
    value=get(c,SCHEDULE_KEY,SCHEDULE_DEFAULT)
    return {**value,'revision':a.digest(value),'last':get(c,LAST_KEY,None)}


def save_schedule(c,body,*,now,origin,check_enabled):
    if (type(body) is not dict or set(body)!={'enabled','hour','confirmation','expected_revision','idempotency_key'}
            or not isinstance(body['idempotency_key'],str) or not KEY.fullmatch(body['idempotency_key'])
            or type(body['enabled']) is not bool or type(body['hour']) is not int or not 0<=body['hour']<=23
            or body['confirmation']!=(CONFIRM if body['enabled'] else '')):
        w._invalid('schedule','請核對排程時間，啟用前須輸入完整確認文字')
    key='trash-schedule:'+body['idempotency_key']
    stamp=w._stamp_now(now);org=w._origin({'origin':origin})
    w._begin(c)
    try:
        check_enabled()
        previous=c.execute('SELECT payload_json FROM raw_events WHERE idempotency_key=?',(key,)).fetchone()
        if previous:
            if json.loads(previous[0])['request']!=body:raise w._conflict(key)
            check_enabled();c.commit();return {'status':'duplicate'}
        planning.check_rev(body['expected_revision'],schedule(c)['revision'])
        put(c,SCHEDULE_KEY,{field:body[field] for field in SCHEDULE_DEFAULT},stamp)
        w._insert_raw_event(c,key=key,event_type='finance_trash_schedule',source=org.source,stamp=stamp,
                            payload={'request':body,'actor':org.actor,'request_id':org.request_id})
        check_enabled();c.commit()
        return {'status':'updated'}
    except BaseException:
        w._rollback(c);raise


def due(state,now):
    run=state['last']
    return state['enabled'] and now.hour>=state['hour'] and (run is None or run['day']!=now.date().isoformat())


def run(c,now,check_enabled):
    stamp=w._stamp_now(now)
    day=now.date().isoformat()
    org=w._origin({'origin':{'source':'web','client':'wealth-dashboard','actor':'web:trash-schedule','request_id':'trash-'+day}})
    w._begin(c)
    try:
        check_enabled()
        if not due(schedule(c),now):
            c.rollback();return None
        meta=w._metadata(c)
        w._refuse_if_unsupported(c,meta,request_id=org.request_id)
        plan,blocked,deferred=groups(c,now)
        ids=apply(c,plan,org=org,stamp=stamp)
        result={'day':day,'at':stamp,'groups':len(plan),'rows':len(ids),'blocked':blocked,'deferred':deferred}
        put(c,LAST_KEY,result,stamp)
        w._insert_raw_event(c,key='trash-schedule-run:'+day,event_type='finance_trash_schedule',source=org.source,stamp=stamp,
                            payload={**result,'ids':ids,'actor':org.actor,'request_id':org.request_id})
        w._refuse_if_unsupported(c,meta,request_id=org.request_id)
        check_enabled();c.commit();return result
    except BaseException:
        w._rollback(c);raise


def tick(store,gate,now):
    if not gate.enabled():return
    with store.reading() as c:
        if not due(schedule(c),now):return
    with gate.admit() as enabled,closing(store._open(write=True)) as c:
        store._verify_schema(c)
        return run(c,now,enabled)
