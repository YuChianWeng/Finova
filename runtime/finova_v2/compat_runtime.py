"""Cash-only compatible fallback on schema 2; never downgrades ledger data."""
from finova_v1.errors import ApiError
from finova_v1.http import V1Projection
from finova_v1.store import expense_from
from .runtime import prepare,require_runtime,StartupError
from .runtime import serve as serve_v2


class LegacyProjection(V1Projection):
    @staticmethod
    def parse(payload):
        if payload.get('type')!='expense' or payload.get('currency')!='TWD' or payload.get('tag_ids') not in (None,[]) or payload.get('project_id') is not None:
            # A new-version offline draft must stay retryable during fallback.
            raise ApiError('METHOD_NOT_ALLOWED','相容模式暫停此類紀錄同步，原草稿保留',status=405)
        return 'expense',expense_from(payload)


def serve(prepared,flags,emit):
    return serve_v2(prepared,flags,emit,projection=LegacyProjection())
