"""Local CLI, MCP and iPhone requests exercise the same schema-2 consumer boundary."""
from base64 import b64encode
from contextlib import closing, contextmanager
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import plistlib

import pytest

from backend.tests.test_legacy_bridge import templates
from backend.tests.test_owner_v2 import ledger
from finova_v1.gate import write_off
from finova_v2.consumers import dispatch, listen
from ledger_api.integrity import audit
from finance_core.errors import WriteError

ROOT = Path(__file__).resolve().parents[2]


class Gate:
    enabled = True

    def check(self):
        if not self.enabled:
            raise write_off()

    @contextmanager
    def admit(self):
        self.check()
        yield self.check


def request(channel='cli', action='record', **overrides):
    return {'channel':channel, 'action':action,
            'data':{'idempotency_key':'entry:fixture', 'amount':'12.34', 'account':'Wallet',
                    'category':'food', 'merchant':'合成收支', 'timestamp':'2026-11-15T00:30:00+08:00',
                    **overrides}}


def test_core_minor_origin_history_and_same_key_across_entries(ledger):
    gate = Gate()
    first = dispatch(ledger, gate, request('mcp'))
    assert first['status']=='created'
    repeated = dispatch(ledger, gate, request('iphone'))
    assert repeated['status']=='duplicate' and repeated['transaction_id']==first['transaction_id']
    with pytest.raises(WriteError) as error:
        dispatch(ledger, gate, request('cli', amount='12.35'))
    assert error.value.code=='IDEMPOTENCY_CONFLICT'
    with ledger.reading() as connection:
        assert tuple(connection.execute('SELECT amount_minor,source,version FROM transactions').fetchone())==(1234,'mcp-8765',1)
        assert connection.execute('SELECT COUNT(*) FROM transaction_history').fetchone()[0]==1
        assert audit(connection).ok
    separate = dispatch(ledger, gate, request('iphone', idempotency_key='entry:next-shortcut-run'))
    assert separate['status'] == 'created' and separate['transaction_id'] != first['transaction_id']


def test_dry_run_and_report_use_private_socket_even_when_writes_are_off(ledger):
    gate = Gate()
    gate.enabled = False
    spec = spec_from_file_location('finova_consumer_client', ROOT/'integrations/consumer-entries/finova_consumer_client.py')
    client = module_from_spec(spec)
    spec.loader.exec_module(client)
    with TemporaryDirectory(prefix='finova-sock-') as temporary:
        path = Path(temporary) / 'ledger.sock'
        with listen(path, ledger, gate):
            assert client.call('preview','cli',request()['data'],path=str(path))['status']=='dry_run'
            assert client.call('record','cli',request()['data'],path=str(path))['code']=='METHOD_NOT_ALLOWED'
            gate.enabled = True
            assert client.call('record','iphone',request()['data'],path=str(path))['status']=='created'
            data = client.call('report','mcp',{'from':'2026-11-01','to':'2026-11-30','currency':'TWD'},path=str(path))
            assert data['kpi']['expense']['TWD']=='12.34'
        assert not path.exists()


def test_transfer_is_atomic_and_special_entries_use_minor_units(ledger):
    gate = Gate()
    answer = dispatch(ledger,gate,request(type='transfer',to_account='Bank'))
    assert len(answer['ids']) == 2
    assert dispatch(ledger,gate,request(type='transfer',to_account='Bank'))['status']=='duplicate'
    assert dispatch(ledger,gate,request(type='adjustment',idempotency_key='entry:adjustment'))['status']=='created'
    with ledger.reading() as connection:
        assert [r[0] for r in connection.execute('SELECT signed_amount_minor FROM transactions ORDER BY id')]==[-1234,1234,-1234]
        assert audit(connection).ok


