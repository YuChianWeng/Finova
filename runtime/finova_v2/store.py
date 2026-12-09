"""Exact-schema v2 Store using the original inode/WAL opener and owner gate."""
from contextlib import closing
from datetime import datetime
import re
import sqlite3
import uuid

from finance_core.errors import WriteError
from finova_bridge.web_transaction import create,resolve_expense
from ledger_api.integrity import audit
from ledger_api.meta import load_metadata
from finova_v1.errors import ApiError
from finova_v1.store import Store as V1Store,TAIPEI,schema_signature,unavailable
from .projection import view
from .schema_pin import SCHEMA_SHA256


PREVIEW_OPERATIONS = {
    ('accounts','opening/preview'), ('accounts','reconcile/preview'),
    ('account-tools','opening-batch/preview'), ('account-tools','accounts/impact'),
    ('account-cleanup','preview'), ('bulk-edit','preview'),
    ('organization','preview'), ('cards','preview'), ('fx','preview'),
}


class Store(V1Store):
    @staticmethod
    def _verify_schema(c):
        if (schema_signature(c)!=SCHEMA_SHA256 or
                [tuple(r) for r in c.execute("SELECT value FROM meta WHERE key='schema_version'")]!=[('2',)]):
            raise ValueError('unexpected v2 schema')
        if not audit(c).ok:
            raise ValueError('unsupported v2 data')

    @staticmethod
    def _origin(actor):
        return {'source':'web','client':'wealth-dashboard','actor':actor,'request_id':str(uuid.uuid4())}

    def create(self,parsed,check_enabled,authorized,*,actor='web:owner'):
        origin=self._origin(actor)
        check_enabled()
        try:
            with closing(self._open(write=True)) as c:
                self._verify_schema(c)
                result=create(c,parsed,now=datetime.now(TAIPEI),request_id=origin['request_id'],
                              check_enabled=check_enabled,authorized=authorized,origin=origin)
        except WriteError as error:
            if error.code=='INVARIANT_VIOLATION':
                raise ApiError('VALIDATION_ERROR','帳本資料不符合記帳條件，請保留草稿',details=error.details) from None
            raise ApiError(error.code,error.message,details=error.details,current=error.current) from None
        # Match the old ACK discipline: re-open and prove the committed result.
        # A post-commit read failure is uncertainty; the queue retains its key.
        try:
            with self.reading() as c:
                from finova_bridge.legacy_expense import _replay
                parsed=resolve_expense(c,parsed)
                kind,expense=parsed
                committed=_replay(c,expense,expense.key.removeprefix('finova:'),kind,getattr(parsed,'tags',()),getattr(parsed,'project',None))
                if committed is None or committed.ids!=result.ids: raise ValueError('unproved commit')
                row=c.execute('SELECT * FROM transactions WHERE id=?',(result.ids[0],)).fetchone()
                item=view(row,(c,load_metadata(c)))
        except (ValueError,WriteError,ApiError,sqlite3.Error):
            raise unavailable() from None
        return {'status':result.status,'transaction':item}

    def mutate(self,matched,payload,check_enabled,authorized,*,actor='web:owner'):
        if matched[1] in ('transfer','metadata','accounts','templates','account-tools','account-cleanup','bulk-edit','organization','cards','fx','planning','record-extras','obligations','notification-drafts'):
            return self.operation(matched,payload,check_enabled,authorized,actor=actor)
        from finova_bridge.lifecycle import mutate
        action,tx_id=matched[1:]
        origin=self._origin(actor)
        check_enabled()
        try:
            with closing(self._open(write=True)) as c:
                self._verify_schema(c)
                result=mutate(c,action,tx_id,payload,now=datetime.now(TAIPEI),
                              request_id=origin['request_id'],check_enabled=check_enabled,authorized=authorized,origin=origin)
        except WriteError as error:
            raise ApiError(error.api_code,error.message,details=error.details) from None
        # The response is an acknowledgement; the UI must re-read the record/list.
        return {'action':action,'ids':list(result.ids),
                'version':getattr(result,'version',None)}

    def preview(self,matched,data):
        _, group, action = matched
        with self.reading() as connection:
            now = datetime.now(TAIPEI)
            if group == 'accounts':
                from finance_core.accounts_write import preview as balance
                from finova_bridge.account_state import ensure_visible
                if isinstance(data,dict):ensure_visible(connection,data.get('id'))
                return balance(connection, action.split('/')[0], data, now=now)
            if group == 'account-tools':
                from finova_bridge import account_tools
                if action == 'accounts/impact':
                    return account_tools.impact(connection, data)
                return account_tools.batch_preview(connection, data, now=now)
            if group == 'account-cleanup':
                from finova_bridge.account_cleanup import preview as cleanup
                return cleanup(connection, data, now=now)
            if group == 'bulk-edit':
                from finova_bridge.bulk_edit import prepare
                return prepare(connection, data, now=now)[0]
            if group == 'organization':
                from finova_bridge.organization import prepare
                return prepare(connection, data, now)[0]
            if group == 'cards':
                from finova_bridge.card_statements import preview as card_preview
                return card_preview(connection, data, now)
            from finova_bridge.web_transfer import parse, prepare
            transfer, quote = prepare(connection, parse(data))
            if transfer['currency_out'] == transfer['currency_in']:
                raise ApiError('VALIDATION_ERROR','請選擇不同幣別的兩個帳戶')
            return quote

    def operation(self,matched,payload,check_enabled,authorized,*,actor='web:owner'):
        from finova_bridge.web_transfer import create as transfer
        from finance_core.metadata_write import mutate as metadata
        check_enabled()
        try:
            if matched[1:] in PREVIEW_OPERATIONS:
                with authorized():
                    check_enabled()
                    plan=self.preview(matched,payload)
                    check_enabled()
                    return plan
            with closing(self._open(write=True)) as c:
                self._verify_schema(c)
                now=datetime.now(TAIPEI)
                origin=self._origin(actor)
                if matched[1] in ('record-extras','obligations'):
                    from finova_bridge import record_extras,obligations
                    module=record_extras if matched[1]=='record-extras' else obligations
                    with authorized():
                        return module.update(c,matched[2],payload,now=now,origin=origin,check_enabled=check_enabled)
                if matched[1]=='notification-drafts':
                    from finova_bridge.notification_drafts import dismiss
                    with authorized():
                        return dismiss(c,payload,now=now,check_enabled=check_enabled)
                if matched[1]=='planning':
                    from finova_bridge.planning import mutate
                    with authorized():
                        return mutate(c,matched[2],payload,now=now,origin=origin,check_enabled=check_enabled)
                if matched[1]=='cards':
                    from finova_bridge import card_book,card_statements
                    with authorized():
                        check_enabled()
                        if matched[2]=='refund':return card_book.refund(c,payload,now=now,origin=origin,check_enabled=check_enabled)
                        return card_statements.change(c,matched[2],payload,now=now,origin=origin,check_enabled=check_enabled)
                if matched[1]=='organization':
                    from finova_bridge.organization import mutate
                    with authorized():
                        check_enabled()
                        if matched[2]=='schedule':
                            from finova_bridge.trash_maintenance import save_schedule
                            return save_schedule(c,payload,now=now,origin=origin,check_enabled=check_enabled)
                        return mutate(c,payload,now=now,origin=origin,check_enabled=check_enabled)
                if matched[1]=='bulk-edit':
                    from finova_bridge.bulk_edit import mutate
                    with authorized():
                        check_enabled()
                        return mutate(c,payload,now=now,origin=origin,check_enabled=check_enabled)
                if matched[1]=='account-cleanup':
                    from finova_bridge.account_cleanup import mutate
                    with authorized():
                        check_enabled()
                        return mutate(c,payload,now=now,origin=origin,check_enabled=check_enabled)
                if matched[1]=='account-tools':
                    from finova_bridge.account_tools import confirm_batch
                    with authorized():
                        check_enabled()
                        return confirm_batch(c,payload,now=now,origin=origin,check_enabled=check_enabled)
                if matched[1]=='templates':
                    from finova_bridge.templates import mutate as templates
                    with authorized():
                        check_enabled()
                        return templates(c,matched[2],payload,now=now,origin=origin,check_enabled=check_enabled)
                if matched[1]=='accounts':
                    from finova_bridge.account_state import mutate as accounts
                    kind,action=matched[2].split('/')
                    with authorized():
                        check_enabled()
                        return accounts(c,action if kind=='accounts' else kind,payload,now=now,origin=origin,check_enabled=check_enabled)
                if matched[1] in ('transfer','fx'):
                    proof=None
                    if matched[1]=='fx':
                        if matched[2]=='account':
                            from finova_bridge.fx import create_account
                            with authorized():
                                return create_account(c,payload,now=now,origin=origin,check_enabled=check_enabled)
                        if (type(payload) is not dict or set(payload)!={'transfer','expected_preview'}
                                or not isinstance(payload['expected_preview'],str) or not re.fullmatch('[a-f0-9]{64}',payload['expected_preview'])):
                            raise ApiError('VALIDATION_ERROR','請先預覽跨幣別轉帳')
                        proof,payload=payload['expected_preview'],payload['transfer']
                    result=transfer(c,payload,now=now,request_id=origin['request_id'],check_enabled=check_enabled,authorized=authorized,proof=proof,origin=origin)
                    # Read proof of all committed legs; uncertain ACK keeps the key.
                    with self.reading() as r:
                        items=[view(r.execute('SELECT * FROM transactions WHERE id=?',(i,)).fetchone(),(r,load_metadata(r))) for i in result.ids[:2]]
                    return {'status':result.status,'legs':items,'fee_id':result.ids[2] if len(result.ids)==3 else None}
                kind,action=matched[2:]
                with authorized():
                    check_enabled()
                    if kind=='categories' and action=='structure':
                        from finova_bridge.category_structure import change
                        return change(c,payload,now=now,origin=origin,check_enabled=check_enabled)
                    return metadata(c,kind,action,payload,now=now,origin=origin,check_enabled=check_enabled)
        except WriteError as error:
            raise ApiError(error.api_code,error.message,details=error.details) from None
