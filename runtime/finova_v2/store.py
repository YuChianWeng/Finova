"""Exact-schema v2 Store using the original inode/WAL opener and owner gate."""
from contextlib import closing
from datetime import datetime
import sqlite3
import uuid

from finance_core.errors import WriteError
from finova_bridge.web_transaction import create
from ledger_api.integrity import audit
from ledger_api.meta import load_metadata
from finova_v1.errors import ApiError
from finova_v1.store import Store as V1Store,TAIPEI,schema_signature,unavailable
from .projection import view
from .schema_pin import SCHEMA_SHA256


class Store(V1Store):
    @staticmethod
    def _verify_schema(c):
        if (schema_signature(c)!=SCHEMA_SHA256 or
                [tuple(r) for r in c.execute("SELECT value FROM meta WHERE key='schema_version'")]!=[('2',)]):
            raise ValueError('unexpected v2 schema')
        if not audit(c).ok:
            raise ValueError('unsupported v2 data')

    def create(self,parsed,check_enabled,authorized):
        check_enabled()
        try:
            with closing(self._open(write=True)) as c:
                self._verify_schema(c)
                result=create(c,parsed,now=datetime.now(TAIPEI),request_id=str(uuid.uuid4()),
                              check_enabled=check_enabled,authorized=authorized)
        except WriteError as error:
            if error.code=='INVARIANT_VIOLATION':
                raise ApiError('VALIDATION_ERROR','帳本資料不符合記帳條件，請保留草稿',details=error.details) from None
            raise ApiError(error.code,error.message,details=error.details,current=error.current) from None
        # Match the old ACK discipline: re-open and prove the committed result.
        # A post-commit read failure is uncertainty; the queue retains its key.
        try:
            with self.reading() as c:
                from finova_bridge.legacy_expense import _replay
                kind,expense=parsed
                committed=_replay(c,expense,expense.key.removeprefix('finova:'),kind,getattr(parsed,'tags',()))
                if committed is None or committed.ids!=result.ids: raise ValueError('unproved commit')
                row=c.execute('SELECT * FROM transactions WHERE id=?',(result.ids[0],)).fetchone()
                item=view(row,(c,load_metadata(c)))
        except (ValueError,WriteError,ApiError,sqlite3.Error):
            raise unavailable() from None
        return {'status':result.status,'transaction':item}

    def mutate(self,matched,payload,check_enabled,authorized):
        if matched[1] in ('transfer','metadata','accounts','templates','account-tools','account-cleanup','bulk-edit'):
            return self.operation(matched,payload,check_enabled,authorized)
        from finova_bridge.lifecycle import mutate
        action,tx_id=matched[1:]
        check_enabled()
        try:
            with closing(self._open(write=True)) as c:
                self._verify_schema(c)
                result=mutate(c,action,tx_id,payload,now=datetime.now(TAIPEI),
                              request_id=str(uuid.uuid4()),check_enabled=check_enabled,authorized=authorized)
        except WriteError as error:
            raise ApiError(error.api_code,error.message,details=error.details) from None
        # The response is an acknowledgement; the UI must re-read the record/list.
        return {'action':action,'ids':list(result.ids),
                'version':getattr(result,'version',None)}

    def operation(self,matched,payload,check_enabled,authorized):
        from finova_bridge.web_transfer import create as transfer
        from finance_core.metadata_write import mutate as metadata
        check_enabled()
        try:
            with closing(self._open(write=True)) as c:
                self._verify_schema(c)
                now=datetime.now(TAIPEI);request_id=str(uuid.uuid4())
                if matched[1]=='bulk-edit':
                    from finova_bridge.bulk_edit import prepare,mutate
                    with authorized():
                        check_enabled()
                        if matched[2]=='preview':
                            with self.reading() as r:result,_=prepare(r,payload)
                            check_enabled();return result
                        return mutate(c,payload,now=now,origin={'source':'web','client':'wealth-dashboard','actor':'web:owner','request_id':request_id},check_enabled=check_enabled)
                if matched[1]=='account-cleanup':
                    from finova_bridge.account_cleanup import preview,mutate
                    with authorized():
                        check_enabled()
                        if matched[2]=='preview':
                            with self.reading() as r:result=preview(r,payload,now=now)
                            check_enabled();return result
                        return mutate(c,payload,now=now,origin={'source':'web','client':'wealth-dashboard','actor':'web:owner','request_id':request_id},check_enabled=check_enabled)
                if matched[1]=='account-tools':
                    from finova_bridge.account_tools import batch_preview,confirm_batch,impact
                    with authorized():
                        check_enabled()
                        if matched[2]!='opening-batch/confirm':
                            with self.reading() as r:
                                result=impact(r,payload) if matched[2]=='accounts/impact' else batch_preview(r,payload,now=now)
                            check_enabled();return result
                        return confirm_batch(c,payload,now=now,origin={'source':'web','client':'wealth-dashboard','actor':'web:owner','request_id':request_id},check_enabled=check_enabled)
                if matched[1]=='templates':
                    from finova_bridge.templates import mutate as templates
                    with authorized():
                        check_enabled()
                        return templates(c,matched[2],payload,now=now,origin={'source':'web','client':'wealth-dashboard','actor':'web:owner','request_id':request_id},check_enabled=check_enabled)
                if matched[1]=='accounts':
                    from finance_core.accounts_write import preview
                    from finova_bridge.account_state import mutate as accounts,ensure_visible
                    kind,action=matched[2].split('/')
                    with authorized():
                        check_enabled()
                        if action=='preview':
                            with self.reading() as r:
                                if isinstance(payload,dict):ensure_visible(r,payload.get('id'))
                                result=preview(r,kind,payload,now=now)
                            check_enabled();return result
                        return accounts(c,action if kind=='accounts' else kind,payload,now=now,origin={'source':'web','client':'wealth-dashboard','actor':'web:owner','request_id':request_id},check_enabled=check_enabled)
                if matched[1]=='transfer':
                    result=transfer(c,payload,now=now,request_id=request_id,check_enabled=check_enabled,authorized=authorized)
                    # Read proof of all committed legs; uncertain ACK keeps the key.
                    with self.reading() as r:
                        items=[view(r.execute('SELECT * FROM transactions WHERE id=?',(i,)).fetchone(),(r,load_metadata(r))) for i in result.ids[:2]]
                    return {'status':result.status,'legs':items,'fee_id':result.ids[2] if len(result.ids)==3 else None}
                kind,action=matched[2:]
                with authorized():
                    check_enabled()
                    return metadata(c,kind,action,payload,now=now,origin={'source':'web','client':'wealth-dashboard','actor':'web:owner','request_id':request_id},check_enabled=check_enabled)
        except WriteError as error:
            raise ApiError(error.api_code,error.message,details=error.details) from None