def test_intake_preserves_exact_input_and_rejects_implicit_balances():
    import sys
    folder = ROOT/'integrations/consumer-entries'
    sys.path.insert(0,str(folder))
    try:
        spec = spec_from_file_location('consumer_intake',folder/'finance_intake_server.py')
        server = module_from_spec(spec)
        spec.loader.exec_module(server)
    finally:
        sys.path.remove(str(folder))
    operation, body = server.translate({'transaction_type':'收入','amount':'25.030','currency':'USD',
                                        'idempotency_key':'entry:iphone','dry_run':True})
    assert (operation,body['type'],body['amount'])==('preview','income','25.030')
    secret=b'fixture-secret-for-the-intake-proof'
    encoded=b64encode(json.dumps({'amount':'12.34','idempotency_key':'entry:iphone'}).encode()).decode()
    proof=sha256(encoded.encode()+b'.'+secret).hexdigest()
    packet={'envelope':encoded,'proof':proof}
    assert server.authenticate(packet,secret)['amount']=='12.34'
    assert server.authenticate({**packet,'envelope':encoded+'A'},secret) is None
    assert server.authenticate(packet,b'incorrect-key') is None
    with pytest.raises(ValueError):
        server.translate({'event_type':'finance_balance_snapshot'})
    with pytest.raises(ValueError):
        server.translate({'amount':'12.34'})


def test_loan_write_and_retry_update_the_loan_once(ledger):
    gate = Gate()
    with ledger._open(write=True) as connection:
        connection.execute('''INSERT INTO loans(loan_key,display_name,linked_account_key,principal_original,
                              principal_current,annual_interest_rate,created_at,updated_at)
                              VALUES('FixtureLoan','合成貸款','Bank',100,100,0,'2026-11-01','2026-11-01')''')
    packet = request('iphone', type='loan_principal_repayment', loan_key='FixtureLoan')
    assert dispatch(ledger,gate,packet)['status']=='created'
    assert dispatch(ledger,gate,packet)['status']=='duplicate'
    with ledger.reading() as connection:
        assert connection.execute('SELECT principal_current FROM loans').fetchone()[0]==87.66
        assert connection.execute('SELECT COUNT(*) FROM loan_payments').fetchone()[0]==1
        assert audit(connection).ok


def test_shortcut_catalog_filters_accounts_and_categories_by_transaction_kind(ledger):
    spec = spec_from_file_location('shortcut_catalog', ROOT/'integrations/consumer-entries/shortcut_catalog.py')
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    with closing(ledger._open(write=True)) as connection:
        connection.execute("UPDATE accounts SET account_group='credit_card',is_debt=1 WHERE account_key='Second'")
        connection.execute("UPDATE accounts SET account_group='bank' WHERE account_key='Foreign'")
        connection.execute("UPDATE categories SET is_hidden=1 WHERE category_key='other'")
        connection.execute("""INSERT INTO categories(category_key,display_name,parent_category,kind,created_at,updated_at)
                              VALUES('food.lunch','Lunch','food','expense','2026-11-01','2026-11-01')""")
    menu = module.read_shortcut_catalog(ledger)
    expense, income = menu['支出'], menu['收入']
    assert expense['帳戶資料']['Second（TWD）'] == {'帳戶代碼':'Second','幣別':'TWD'}
    assert 'Second（TWD）' not in income['帳戶選項']
    assert income['帳戶資料']['Foreign（USD）'] == {'帳戶代碼':'Foreign','幣別':'USD'}
    assert expense['分類資料']['food › Lunch'] == 'food.lunch'
    options = expense['分類選項']
    assert options.index('food') + 1 == options.index('food › Lunch')
    assert 'other' not in expense['分類資料'].values()
    assert income['分類資料'] == {'income':'income'}


def test_shortcut_uses_native_actions_without_amount_or_retry_menus():
    spec = spec_from_file_location('build_shortcut', ROOT/'integrations/iphone/build-shortcut.py')
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    workflow = plistlib.loads(plistlib.dumps(module.build(), fmt=plistlib.FMT_BINARY))
    actions = workflow['WFWorkflowActions']
    identifiers = [action['WFWorkflowActionIdentifier'].removeprefix('is.workflow.actions.') for action in actions]
    assert identifiers.count('choosefromlist') == 3
    assert identifiers.count('number.random') == 6
    assert not {'randomnumber', 'choosefrommenu', 'getclipboard', 'setclipboard'}.intersection(identifiers)
    prompts = [a['WFWorkflowActionParameters']['WFInputType'] for a in actions
               if a['WFWorkflowActionIdentifier'] == 'is.workflow.actions.ask']
    assert prompts == ['Number', 'Text', 'Text']
