from contextlib import nullcontext

import pytest

from finova_v1.errors import ApiError
from finova_v2.compat_runtime import LegacyProjection
from finova_v2.projection import Projection
from backend.tests.test_owner_v2 import ledger,create
from backend.tests.test_legacy_bridge import templates,payload,frozen


def test_cash_only_fallback_keeps_new_income_and_preserves_its_queued_key(ledger):
    income=create(ledger,type='income',category_key='income',account_key='Bank')
    before=None
    with ledger.reading() as c: before=frozen(c)
    with pytest.raises(ApiError) as error:
        LegacyProjection.parse(payload(type='income',category_key='income',account_key='Bank'))
    assert error.value.status==405
    with ledger.reading() as c:
        assert frozen(c)==before
        assert Projection.detail(c,income['transaction']['id'])['type']=='income'
        assert LegacyProjection.recent(c)['rows']==[]
        assert c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]=='2'
    # After forward recovery the exact same request proves the original commit.
    assert create(ledger,type='income',category_key='income',account_key='Bank')['status']=='duplicate'
