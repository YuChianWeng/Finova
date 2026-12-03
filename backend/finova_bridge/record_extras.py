"""Optional receipt information, with attachment access scoped to a live transaction."""
import base64
import binascii
import json
import re

from finance_core import accounts_write as a,write as w
from finance_core.errors import WriteError
from finance_core.metadata_write import KEY
from finova_v1.store import SAFE_ID_MAX,visible_text
from ledger_api.money import format_minor

from .lifecycle import subject
from .planning import as_minor,exponent

PREFIX='finova.record-extras.v1:'
PHOTO_PREFIX='finova.receipt-photo.v1:'
MAX_BYTES=60*1024
MAX_PHOTOS=4
EMPTY={'store':None,'invoice':None,'invoice_code':None,'reward':None,'photos':[]}


def load(c,key):
    row=c.execute('SELECT value FROM meta WHERE key=?',(key,)).fetchone()
    return json.loads(row[0]) if row else None


def save(c,key,value,stamp):
    c.execute("""INSERT INTO meta(key,value,updated_at) VALUES(?,?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
              (key,w._canonical_json(value),stamp))


def writable(c,tx_id):
    row=subject(c,tx_id)
    if row['transaction_type'] not in ('income','expense') or row['fee_of_transaction_id'] is not None:
        w._invalid('transaction','只有一般收支可附加收據及記帳資訊')
    return row


def snapshot(c,tx_id):
    row=writable(c,tx_id)
    data=load(c,PREFIX+str(tx_id)) or dict(EMPTY)
    return {**data,'id':tx_id,'currency':row['currency'],'revision':a.digest({'data':data,'version':row['version']})}


def photo(c,tx_id,file_id):
    data=snapshot(c,tx_id)
    if not isinstance(file_id,str) or not any(item['id']==file_id for item in data['photos']):
        raise WriteError('NOT_FOUND','找不到這張收據')
    encoded=load(c,PHOTO_PREFIX+str(tx_id)+':'+file_id)
    if encoded is None:raise WriteError('NOT_FOUND','找不到這張收據')
    return {'id':file_id,'type':'image/jpeg','data':encoded}


def optional_text(value,field,length):
    if value is None:return None
    if not visible_text(value,length):w._invalid(field,'欄位內容超過上限')
    return value.strip() or None


def purge(c,tx_id):
    key=PREFIX+str(tx_id)
    start=PHOTO_PREFIX+str(tx_id)+':'
    c.execute('DELETE FROM meta WHERE key=? OR substr(key,1,?)=?',(key,len(start),start))


def update(c,action,body,*,now,origin,check_enabled):
    common={'id','expected_revision','idempotency_key'}
    fields={'edit':{'store','invoice','invoice_code','reward'},'attachment':{'label','data'},'remove-attachment':{'photo'}}
    if (type(body) is not dict or action not in fields or set(body)!=common|fields[action]
            or type(body['id']) is not int or not 0<body['id']<=SAFE_ID_MAX
            or not isinstance(body['idempotency_key'],str) or not KEY.fullmatch(body['idempotency_key'])
            or not isinstance(body['expected_revision'],str) or not re.fullmatch('[a-f0-9]{64}',body['expected_revision'])):
        w._invalid('record','請重新讀取記帳資訊後再儲存')
    if action=='attachment':
        try:
            encoded=body['data']
            if not isinstance(encoded,str) or len(encoded)>(MAX_BYTES*4+2)//3+2:raise ValueError()
            raw=base64.b64decode(encoded,validate=True)
            if len(raw)>MAX_BYTES or not (raw.startswith(b'\xff\xd8\xff') and raw.endswith(b'\xff\xd9')):raise ValueError()
        except (ValueError,binascii.Error):
            w._invalid('data','請選擇 60 KiB 以內的 JPEG 收據')
    tx_id=body['id']
    stamp=w._stamp_now(now)
    org=w._origin({'origin':origin})
    event='record-extras:'+body['idempotency_key']
    fingerprint=a.digest({'action':action,'body':body})
    key=PREFIX+str(tx_id)
    w._begin(c)
    try:
        check_enabled()
        prior=c.execute('SELECT payload_json FROM raw_events WHERE idempotency_key=?',(event,)).fetchone()
        if prior:
            if json.loads(prior[0])['fingerprint']!=fingerprint:raise w._conflict(event)
            check_enabled();c.commit()
            return {'status':'duplicate','id':tx_id}
        live=snapshot(c,tx_id)
        if live['revision']!=body['expected_revision']:
            raise WriteError('VERSION_CONFLICT','記帳資訊已變更，請重新讀取')
        before={field:live[field] for field in EMPTY}
        after=dict(before)
        if action=='edit':
            invoice=optional_text(body['invoice'],'invoice',12)
            invoice=invoice.upper() if invoice else None
            if invoice and not re.fullmatch('[A-Z]{2}-?[0-9]{8}',invoice):
                w._invalid('invoice','發票號碼須為兩碼英文及八碼數字')
            code=optional_text(body['invoice_code'],'invoice_code',4)
            if code and (not invoice or not re.fullmatch('[0-9]{4}',code)):
                w._invalid('invoice_code','請輸入發票號碼及四碼隨機碼')
            precision=exponent(c,live['currency'])
            reward=None if body['reward'] is None else format_minor(as_minor(body['reward'],precision),precision)
            after.update(store=optional_text(body['store'],'store',120),invoice=invoice,invoice_code=code,reward=reward)
        else:
            file_id=body['idempotency_key'][4:] if action=='attachment' else body['photo']
            file_key=PHOTO_PREFIX+str(tx_id)+':'+str(file_id)
            if action=='attachment':
                if len(before['photos'])>=MAX_PHOTOS:w._invalid('data','一筆紀錄最多四張收據')
                save(c,file_key,base64.b64encode(raw).decode('ascii'),stamp)
                after['photos']=[*before['photos'],{'id':file_id,'label':optional_text(body['label'],'label',120) or '收據照片','bytes':len(raw)}]
            else:
                after['photos']=[item for item in before['photos'] if item['id']!=file_id]
                if after['photos']==before['photos']:w._invalid('photo','找不到這張收據')
                c.execute('DELETE FROM meta WHERE key=?',(file_key,))
        save(c,key,after,stamp)
        w._insert_raw_event(c,key=event,event_type='finance_record_extras',source=org.source,stamp=stamp,
                            payload={'fingerprint':fingerprint,'action':action,'id':tx_id,'actor':org.actor,
                                     'request_id':org.request_id,'before':before,'after':after})
        check_enabled();c.commit()
        return {'status':'updated','id':tx_id}
    except BaseException:
        w._rollback(c)
        raise
