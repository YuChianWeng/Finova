"""Core write operations for the P2 write surface (no HTTP, no transport).

Contract: ``projects/finance-redesign/TECH-SPEC-APPENDIX-C-P2-SANDBOX.md``
§7.2 (the two create operations), §7.3 (transaction semantics), §8 (the shared
I1-I6 invariants) and §9 (timestamps and provenance), together with
``TECH-SPEC.md`` §5.2 (sign rules), §5.3 (operations) and §5.4 (resolution).

Every rule below is a contract requirement, not a preference:

One operation, one transaction (§7.3.1)
    ``BEGIN IMMEDIATE`` with ``foreign_keys=ON`` and ``busy_timeout=5000``;
    ``raw_events``, ``transactions``, ``transaction_history`` and
    ``transaction_tags`` are written or rolled back together.  The connection
    must already be open (``finance_core.db.open_rw``); this module owns no
    file primitive and never opens, closes or replaces a database file.

Idempotency (§7.3.2)
    ``idempotency_key`` is mandatory.  The same key with the same *normalised
    semantics* returns the existing row(s) as ``duplicate`` without writing
    anything.  The same key with any different semantic field is
    ``IDEMPOTENCY_CONFLICT`` and nothing is overwritten.  The comparison is
    made against the row's current state (amounts resolved through the shared
    :func:`ledger_api.money.exact_minor`, tags sorted), so two spellings of the
    same amount are the same request.

Server-side time (§9.1, §9.2, §15.3 C14)
    The caller supplies ``occurred_at`` **with an explicit UTC offset**; a
    naive string or ``datetime`` is refused, never read as Taipei implicitly.
    ``timestamp``/``date``/``time`` are then derived from that instant in
    Asia/Taipei.  Every write timestamp -- ``transactions.created_at`` /
    ``updated_at``, ``raw_events.received_at`` and
    ``transaction_history.created_at`` -- comes from this request's single
    ``now()`` (Taipei, truncated to the second, literal ``+08:00``).  A caller
    may echo the derived ``date``/``time`` back (the web client's ``splitDT``
    does): C14 only refuses a value that **disagrees** with the instant, so a
    matching pair is accepted and ignored while a mismatch is
    ``VALIDATION_ERROR`` naming the field.  A payload that tries to supply a
    write timestamp, ``source``, ``client``, ``actor``, ``version`` or a
    transfer grouping field is still refused, never silently ignored (§9.2,
    §9.4).

Shared invariants (§8)
    I1-I6 are not re-implemented here.  :func:`ledger_api.integrity.audit`
    runs *inside* the write transaction twice: once before the candidate rows
    are inserted -- which refuses to add rows to a database already outside
    the supported range (§8.3.2) -- and once after, so a candidate that broke a
    rule is rolled back and ``INVARIANT_VIOLATION`` carries the rule id
    (§8.3.1).  Nothing is ever committed before it is audited (§8.3.4).

Money (this card)
    Amounts enter as ``str``/``Decimal``/``int`` (a ``float`` is refused) and
    leave as exact integer minor units in ``amount_minor`` /
    ``signed_amount_minor``.  The v1 ``amount``/``signed_amount`` columns are
    REAL, so the exact decimal is converted once, with no float arithmetic,
    and the post-insert I3 run proves inside the same transaction that the
    stored REAL still resolves to the stored minor value.

Provenance (§9.4)
    ``payload["origin"]`` carries the canonical ``source``/``client``/
    ``actor``/``request_id`` stamped by the transport.  A source outside the
    §9.4 table is refused, and a ``client`` that does not belong to its
    ``source`` is refused as well.

Lifecycle (§7.3.3-§7.3.7, §9.3)
    ``update_transaction`` is the optimistic lock: ``expected_version`` is
    mandatory, a mismatch is ``VERSION_CONFLICT`` carrying the latest row as
    ``current``, and a success bumps ``version`` and ``updated_at`` and writes
    one ``transaction_history`` row.  Both legs of a transfer move together --
    the same patch changes both rows, both versions go up by one, and a group
    that does not hold exactly two legs is refused rather than half-written.
    ``delete_transaction`` serialises the whole row (tags included) into
    ``transactions_trash.row_json`` under its original id, sets
    ``purge_after = deleted_at + 30 days`` and removes the row from
    ``transactions``; a transfer is trashed as a whole or not at all.
    ``restore_transaction`` puts the original id back with
    ``version = deleted version + 1`` and ``updated_at = now()``, and refuses
    with ``RESTORE_CONFLICT`` -- leaving the occupant untouched -- when the id
    or the ``idempotency_key`` has been reused.  ``bulk_update`` /
    ``bulk_delete`` accept at most 500 ids and run as one ``BEGIN IMMEDIATE``
    transaction: a single failing row rolls the whole block back.

Validation before the write transaction
    Every rule that can be decided from the request -- field allow-lists, ids,
    ``expected_version`` type, amount parsing, account/category/tag/project
    resolution -- is decided *before* ``BEGIN IMMEDIATE``, so a refused request
    never opens a write transaction.  The state-dependent checks (existence,
    version, restore occupancy) are repeated inside the transaction, where they
    are authoritative, because deciding them only outside would be racy.

Not in this card
    HTTP routing, listeners, transfer ``fee`` rows and the ``purge`` job.  A
    non-null ``fee`` is refused explicitly instead of being dropped silently,
    because dropping it would lose money.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Callable, Mapping, NoReturn, Sequence

from ledger_api.integrity import audit
from ledger_api.meta import AccountInfo, CategoryInfo, Metadata, load_metadata
from ledger_api.money import exact_minor
from ledger_api.timeutil import DateFormatError, TAIPEI, normalize_datetime, now_taipei

from . import errors

__all__ = [
    "BulkResult",
    "BULK_LIMIT",
    "CreateResult",
    "DeleteResult",
    "RestoreResult",
    "STATUS_CREATED",
    "STATUS_DUPLICATE",
    "TRASH_RETENTION_DAYS",
    "UpdateResult",
    "bulk_delete",
    "bulk_update",
    "create_transaction",
    "create_transfer",
    "delete_transaction",
    "restore_transaction",
    "update_transaction",
]

STATUS_CREATED = "created"
STATUS_DUPLICATE = "duplicate"

#: §5.1: the raw event / history action per write operation.
EVENT_TYPE_CREATE = "finance_transaction"
EVENT_TYPE_UPDATE = "finance_transaction_update"
EVENT_TYPE_DELETE = "finance_transaction_delete"
EVENT_TYPE_RESTORE = "finance_transaction_restore"
ACTION_CREATE = "create"
ACTION_UPDATE = "update"
ACTION_DELETE = "delete"
ACTION_RESTORE = "restore"

#: §7.3.4: how long a soft-deleted row stays restorable.
TRASH_RETENTION_DAYS = 30

#: §7.3.8 / §7.3.7: one bulk request touches at most this many rows.
BULK_LIMIT = 500

#: §7.3.7: the only fields a bulk update may patch.
BULK_PATCH_KEYS = frozenset(
    {"category_key", "account_key", "tag_ids_add", "tag_ids_remove", "project_id"}
)

#: §5.3 (``update_transaction``): the fields a single-leg PATCH may carry.
UPDATE_SINGLE_KEYS = frozenset(
    {
        "type",
        "amount",
        "currency",
        "account_key",
        "category_key",
        "occurred_at",
        "date",
        "time",
        "merchant",
        "note",
        "tag_ids",
        "project_id",
    }
)

#: §5.3: a transfer leg is patched in leg terms, never in row terms.
UPDATE_TRANSFER_KEYS = frozenset(
    {
        "amount_out",
        "amount_in",
        "fee_amount",
        "fee_category_key",
        "from_account_key",
        "to_account_key",
        "occurred_at",
        "date",
        "time",
        "note",
    }
)

#: The ``transactions`` columns in table order.  Explicit on purpose: the
#: record written into ``transactions_trash.row_json`` and the restore insert
#: must not depend on ``PRAGMA table_info`` ordering or on the row factory.
TRANSACTION_COLUMNS: tuple[str, ...] = (
    "id",
    "idempotency_key",
    "timestamp",
    "date",
    "time",
    "transaction_type",
    "account_key",
    "amount",
    "signed_amount",
    "currency",
    "category_key",
    "merchant",
    "note",
    "client",
    "source",
    "status",
    "data_quality",
    "raw_event_id",
    "legacy_md_path",
    "created_at",
    "updated_at",
    "amount_minor",
    "signed_amount_minor",
    "transfer_group_id",
    "transfer_leg",
    "project_id",
    "recurring_rule_id",
    "version",
    "fee_of_transaction_id",
)

#: The only columns whose stored type is REAL (``*_minor`` are INTEGER).
REAL_COLUMNS: tuple[str, ...] = ("amount", "signed_amount")

#: Columns an update/replace never rewrites (identity and first-write stamp).
IMMUTABLE_COLUMNS = frozenset({"id", "idempotency_key", "created_at"})

#: Every other column may move when an update changes it.
MUTABLE_COLUMNS: tuple[str, ...] = tuple(
    column for column in TRANSACTION_COLUMNS if column not in IMMUTABLE_COLUMNS
)

#: NOT NULL ``transactions`` columns that a trash record must still carry.
RESTORE_REQUIRED_COLUMNS = frozenset(
    {
        "id",
        "idempotency_key",
        "timestamp",
        "date",
        "time",
        "transaction_type",
        "account_key",
        "amount",
        "signed_amount",
        "currency",
        "source",
        "status",
        "data_quality",
        "created_at",
        "updated_at",
        "version",
    }
)

#: §9.4: a direct core call still records who wrote.  The transport passes its
#: own ``origin`` (``web``/``wealth-dashboard``/``web:<email>``) so the ledger
#: never has to guess.
CORE_ORIGIN = {
    "source": "core",
    "client": "finance-core",
    "actor": "core",
    "request_id": "core",
}

#: §7.3.8 input limits.
TEXT_LIMIT = 200
TAG_LIMIT = 10
AMOUNT_LIMIT = Decimal("1e10")

#: The frozen create contract only allows these two single-leg types (§4.1).
CREATE_TYPES = ("expense", "income")
#: §5.2 sign of ``signed_amount`` for each supported single-leg type.
SIGN_BY_TYPE = {"expense": -1, "income": 1}
#: §7.3.6: the two-leg types.
TRANSFER_TYPES = ("transfer", "credit_card_payment")

#: Fields only the server may decide.  A caller that supplies one is refused
#: (§9.2, §9.4) instead of being silently overridden.  ``date``/``time`` are
#: **not** listed: they are derived from ``occurred_at`` and a caller may echo
#: them back -- C14 only refuses a value that disagrees (see
#: :func:`_caller_date_time`).
RESERVED_KEYS = frozenset(
    {
        "created_at",
        "updated_at",
        "received_at",
        "version",
        "source",
        "client",
        "actor",
        "request_id",
        "status",
        "data_quality",
        "raw_event_id",
        "transfer_group_id",
        "transfer_leg",
    }
)

#: Fields no PATCH may ever carry: server-decided stamps and the immutable key.
PATCH_RESERVED_KEYS = RESERVED_KEYS | {
    "id",
    "idempotency_key",
    "expected_version",
    "fee",
}

#: §9.4 canonical write surfaces: source -> the one client allowed with it.
CANONICAL_ORIGINS: dict[str, frozenset[str]] = {
    "web": frozenset({"wealth-dashboard"}),
    "mcp-8765": frozenset({"deployment-personal-mcp"}),
    "mcp-8766": frozenset({"deployment-personal-mcp"}),
    "finance-add": frozenset({"finance-add"}),
    "n8n-iphone": frozenset({"n8n-finance-intake"}),
    "cron-tplus2": frozenset({"settle-trades"}),
    "cron-meal": frozenset({"weekly-meal-allowance"}),
}
#: One-off import surfaces name their own runner as the client (§9.4).
IMPORT_SOURCES = frozenset({"import-moze", "import-md", "import-loan"})

#: Columns read back for the idempotency comparison.  Listed explicitly so the
#: comparison never depends on the caller's row factory or column order.
_SEMANTIC_COLUMNS: tuple[str, ...] = (
    "id",
    "idempotency_key",
    "timestamp",
    "transaction_type",
    "account_key",
    "amount",
    "signed_amount",
    "amount_minor",
    "signed_amount_minor",
    "currency",
    "category_key",
    "merchant",
    "note",
    "project_id",
    "transfer_group_id",
    "transfer_leg",
    "version",
)

_AMOUNT_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


# ---------------------------------------------------------------------------
# result type
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CreateResult:
    """The outcome of one create: ``created`` or an idempotent ``duplicate``."""

    status: str
    ids: tuple[int, ...]
    version: int
    raw_event_id: int | None = None
    transfer_group_id: str | None = None

    @property
    def created(self) -> bool:
        return self.status == STATUS_CREATED

    @property
    def duplicated(self) -> bool:
        return self.status == STATUS_DUPLICATE


@dataclass(frozen=True)
class UpdateResult:
    """The outcome of one lifecycle write on an existing transaction."""

    ids: tuple[int, ...]
    version: int
    changed_fields: tuple[str, ...]
    raw_event_id: int | None = None


@dataclass(frozen=True)
class DeleteResult:
    """The outcome of one soft delete: what left ``transactions`` and for how long."""

    ids: tuple[int, ...]
    deleted_at: str
    purge_after: str
    raw_event_id: int | None = None


@dataclass(frozen=True)
class RestoreResult:
    """The outcome of one restore: the ids put back and their new version."""

    ids: tuple[int, ...]
    version: int
    raw_event_id: int | None = None


@dataclass(frozen=True)
class BulkResult:
    """The outcome of one bulk block: all of it, or nothing at all."""

    action: str
    affected: int
    ids: tuple[int, ...]


@dataclass(frozen=True)
class _Origin:
    """The canonical write surface stamped by the transport (§9.4)."""

    source: str
    client: str
    actor: str
    request_id: str


# ---------------------------------------------------------------------------
# payload validation (no database access)
# ---------------------------------------------------------------------------
def _invalid(field: str, message: str, code: str = errors.VALIDATION_ERROR) -> NoReturn:
    raise errors.WriteError(code, message, details={field: [message]})


def _mapping(payload: object) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        raise errors.WriteError(errors.VALIDATION_ERROR, "payload 必須是物件")
    return payload


def _reject_reserved(payload: Mapping[str, Any]) -> None:
    found = sorted(RESERVED_KEYS.intersection(payload))
    if found:
        raise errors.WriteError(
            errors.VALIDATION_ERROR,
            "這些欄位由伺服器決定，呼叫端不可提供",
            details={key: ["由伺服器決定"] for key in found},
        )


def _idempotency_key(payload: Mapping[str, Any]) -> str:
    value = payload.get("idempotency_key")
    if not isinstance(value, str) or not value.strip():
        _invalid("idempotency_key", "idempotency_key 必填")
    text = value.strip()
    if len(text) > 200:
        _invalid("idempotency_key", "idempotency_key 不可超過 200 字")
    return text


def _create_type(payload: Mapping[str, Any]) -> str:
    value = payload.get("type")
    if not isinstance(value, str) or not value:
        _invalid("type", "type 必填")
    if value in TRANSFER_TYPES:
        _invalid("type", "轉帳請使用 create_transfer")
    if value not in CREATE_TYPES:
        _invalid("type", f"type 必須是 {' 或 '.join(CREATE_TYPES)}")
    return value


def _transfer_type(payload: Mapping[str, Any]) -> str:
    value = payload.get("type")
    if not isinstance(value, str) or not value:
        _invalid("type", "type 必填")
    if value not in TRANSFER_TYPES:
        _invalid("type", f"type 必須是 {' 或 '.join(TRANSFER_TYPES)}")
    return value


def _text(payload: Mapping[str, Any], name: str, *, required: bool = False) -> str | None:
    value = payload.get(name)
    if value is None:
        if required:
            _invalid(name, f"{name} 必填")
        return None
    if not isinstance(value, str):
        _invalid(name, f"{name} 必須是文字")
    if value == "":
        return None
    if len(value) > TEXT_LIMIT:
        _invalid(name, f"{name} 不可超過 {TEXT_LIMIT} 字")
    return value


def _required_text(payload: Mapping[str, Any], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value.strip():
        _invalid(name, f"{name} 必填")
    return value.strip()


def _tag_ids(payload: Mapping[str, Any]) -> tuple[str, ...]:
    value = payload.get("tag_ids")
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        _invalid("tag_ids", "tag_ids 必須是陣列")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item:
            _invalid("tag_ids", "tag_ids 只能包含非空字串")
        if item not in result:
            result.append(item)
    if len(result) > TAG_LIMIT:
        _invalid("tag_ids", f"tag_ids 不可超過 {TAG_LIMIT} 個")
    return tuple(result)


def _project_id(payload: Mapping[str, Any]) -> str | None:
    value = payload.get("project_id")
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        _invalid("project_id", "project_id 必須是非空字串")
    return value


def _origin(payload: Mapping[str, Any]) -> _Origin:
    value = payload.get("origin")
    if not isinstance(value, Mapping):
        _invalid("origin", "origin 必填（由 transport 注入）")
    source = _required_text(value, "source")
    client = _required_text(value, "client")
    actor = _required_text(value, "actor")
    request_id = _required_text(value, "request_id")
    allowed = CANONICAL_ORIGINS.get(source)
    if allowed is None and source not in IMPORT_SOURCES:
        _invalid("origin", "未知來源，寫入拒絕")
    if allowed is not None and client not in allowed:
        _invalid("origin", "client 與 source 不符")
    return _Origin(source=source, client=client, actor=actor, request_id=request_id)


# ---------------------------------------------------------------------------
# time (§9.1, §9.2)
# ---------------------------------------------------------------------------
def _stamp_now(now: datetime | str | None) -> str:
    """This request's single server-side ``now()`` as ``...+08:00``."""

    if now is None:
        value = now_taipei()
    elif isinstance(now, datetime):
        value = now
    elif isinstance(now, str):
        try:
            value = datetime.fromisoformat(normalize_datetime(now))
        except (DateFormatError, ValueError):
            raise TypeError("now must be a datetime, an ISO timestamp or None") from None
    else:
        raise TypeError("now must be a datetime, an ISO timestamp or None")
    if value.tzinfo is None:
        value = value.replace(tzinfo=TAIPEI)
    return value.astimezone(TAIPEI).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _occurred_at(payload: Mapping[str, Any]) -> str:
    """Normalise the caller's ``occurred_at`` to ``YYYY-MM-DDTHH:MM:SS+08:00``.

    §9.1/§15.3 C14: the caller's value must carry an explicit UTC offset.  A
    naive string or ``datetime`` is refused instead of being read as Taipei,
    because the offset is part of the contract the caller has to state.  An
    aware value is converted to Taipei (the instant is preserved) and stored
    with a literal ``+08:00``, which is what I4 requires.  Sub-second precision
    is dropped because the v1 ``time`` column is ``HH:MM:SS`` and every read
    path groups by it.
    """

    value = payload.get("occurred_at")
    if isinstance(value, datetime):
        parsed = value
        text = value.isoformat()
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if len(text) == 10:
            _invalid("occurred_at", "occurred_at 必須包含時間，不能只有日期")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            _invalid("occurred_at", "occurred_at 必須是 ISO 8601 時間")
    else:
        _invalid("occurred_at", "occurred_at 必填")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise errors.WriteError(
            errors.VALIDATION_ERROR,
            "occurred_at 必須帶時區 offset",
            details={"occurred_at": [text]},
        )
    return parsed.astimezone(TAIPEI).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _caller_date_time(payload: Mapping[str, Any], occurred_at: str) -> None:
    """Check an echoed ``date``/``time`` against the derived Taipei instant.

    ``date``/``time`` are derived from ``occurred_at`` (§7.1, §9.1), never
    authoritative.  §15.3 C14 refuses only a value that **disagrees** with that
    instant ("``date`` 與台北當日不符也 400"), so a client that echoes the
    derived values back -- the web client's ``splitDT`` does -- must not be
    refused, while a contradicting value is a ``VALIDATION_ERROR`` naming the
    field.  A matching value is accepted and **ignored**: the row is still
    built from ``occurred_at`` alone, so the caller cannot shift the instant.

    ``time`` accepts the stored ``HH:MM:SS`` granularity and the ``HH:MM``
    form the web client sends; both describe the same minute.  A ``None``
    value is the same as omitting the field.
    """

    date = payload.get("date")
    if date is not None:
        expected_date = occurred_at[:10]
        if not isinstance(date, str) or date.strip() != expected_date:
            raise errors.WriteError(
                errors.VALIDATION_ERROR,
                "date 與 occurred_at 換算後的台北日期不符",
                details={"date": [str(date)]},
            )

    time = payload.get("time")
    if time is not None:
        expected_time = occurred_at[11:19]
        if not isinstance(time, str) or time.strip() not in (expected_time, expected_time[:5]):
            raise errors.WriteError(
                errors.VALIDATION_ERROR,
                "time 與 occurred_at 換算後的台北時間不符",
                details={"time": [str(time)]},
            )


# ---------------------------------------------------------------------------
# amounts: decimal in, exact minor out
# ---------------------------------------------------------------------------
def _amount_text(value: Decimal) -> str:
    """Plain decimal text (never scientific notation) for JSON and storage."""

    return format(value, "f")


def _real(value: Decimal) -> float:
    """The one conversion into the v1 REAL column.

    ``transactions.amount``/``signed_amount`` are REAL in the frozen v1 schema,
    so a REAL has to be written.  The conversion happens once, on an exact
    decimal, and no arithmetic is performed on the result; the authoritative
    value is ``amount_minor``/``signed_amount_minor`` and I3 re-checks the
    REAL -> minor agreement inside the same transaction before commit.
    """

    return float(value)


def _parse_amount(value: object, field: str, exponent: int) -> tuple[Decimal, int]:
    if value is None:
        _invalid(field, f"{field} 必填")
    if isinstance(value, bool) or isinstance(value, float):
        _invalid(field, f"{field} 必須是字串或 Decimal，不可用 float")
    if isinstance(value, Decimal):
        decimal = value
    elif isinstance(value, int):
        decimal = Decimal(value)
    elif isinstance(value, str):
        text = value.strip()
        if _AMOUNT_RE.fullmatch(text) is None:
            _invalid(field, f"{field} 必須是十進位數字字串")
        decimal = Decimal(text)
    else:
        _invalid(field, f"{field} 必須是字串或 Decimal")
    if not decimal.is_finite():
        _invalid(field, f"{field} 必須是有限數值")
    if decimal <= 0:
        raise errors.WriteError(
            errors.AMOUNT_NOT_POSITIVE,
            "金額必須大於 0",
            details={field: [_amount_text(decimal)]},
        )
    if decimal > AMOUNT_LIMIT:
        _invalid(field, "金額超過上限 10^10")
    minor = exact_minor(None, _amount_text(decimal), exponent)
    if minor is None:
        raise errors.WriteError(
            errors.AMOUNT_PRECISION,
            "金額無法精確表示為該幣別的整數 minor",
            details={field: [_amount_text(decimal)]},
        )
    return decimal, minor


# ---------------------------------------------------------------------------
# database-backed resolution (§5.4)
# ---------------------------------------------------------------------------
def _metadata(connection: sqlite3.Connection) -> Metadata:
    previous = connection.row_factory
    if previous is not sqlite3.Row:
        connection.row_factory = sqlite3.Row
    try:
        return load_metadata(connection)
    finally:
        if previous is not sqlite3.Row:
            connection.row_factory = previous


def _resolve_account(meta: Metadata, value: object, field: str, *, allow_inactive: bool = False) -> AccountInfo:
    """``account_key`` -> ``display_name`` -> ``account_aliases`` (§5.4)."""

    if not isinstance(value, str) or not value.strip():
        _invalid(field, f"{field} 必填")
    text = value.strip()
    info = meta.accounts.get(text)
    if info is None:
        folded = text.casefold()
        by_name = [a for a in meta.accounts.values() if a.name.strip().casefold() == folded]
        if len(by_name) > 1:
            _invalid(field, "帳戶名稱不唯一，請改用 account_key")
        matches = by_name or [
            a
            for a in meta.accounts.values()
            if any(alias.strip().casefold() == folded for alias in a.aliases)
        ]
        if len(matches) > 1:
            _invalid(field, "帳戶別名不唯一，請改用 account_key")
        if not matches:
            raise errors.WriteError(
                errors.UNKNOWN_ACCOUNT,
                "找不到帳戶",
                details={field: [text]},
            )
        info = matches[0]
    if not info.is_active and not allow_inactive:
        raise errors.WriteError(
            errors.ACCOUNT_INACTIVE,
            "帳戶已封存",
            details={field: [info.key]},
        )
    return info


def _resolve_category(
    connection: sqlite3.Connection,
    meta: Metadata,
    value: object,
    *,
    kind: str,
    field: str = "category_key",
) -> CategoryInfo:
    """``category_key`` -> ``display_name`` -> ``category_aliases`` (§5.4)."""

    if not isinstance(value, str) or not value.strip():
        _invalid(field, f"{field} 必填")
    text = value.strip()
    info = meta.categories.get(text)
    if info is None:
        folded = text.casefold()
        matches = [c for c in meta.categories.values() if c.name.strip().casefold() == folded]
        if len(matches) > 1:
            # §5.4: same display name prefers the sub-category, and must be unique.
            children = [c for c in matches if c.parent_key is not None]
            if len(children) != 1:
                _invalid(field, "分類名稱不唯一，請改用 category_key")
            matches = children
        if matches:
            info = matches[0]
        else:
            keys = [
                str(row[0])
                for row in connection.execute(
                    "SELECT category_key FROM category_aliases WHERE lower(alias) = lower(?)",
                    (text,),
                )
            ]
            if len(set(keys)) > 1:
                _invalid(field, "分類別名不唯一，請改用 category_key")
            if keys:
                info = meta.categories.get(keys[0])
    if info is None:
        raise errors.WriteError(
            errors.UNKNOWN_CATEGORY,
            "找不到分類",
            details={field: [text]},
        )
    if info.kind != kind:
        raise errors.WriteError(
            errors.CATEGORY_KIND_MISMATCH,
            f"分類 kind 必須是 {kind}",
            details={field: [info.key]},
        )
    return info


def _currency(meta: Metadata, value: object, account: AccountInfo) -> str:
    if value is None:
        return account.currency
    if not isinstance(value, str) or not value.strip():
        _invalid("currency", "currency 必須是幣別代碼")
    code = value.strip()
    known = {str(row["code"]) for row in meta.currencies}
    if code not in known:
        _invalid("currency", "未知幣別")
    return code


def _transfer_currency(
    meta: Metadata, payload: Mapping[str, Any], field: str, account: AccountInfo
) -> str:
    """A leg's currency is its account's currency; an explicit one must agree."""

    code = _currency(meta, payload.get(field), account)
    if code != account.currency:
        _invalid(field, "幣別必須等於帳戶幣別")
    return code


def _validate_project(connection: sqlite3.Connection, project_id: str) -> None:
    row = connection.execute(
        "SELECT 1 FROM projects WHERE project_id = ?", (project_id,)
    ).fetchone()
    if row is None:
        raise errors.WriteError(
            errors.UNKNOWN_PROJECT,
            "找不到專案",
            details={"project_id": [project_id]},
        )


def _validate_tags(connection: sqlite3.Connection, tag_ids: tuple[str, ...]) -> None:
    for tag_id in tag_ids:
        if connection.execute("SELECT 1 FROM tags WHERE tag_id = ?", (tag_id,)).fetchone() is None:
            _invalid("tag_ids", f"找不到標籤 {tag_id}")


# ---------------------------------------------------------------------------
# the candidate row
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _Row:
    idempotency_key: str
    timestamp: str
    transaction_type: str
    account_key: str
    amount: Decimal
    amount_minor: int
    signed: Decimal
    signed_minor: int
    currency: str
    category_key: str | None = None
    merchant: str | None = None
    note: str | None = None
    project_id: str | None = None
    tag_ids: tuple[str, ...] = ()
    transfer_group_id: str | None = None
    transfer_leg: str | None = None

    @property
    def date(self) -> str:
        return self.timestamp[:10]

    @property
    def time(self) -> str:
        return self.timestamp[11:19]

    def semantics(self) -> dict[str, Any]:
        """§7.3.2: the normalised semantic fields a duplicate must match."""

        return {
            "type": self.transaction_type,
            "timestamp": self.timestamp,
            "account_key": self.account_key,
            "amount_minor": self.amount_minor,
            "signed_amount_minor": self.signed_minor,
            "currency": self.currency,
            "category_key": self.category_key,
            "merchant": self.merchant,
            "note": self.note,
            "project_id": self.project_id,
            "tag_ids": sorted(self.tag_ids),
            "transfer_group_id": self.transfer_group_id,
            "transfer_leg": self.transfer_leg,
        }

    def record(self) -> dict[str, Any]:
        """Canonical, float-free JSON record (raw payload / history)."""

        return {
            "idempotency_key": self.idempotency_key,
            "timestamp": self.timestamp,
            "date": self.date,
            "time": self.time,
            "transaction_type": self.transaction_type,
            "account_key": self.account_key,
            "amount": _amount_text(self.amount),
            "signed_amount": _amount_text(self.signed),
            "amount_minor": self.amount_minor,
            "signed_amount_minor": self.signed_minor,
            "currency": self.currency,
            "category_key": self.category_key,
            "merchant": self.merchant,
            "note": self.note,
            "project_id": self.project_id,
            "tag_ids": list(self.tag_ids),
            "transfer_group_id": self.transfer_group_id,
            "transfer_leg": self.transfer_leg,
            "version": 1,
        }

    def insert_values(
        self, *, source: str, client: str, raw_event_id: int, stamp: str
    ) -> dict[str, Any]:
        return {
            "idempotency_key": self.idempotency_key,
            "timestamp": self.timestamp,
            "date": self.date,
            "time": self.time,
            "transaction_type": self.transaction_type,
            "account_key": self.account_key,
            "amount": _real(self.amount),
            "signed_amount": _real(self.signed),
            "currency": self.currency,
            "category_key": self.category_key,
            "merchant": self.merchant,
            "note": self.note,
            "client": client,
            "source": source,
            "status": "confirmed",
            "data_quality": "user_entered",
            "raw_event_id": raw_event_id,
            "created_at": stamp,
            "updated_at": stamp,
            "amount_minor": self.amount_minor,
            "signed_amount_minor": self.signed_minor,
            "transfer_group_id": self.transfer_group_id,
            "transfer_leg": self.transfer_leg,
            "project_id": self.project_id,
            "version": 1,
        }


# ---------------------------------------------------------------------------
# transaction control
# ---------------------------------------------------------------------------
def _begin(connection: sqlite3.Connection) -> None:
    """§7.3.1: ``BEGIN IMMEDIATE`` with the two pragmas, verified."""

    if connection.in_transaction:
        raise RuntimeError("finance_core.write: connection already has an open transaction")
    connection.execute("PRAGMA foreign_keys=ON")
    if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
        raise RuntimeError("finance_core.write: foreign_keys could not be enabled")
    connection.execute("PRAGMA busy_timeout=5000")
    if int(connection.execute("PRAGMA busy_timeout").fetchone()[0]) != 5000:
        raise RuntimeError("finance_core.write: busy_timeout could not be set to 5000")
    connection.execute("BEGIN IMMEDIATE")


def _rollback(connection: sqlite3.Connection) -> None:
    if connection.in_transaction:
        connection.rollback()


def _map_failure(exc: BaseException) -> BaseException:
    """Translate only the two failures the contract names; keep the rest."""

    if isinstance(exc, errors.WriteError):
        return exc
    if isinstance(exc, sqlite3.OperationalError):
        message = str(exc).lower()
        if "locked" in message or "busy" in message:
            return errors.WriteError(errors.DB_BUSY, "資料庫忙碌，請重試")
        return exc
    if isinstance(exc, sqlite3.IntegrityError):
        # Never echo stored values or SQL text: the envelope carries no row data.
        return errors.WriteError(errors.VALIDATION_ERROR, "寫入違反資料庫約束")
    return exc


# ---------------------------------------------------------------------------
# invariant gate (§8.3)
# ---------------------------------------------------------------------------
def _refuse_if_unsupported(
    connection: sqlite3.Connection,
    meta: Metadata,
    *,
    request_id: str | None = None,
    ids: Sequence[int] | None = None,
) -> None:
    report = audit(connection, meta)
    if report.ok:
        return
    rules = [result.rule for result in report.blocking]
    details: dict[str, list[str]] = {"rule": rules}
    # §8.3.1: a create names its request, a lifecycle write names its rows.
    if request_id is not None:
        details["request_id"] = [request_id]
    elif ids is not None:
        details["ids"] = [str(int(value)) for value in ids]
    raise errors.WriteError(
        errors.INVARIANT_VIOLATION,
        "資料不符合寫入不變量（I1–I6）",
        details=details,
    )


# ---------------------------------------------------------------------------
# idempotency (§7.3.2)
# ---------------------------------------------------------------------------
def _stored_timestamp(value: object) -> str | None:
    """Best-effort normalisation of a *stored* timestamp for comparison.

    Stored values are legacy-tolerant: a naive value already in the ledger is
    read as Asia/Taipei (the historical convention), while caller input goes
    through the strict :func:`_occurred_at`.  ``None`` means unparseable.
    """

    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=TAIPEI)
    return parsed.astimezone(TAIPEI).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _semantic_timestamp(value: object) -> str | None:
    if value is None:
        return None
    normalised = _stored_timestamp(value)
    # Unsupported stored data: compare verbatim; the audit refuses the write
    # anyway if it is not a duplicate.
    return normalised if normalised is not None else str(value)


def _stored_minor(minor_value: object, amount: object, exponent: int) -> int | None:
    try:
        value = None if minor_value is None else int(minor_value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return exact_minor(value, amount, exponent)


def _existing_rows(
    connection: sqlite3.Connection, keys: tuple[str, ...]
) -> dict[str, dict[str, Any]]:
    placeholders = ",".join("?" for _ in keys)
    cursor = connection.execute(
        f"SELECT {', '.join(_SEMANTIC_COLUMNS)} FROM transactions"
        f" WHERE idempotency_key IN ({placeholders})",
        tuple(keys),
    )
    found: dict[str, dict[str, Any]] = {}
    for row in cursor.fetchall():
        record = dict(zip(_SEMANTIC_COLUMNS, row))
        found[str(record["idempotency_key"])] = record
    return found


def _row_semantics(
    connection: sqlite3.Connection, meta: Metadata, record: Mapping[str, Any]
) -> dict[str, Any]:
    exponent = meta.exponent(str(record["currency"]))
    tags = sorted(
        str(row[0])
        for row in connection.execute(
            "SELECT tag_id FROM transaction_tags WHERE transaction_id = ?",
            (record["id"],),
        )
    )
    return {
        "type": record["transaction_type"],
        "timestamp": _semantic_timestamp(record["timestamp"]),
        "account_key": record["account_key"],
        "amount_minor": _stored_minor(record["amount_minor"], record["amount"], exponent),
        "signed_amount_minor": _stored_minor(
            record["signed_amount_minor"], record["signed_amount"], exponent
        ),
        "currency": record["currency"],
        "category_key": record["category_key"],
        "merchant": record["merchant"],
        "note": record["note"],
        "project_id": record["project_id"],
        "tag_ids": tags,
        "transfer_group_id": record["transfer_group_id"],
        "transfer_leg": record["transfer_leg"],
    }


def _conflict(key: str) -> errors.WriteError:
    return errors.WriteError(
        errors.IDEMPOTENCY_CONFLICT,
        "idempotency_key 已用於內容不同的請求",
        details={"idempotency_key": [key]},
    )


def _version_of(record: Mapping[str, Any]) -> int:
    try:
        return int(record["version"] or 1)
    except (TypeError, ValueError):  # pragma: no cover - schema default is 1
        return 1


# ---------------------------------------------------------------------------
# writes
# ---------------------------------------------------------------------------
def _canonical_json(value: Any) -> str:
    """§5.1: sorted keys, ``ensure_ascii=False``, no floats, amounts as strings."""

    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _lastrowid(cursor: sqlite3.Cursor) -> int:
    value = cursor.lastrowid
    if value is None:  # pragma: no cover - INSERT always reports a rowid
        raise RuntimeError("finance_core.write: INSERT did not report a rowid")
    return int(value)


def _insert_raw_event(
    connection: sqlite3.Connection,
    *,
    key: str,
    source: str,
    payload: Mapping[str, Any],
    stamp: str,
    event_type: str = EVENT_TYPE_CREATE,
) -> int:
    cursor = connection.execute(
        "INSERT INTO raw_events (received_at, source, event_type, idempotency_key,"
        " payload_json, status, error, created_at) VALUES (?,?,?,?,?,'ok',NULL,?)",
        (stamp, source, event_type, key, _canonical_json(payload), stamp),
    )
    return _lastrowid(cursor)


def _insert_row(
    connection: sqlite3.Connection,
    row: _Row,
    *,
    source: str,
    client: str,
    raw_event_id: int,
    stamp: str,
) -> int:
    values = row.insert_values(
        source=source, client=client, raw_event_id=raw_event_id, stamp=stamp
    )
    columns = tuple(values)
    cursor = connection.execute(
        f"INSERT INTO transactions ({', '.join(columns)})"
        f" VALUES ({', '.join('?' for _ in columns)})",
        tuple(values[column] for column in columns),
    )
    return _lastrowid(cursor)


def _insert_history(
    connection: sqlite3.Connection,
    transaction_id: int,
    *,
    action: str,
    actor: str,
    request_id: str | None,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
    changed: Sequence[str] | None,
    stamp: str,
) -> None:
    connection.execute(
        "INSERT INTO transaction_history (transaction_id, action, actor, request_id,"
        " before_json, after_json, changed_fields, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            transaction_id,
            action,
            actor,
            request_id,
            None if before is None else _canonical_json(before),
            None if after is None else _canonical_json(after),
            None if changed is None else _canonical_json(list(changed)),
            stamp,
        ),
    )


def _insert_tags(
    connection: sqlite3.Connection, transaction_id: int, tag_ids: tuple[str, ...]
) -> None:
    for tag_id in tag_ids:
        connection.execute(
            "INSERT INTO transaction_tags (transaction_id, tag_id) VALUES (?, ?)",
            (transaction_id, tag_id),
        )


# ---------------------------------------------------------------------------
# public operations
# ---------------------------------------------------------------------------
def create_transaction(
    connection: sqlite3.Connection,
    payload: Mapping[str, Any],
    *,
    now: datetime | str | None = None,
    replay_guard: Callable[[sqlite3.Connection], CreateResult | None] | None = None,
    before_commit: Callable[[], None] | None = None,
) -> CreateResult:
    """Create one ``expense`` or ``income`` row (§7.2, §7.3, §8, §9).

    ``payload`` carries the contract's create fields plus ``origin``.  The
    caller's ``occurred_at`` becomes ``timestamp``/``date``/``time``; all write
    timestamps come from ``now`` (default: the real Taipei clock).

    A trusted adapter may supply ``replay_guard`` for an older key namespace.
    It runs under this operation's BEGIN IMMEDIATE, before catalog resolution,
    so an acknowledged legacy row can still be recognised after archival.
    It may only return a proven duplicate or None, or raise to refuse. The
    core still owns all new inserts, invariant checks and commit/rollback.
    ``before_commit`` lets the transport recheck a write gate immediately
    before any commit, including a replay; a refusal rolls everything back.
    """

    data = _mapping(payload)
    _reject_reserved(data)
    key = _idempotency_key(data)
    transaction_type = _create_type(data)
    tag_ids = _tag_ids(data)
    project_id = _project_id(data)
    merchant = _text(data, "merchant")
    note = _text(data, "note")
    origin = _origin(data)
    occurred_at = _occurred_at(data)
    _caller_date_time(data, occurred_at)
    stamp = _stamp_now(now)

    _begin(connection)
    try:
        if replay_guard is not None:
            prior = replay_guard(connection)
            if prior is not None:
                if (not isinstance(prior, CreateResult) or not prior.duplicated
                        or not prior.ids or prior.version < 1):
                    raise RuntimeError("replay guard must return a proven duplicate")
                if before_commit is not None:
                    before_commit()
                connection.commit()
                return prior
        meta = _metadata(connection)
        account = _resolve_account(meta, data.get("account_key"), "account_key")
        currency = _currency(meta, data.get("currency"), account)
        exponent = meta.exponent(currency)
        amount, amount_minor = _parse_amount(data.get("amount"), "amount", exponent)
        category = _resolve_category(
            connection, meta, data.get("category_key"), kind=transaction_type
        )
        if project_id is not None:
            _validate_project(connection, project_id)
        _validate_tags(connection, tag_ids)

        sign = SIGN_BY_TYPE[transaction_type]
        row = _Row(
            idempotency_key=key,
            timestamp=occurred_at,
            transaction_type=transaction_type,
            account_key=account.key,
            amount=amount,
            amount_minor=amount_minor,
            signed=amount if sign > 0 else -amount,
            signed_minor=amount_minor if sign > 0 else -amount_minor,
            currency=currency,
            category_key=category.key,
            merchant=merchant,
            note=note,
            project_id=project_id,
            tag_ids=tag_ids,
        )

        existing = _existing_rows(connection, (key,))
        if existing:
            record = existing[key]
            if _row_semantics(connection, meta, record) != row.semantics():
                raise _conflict(key)
            if before_commit is not None:
                before_commit()
            connection.commit()
            return CreateResult(
                status=STATUS_DUPLICATE,
                ids=(int(record["id"]),),
                version=_version_of(record),
            )

        # §8.3.2: never add rows to a database already outside the range.
        _refuse_if_unsupported(connection, meta, request_id=origin.request_id)

        raw_event_id = _insert_raw_event(
            connection,
            key=key,
            source=origin.source,
            payload={
                "operation": "create_transaction",
                "request_id": origin.request_id,
                "source": origin.source,
                "client": origin.client,
                "actor": origin.actor,
                "request": row.record(),
            },
            stamp=stamp,
        )
        transaction_id = _insert_row(
            connection,
            row,
            source=origin.source,
            client=origin.client,
            raw_event_id=raw_event_id,
            stamp=stamp,
        )
        _insert_history(
            connection,
            transaction_id,
            action=ACTION_CREATE,
            actor=origin.actor,
            request_id=origin.request_id,
            before=None,
            after=row.record(),
            changed=None,
            stamp=stamp,
        )
        _insert_tags(connection, transaction_id, tag_ids)

        # §8.3.1: the candidate row is judged by the same I1-I6 rules before
        # anything is committed.
        _refuse_if_unsupported(connection, meta, request_id=origin.request_id)

        if before_commit is not None:
            before_commit()
        connection.commit()
        return CreateResult(
            status=STATUS_CREATED,
            ids=(transaction_id,),
            version=1,
            raw_event_id=raw_event_id,
        )
    except BaseException as exc:
        _rollback(connection)
        mapped = _map_failure(exc)
        if mapped is exc:
            raise
        raise mapped from exc


def create_transfer(
    connection: sqlite3.Connection,
    payload: Mapping[str, Any],
    *,
    now: datetime | str | None = None,
    locked_guard: Callable[[sqlite3.Connection], None] | None = None,
    before_commit: Callable[[], None] | None = None,
    allow_fee: bool = False,
    allow_inactive_replay: bool = False,
) -> CreateResult:
    """Create the two legs of a transfer or credit-card payment (§7.3.6).

    Both legs share ``transfer_group_id = idempotency_key`` (TECH-SPEC §5.3),
    carry the per-leg keys ``<key>#out`` / ``<key>#in``, and are written inside
    one transaction, so a failure on the second leg rolls the first one back.
    """

    data = _mapping(payload)
    _reject_reserved(data)
    key = _idempotency_key(data)
    transaction_type = _transfer_type(data)
    note = _text(data, "note")
    origin = _origin(data)
    occurred_at = _occurred_at(data)
    _caller_date_time(data, occurred_at)
    if data.get("fee") is not None and not allow_fee:
        raise errors.WriteError(
            errors.VALIDATION_ERROR,
            "此版本不支援轉帳手續費列，請改為另一筆 expense",
            details={"fee": ["尚未支援"]},
        )
    stamp = _stamp_now(now)

    _begin(connection)
    try:
        if locked_guard is not None:
            locked_guard(connection)
        meta = _metadata(connection)
        # A proved existing group remains acknowledgeable after account archive.
        # Partial or altered groups still fail the complete semantics check below;
        # a fresh key never obtains this exception.
        prior_group = allow_inactive_replay and bool(_existing_rows(connection, (f"{key}#out", f"{key}#in", f"{key}#fee")))
        from_account = _resolve_account(meta, data.get("from_account_key"), "from_account_key", allow_inactive=prior_group)
        to_account = _resolve_account(meta, data.get("to_account_key"), "to_account_key", allow_inactive=prior_group)
        if from_account.key == to_account.key:
            raise errors.WriteError(
                errors.TRANSFER_SAME_ACCOUNT,
                "轉帳的兩個帳戶不可相同",
                details={"to_account_key": [to_account.key]},
            )
        if transaction_type == "credit_card_payment" and to_account.group != "credit_card":
            raise errors.WriteError(
                errors.CARD_PAYMENT_TARGET_NOT_CARD,
                "信用卡費的收款帳戶必須是信用卡",
                details={"to_account_key": [to_account.key]},
            )

        currency_out = _transfer_currency(meta, data, "currency_out", from_account)
        currency_in = _transfer_currency(meta, data, "currency_in", to_account)
        amount_out, out_minor = _parse_amount(
            data.get("amount_out"), "amount_out", meta.exponent(currency_out)
        )
        if data.get("amount_in") is None:
            if currency_out != currency_in:
                _invalid("amount_in", "跨幣別轉帳必須提供 amount_in")
            amount_in, in_minor = amount_out, out_minor
        else:
            amount_in, in_minor = _parse_amount(
                data.get("amount_in"), "amount_in", meta.exponent(currency_in)
            )

        group = key
        out_row = _Row(
            idempotency_key=f"{key}#out",
            timestamp=occurred_at,
            transaction_type=transaction_type,
            account_key=from_account.key,
            amount=amount_out,
            amount_minor=out_minor,
            signed=-amount_out,
            signed_minor=-out_minor,
            currency=currency_out,
            note=note,
            transfer_group_id=group,
            transfer_leg="out",
        )
        in_row = _Row(
            idempotency_key=f"{key}#in",
            timestamp=occurred_at,
            transaction_type=transaction_type,
            account_key=to_account.key,
            amount=amount_in,
            amount_minor=in_minor,
            signed=amount_in,
            signed_minor=in_minor,
            currency=currency_in,
            note=note,
            transfer_group_id=group,
            transfer_leg="in",
        )
        legs = (out_row, in_row)
        fee_row = None
        if data.get("fee") is not None:
            fee_data = data["fee"]
            if not isinstance(fee_data, Mapping) or set(fee_data) != {"amount", "category_key"}:
                _invalid("fee", "手續費須提供金額及支出分類")
            fee_amount, fee_minor = _parse_amount(fee_data.get("amount"), "fee", meta.exponent(currency_out))
            fee_category = _resolve_category(connection, meta, fee_data.get("category_key"), kind="expense")
            fee_row = _Row(idempotency_key=f"{key}#fee", timestamp=occurred_at,
                           transaction_type="expense", account_key=from_account.key,
                           amount=fee_amount, amount_minor=fee_minor, signed=-fee_amount,
                           signed_minor=-fee_minor, currency=currency_out,
                           category_key=fee_category.key, merchant="轉帳手續費", note=note)
        candidates = legs + ((fee_row,) if fee_row is not None else ())
        keys = tuple(row.idempotency_key for row in candidates)
        # Deleted, edited or unrelated earlier requests cannot be recreated.
        occupied_raw = connection.execute("SELECT id,payload_json FROM raw_events WHERE idempotency_key=? AND event_type=?", (key,EVENT_TYPE_CREATE)).fetchall()
        occupied_trash = connection.execute("SELECT 1 FROM transactions_trash WHERE idempotency_key IN (?,?,?) LIMIT 1", (f"{key}#out",f"{key}#in",f"{key}#fee")).fetchone()
        if occupied_trash:
            raise _conflict(key)

        existing = _existing_rows(connection, (f"{key}#out",f"{key}#in",f"{key}#fee"))
        if existing:
            if len(existing) != len(candidates) or len(occupied_raw)!=1:
                raise _conflict(key)
            for leg in candidates:
                record = existing.get(leg.idempotency_key)
                if record is None or _row_semantics(connection, meta, record) != leg.semantics():
                    raise _conflict(key)
            if fee_row is not None:
                linked=connection.execute("SELECT fee_of_transaction_id FROM transactions WHERE id=?",(existing[fee_row.idempotency_key]["id"],)).fetchone()[0]
                if linked!=existing[out_row.idempotency_key]["id"]: raise _conflict(key)
            if before_commit is not None: before_commit()
            connection.commit()
            return CreateResult(
                status=STATUS_DUPLICATE,
                ids=tuple(
                    int(existing[leg.idempotency_key]["id"]) for leg in candidates
                ),
                version=max(
                    _version_of(existing[leg.idempotency_key]) for leg in legs
                ),
                transfer_group_id=group,
            )

        if occupied_raw:
            raise _conflict(key)
        _refuse_if_unsupported(connection, meta, request_id=origin.request_id)

        raw_event_id = _insert_raw_event(
            connection,
            key=key,
            source=origin.source,
            payload={
                "operation": "create_transfer",
                "request_id": origin.request_id,
                "source": origin.source,
                "client": origin.client,
                "actor": origin.actor,
                "transfer_group_id": group,
                "legs": [leg.record() for leg in candidates],
            },
            stamp=stamp,
        )
        # Out leg first: a failure while writing the in leg is what the
        # rollback test injects, and the out leg must then be gone too.
        ids: list[int] = []
        for leg in candidates:
            ids.append(
                _insert_row(
                    connection,
                    leg,
                    source=origin.source,
                    client=origin.client,
                    raw_event_id=raw_event_id,
                    stamp=stamp,
                )
            )
        if fee_row is not None:
            connection.execute("UPDATE transactions SET fee_of_transaction_id=? WHERE id=?",(ids[0],ids[2]))
        for transaction_id, leg in zip(ids, candidates):
            _insert_history(
                connection,
                transaction_id,
                action=ACTION_CREATE,
                actor=origin.actor,
                request_id=origin.request_id,
                before=None,
                after=dict(leg.record(),fee_of_transaction_id=ids[0]) if leg is fee_row else leg.record(),
                changed=None,
                stamp=stamp,
            )

        _refuse_if_unsupported(connection, meta, request_id=origin.request_id)

        if before_commit is not None: before_commit()
        connection.commit()
        return CreateResult(
            status=STATUS_CREATED,
            ids=tuple(ids),
            version=1,
            raw_event_id=raw_event_id,
            transfer_group_id=group,
        )
    except BaseException as exc:
        _rollback(connection)
        mapped = _map_failure(exc)
        if mapped is exc:
            raise
        raise mapped from exc


# ===========================================================================
# P2-C1c: lifecycle operations (update / delete / restore / bulk)
# ===========================================================================
#
# Every entry point below follows the same two-phase shape:
#
#   phase 1 -- before ``BEGIN IMMEDIATE``: the request is parsed, the target
#              row(s) are read, the patch is resolved against metadata and the
#              candidate row is built.  Every ``VALIDATION_ERROR`` /
#              ``UNKNOWN_*`` / ``NOT_FOUND`` / ``VERSION_CONFLICT`` that can be
#              decided here is raised here, so a refused request never opens a
#              write transaction.
#
#   phase 2 -- inside one ``BEGIN IMMEDIATE``: the same state checks are
#              repeated authoritatively (a version can move between the two
#              phases), I1-I6 run before and after the write, and ``commit``
#              happens only after the post-write audit passes.


def _origin_or_core(origin: Mapping[str, Any] | None) -> _Origin:
    """The §9.4 stamp for a lifecycle write.

    The transport passes its own origin (``web`` / ``wealth-dashboard`` /
    ``web:<email>``).  A direct core call has no transport, so it records the
    core surface explicitly instead of leaving ``deleted_by`` / ``actor``
    empty or borrowing the caller's ``occurred_at``.
    """

    if origin is None:
        return _Origin(
            source=CORE_ORIGIN["source"],
            client=CORE_ORIGIN["client"],
            actor=CORE_ORIGIN["actor"],
            request_id=CORE_ORIGIN["request_id"],
        )
    return _origin({"origin": origin})


def _jsonable(value: Any) -> Any:
    """Canonical-JSON-safe copy: no floats, decimals as plain strings (§5.1)."""

    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Decimal):
        return _amount_text(value)
    if isinstance(value, float):
        # Shortest round-tripping decimal; no float arithmetic is performed.
        return repr(value)
    if isinstance(value, datetime):
        return _stamp_now(value)
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return str(value)


def _transaction_id(value: object, field: str = "id") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        _invalid(field, f"{field} 必須是正整數")
    return value


def _expected_version(value: object) -> int:
    """§7.3.3: ``expected_version`` is mandatory on every PATCH/DELETE."""

    if value is None:
        _invalid("expected_version", "expected_version 必填")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        _invalid("expected_version", "expected_version 必須是正整數")
    return value


def _reason(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        _invalid("reason", "reason 必須是文字")
    text = value.strip()
    if not text:
        return None
    if len(text) > TEXT_LIMIT:
        _invalid("reason", f"reason 不可超過 {TEXT_LIMIT} 字")
    return text


def _tag_list(value: object, field: str) -> tuple[str, ...]:
    """A tag id list (add/remove), deduplicated in request order."""

    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        _invalid(field, f"{field} 必須是陣列")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item:
            _invalid(field, f"{field} 只能包含非空字串")
        if item not in result:
            result.append(item)
    if len(result) > TAG_LIMIT:
        _invalid(field, f"{field} 不可超過 {TAG_LIMIT} 個")
    return tuple(result)


# ---------------------------------------------------------------------------
# state reads (no writes; safe outside a transaction)
# ---------------------------------------------------------------------------
def _fetch_transaction(
    connection: sqlite3.Connection, transaction_id: int
) -> dict[str, Any] | None:
    row = connection.execute(
        f"SELECT {', '.join(TRANSACTION_COLUMNS)} FROM transactions WHERE id = ?",
        (transaction_id,),
    ).fetchone()
    if row is None:
        return None
    return dict(zip(TRANSACTION_COLUMNS, row))


def _fetch_group(connection: sqlite3.Connection, group_id: str) -> list[dict[str, Any]]:
    rows = connection.execute(
        f"SELECT {', '.join(TRANSACTION_COLUMNS)} FROM transactions"
        " WHERE transfer_group_id = ? ORDER BY id",
        (group_id,),
    ).fetchall()
    return [dict(zip(TRANSACTION_COLUMNS, row)) for row in rows]


def _fetch_tags(connection: sqlite3.Connection, transaction_id: int) -> tuple[str, ...]:
    return tuple(
        str(row[0])
        for row in connection.execute(
            "SELECT tag_id FROM transaction_tags WHERE transaction_id = ? ORDER BY tag_id",
            (transaction_id,),
        )
    )


def _plain_real(value: object) -> str | None:
    """Shortest decimal text that round-trips to the stored REAL (§5.1)."""

    if value is None:
        return None
    if isinstance(value, str):
        return value
    return repr(float(value))  # type: ignore[arg-type]


def _record(row: Mapping[str, Any], tag_ids: Sequence[str]) -> dict[str, Any]:
    """One transaction as canonical JSON: every column plus its tags.

    Amounts become plain decimal strings so the record can travel through
    ``row_json`` / ``before_json`` / ``after_json`` without a float (TECH-SPEC
    §5.1).  ``repr`` of the stored double is the shortest text that restores the
    exact same REAL, so a round trip through ``row_json`` loses nothing.
    """

    record: dict[str, Any] = {}
    for column in TRANSACTION_COLUMNS:
        value = row.get(column)
        record[column] = _plain_real(value) if column in REAL_COLUMNS else value
    record["tag_ids"] = list(tag_ids)
    return record


def _record_of(connection: sqlite3.Connection, row: Mapping[str, Any]) -> dict[str, Any]:
    return _record(row, _fetch_tags(connection, int(row["id"])))


def _changed_fields(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    return sorted(
        key
        for key in set(before) | set(after)
        if before.get(key) != after.get(key)
    )


# ---------------------------------------------------------------------------
# refusals
# ---------------------------------------------------------------------------
def _no_transaction(transaction_id: int) -> errors.WriteError:
    return errors.WriteError(
        errors.NOT_FOUND,
        "找不到這筆交易",
        details={"id": [str(transaction_id)]},
    )


def _no_trash(transaction_id: int) -> errors.WriteError:
    return errors.WriteError(
        errors.NOT_FOUND,
        "垃圾桶裡沒有這筆交易",
        details={"id": [str(transaction_id)]},
    )


def _version_conflict(current: Mapping[str, Any]) -> errors.WriteError:
    """§7.3.3: 409 with the *latest* row, never the requested values."""

    return errors.WriteError(
        errors.VERSION_CONFLICT,
        "版本不符，這筆交易已在別處被修改",
        current=current,
    )


def _restore_conflict(current: Mapping[str, Any] | None, message: str) -> errors.WriteError:
    """§7.3.4: refuse to bring a row back over an occupied id or key."""

    return errors.WriteError(
        errors.RESTORE_CONFLICT,
        message,
        current=current,
    )


def _check_versions(
    connection: sqlite3.Connection,
    rows: Sequence[Mapping[str, Any]],
    expected: int,
    *,
    addressed: Mapping[str, Any] | None = None,
) -> None:
    """Every row of the operation must be at ``expected`` (§7.3.3).

    A transfer is one unit: both legs move together, so a client holding a
    stale version of either leg is stale for the operation.  The reported
    ``current`` is the row the client addressed, not the leg that happened to
    be scanned last.
    """

    for row in rows:
        if _version_of(row) != expected:
            subject = addressed if addressed is not None else rows[0]
            raise _version_conflict(_record_of(connection, subject))


# ---------------------------------------------------------------------------
# row changes
# ---------------------------------------------------------------------------
def _write_update(
    connection: sqlite3.Connection, before: Mapping[str, Any], after: Mapping[str, Any]
) -> tuple[str, ...]:
    """Write only the columns that actually moved, guarded by the version."""

    changes = {
        column: after[column]
        for column in MUTABLE_COLUMNS
        if after.get(column) != before.get(column)
    }
    if not changes:  # pragma: no cover - version/updated_at always move
        return ()
    assignments = ", ".join(f"{column} = ?" for column in changes)
    cursor = connection.execute(
        f"UPDATE transactions SET {assignments} WHERE id = ? AND version = ?",
        (*changes.values(), int(before["id"]), _version_of(before)),
    )
    if cursor.rowcount != 1:
        # The row disappeared or moved under us; the transaction is doomed.
        raise _version_conflict(dict(after))
    return tuple(sorted(changes))


def _apply_changes(
    connection: sqlite3.Connection,
    changes: Sequence["_Change"],
    *,
    action: str,
    origin: _Origin,
    stamp: str,
) -> tuple[tuple[int, tuple[str, ...]], ...]:
    """Apply every prepared change and record one history row per transaction."""

    applied: list[tuple[int, tuple[str, ...]]] = []
    for change in changes:
        before_record = _record(change.before, change.before_tags)
        after_record = _record(change.after, change.after_tags)
        _write_update(connection, change.before, change.after)
        if tuple(change.before_tags) != tuple(change.after_tags):
            connection.execute(
                "DELETE FROM transaction_tags WHERE transaction_id = ?",
                (int(change.before["id"]),),
            )
            _insert_tags(connection, int(change.before["id"]), change.after_tags)
        changed = _changed_fields(before_record, after_record)
        _insert_history(
            connection,
            int(change.before["id"]),
            action=action,
            actor=origin.actor,
            request_id=origin.request_id,
            before=before_record,
            after=after_record,
            changed=changed,
            stamp=stamp,
        )
        applied.append((int(change.before["id"]), tuple(changed)))
    return tuple(applied)


@dataclass(frozen=True)
class _Change:
    """One prepared row replacement: what it was, what it becomes."""

    before: dict[str, Any]
    before_tags: tuple[str, ...]
    after: dict[str, Any]
    after_tags: tuple[str, ...]


# ---------------------------------------------------------------------------
# patch validation and candidate building
# ---------------------------------------------------------------------------
def _row_kind(row: Mapping[str, Any]) -> str:
    transaction_type = str(row["transaction_type"])
    if transaction_type in TRANSFER_TYPES:
        return "transfer"
    if transaction_type in CREATE_TYPES:
        return "single"
    return "unsupported"


def _patch_of(value: object) -> Mapping[str, Any]:
    data = _mapping(value)
    reserved = sorted(PATCH_RESERVED_KEYS.intersection(data))
    if reserved:
        raise errors.WriteError(
            errors.VALIDATION_ERROR,
            "這些欄位由伺服器決定，呼叫端不可提供",
            details={key: ["由伺服器決定"] for key in reserved},
        )
    return data


def _check_patch_keys(patch: Mapping[str, Any], *, allowed: frozenset[str], label: str) -> None:
    if not patch:
        _invalid("patch", "patch 不可為空")
    unknown = sorted(set(patch) - allowed)
    if unknown:
        raise errors.WriteError(
            errors.VALIDATION_ERROR,
            f"{label} 不支援這些欄位：{', '.join(unknown)}",
            details={key: ["不支援的欄位"] for key in unknown},
        )


def _existing_decimal(
    meta: Metadata,
    row: Mapping[str, Any],
    *,
    field: str = "amount",
    minor_field: str = "amount_minor",
) -> Decimal:
    """The row's amount as an exact decimal, preferring its minor units."""

    minor = row.get(minor_field)
    if minor is not None:
        return Decimal(int(minor)).scaleb(-meta.exponent(str(row["currency"])))
    value = row.get(field)
    try:
        decimal = Decimal(str(value))
    except (ArithmeticError, ValueError):
        _invalid(field, f"{field} 不是有效金額")
    if not decimal.is_finite():
        _invalid(field, f"{field} 必須是有限數值")
    return decimal


def _signed_values(transaction_type: str, amount: Decimal, minor: int) -> tuple[float, float, int]:
    sign = SIGN_BY_TYPE[transaction_type]
    signed = amount if sign > 0 else -amount
    return _real(signed), (_real(amount)), (minor if sign > 0 else -minor)


def _single_patch(
    connection: sqlite3.Connection,
    meta: Metadata,
    before: Mapping[str, Any],
    patch: Mapping[str, Any],
) -> tuple[dict[str, Any], tuple[str, ...], tuple[str, ...]]:
    """Build the after-row of one ``expense``/``income`` transaction."""

    after = dict(before)
    current_type = str(before["transaction_type"])
    transaction_type = patch.get("type", current_type)
    if not isinstance(transaction_type, str) or transaction_type not in CREATE_TYPES:
        _invalid("type", "type 只能是 expense 或 income；轉帳請刪除後重建")

    if "account_key" in patch or "currency" in patch:
        account = _resolve_account(
            meta, patch.get("account_key", before["account_key"]), "account_key"
        )
        if "account_key" in patch:
            after["account_key"] = account.key
            if "currency" not in patch and account.currency != str(before["currency"]):
                # Never re-denominate money silently: changing the account to a
                # different-currency one needs an explicit currency.
                _invalid("currency", "新帳戶幣別不同，換帳戶時必須提供 currency")
        currency = (
            _currency(meta, patch.get("currency"), account)
            if "currency" in patch
            else str(before["currency"])
        )
    else:
        currency = str(before["currency"])

    exponent = meta.exponent(currency)
    amount_changed = "amount" in patch
    type_changed = transaction_type != current_type
    currency_changed = currency != str(before["currency"])
    if amount_changed or type_changed or currency_changed:
        if amount_changed:
            amount, minor = _parse_amount(patch.get("amount"), "amount", exponent)
        else:
            amount = _existing_decimal(meta, before)
            minor_value = exact_minor(
                None, _amount_text(amount), exponent, int64=True
            )
            if minor_value is None:
                raise errors.WriteError(
                    errors.AMOUNT_PRECISION,
                    "金額無法精確表示為該幣別的整數 minor",
                    details={"amount": [_amount_text(amount)]},
                )
            minor = minor_value
        signed_real, amount_real, signed_minor = _signed_values(
            transaction_type, amount, minor
        )
        after["amount"] = amount_real
        after["signed_amount"] = signed_real
        after["amount_minor"] = minor
        after["signed_amount_minor"] = signed_minor
        after["currency"] = currency

    if "category_key" in patch:
        category = _resolve_category(
            connection, meta, patch.get("category_key"), kind=transaction_type
        )
        after["category_key"] = category.key
    elif type_changed and before.get("category_key") is not None:
        # The stored category has to belong to the new kind as well.
        _resolve_category(
            connection, meta, before.get("category_key"), kind=transaction_type
        )

    if "merchant" in patch:
        after["merchant"] = _text(patch, "merchant")
    if "note" in patch:
        after["note"] = _text(patch, "note")
    if "project_id" in patch:
        project_id = _project_id(patch)
        if project_id is not None:
            _validate_project(connection, project_id)
        after["project_id"] = project_id

    if "occurred_at" in patch:
        after["timestamp"] = _occurred_at(patch)
    timestamp = str(after["timestamp"])
    _caller_date_time(patch, timestamp)
    after["date"] = timestamp[:10]
    after["time"] = timestamp[11:19]
    after["transaction_type"] = transaction_type

    before_tags = _fetch_tags(connection, int(before["id"]))
    after_tags = before_tags
    if "tag_ids" in patch:
        after_tags = _tag_ids(patch)
        _validate_tags(connection, after_tags)
    return after, before_tags, after_tags


def _ordered_legs(legs: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a two-leg group into ``(out, in)``.

    ``transfer_leg`` is authoritative; a legacy group without it is ordered by
    the sign of ``signed_amount_minor`` (out is negative) and then by id.
    """

    if len(legs) != 2:
        _invalid("id", f"轉帳群組必須剛好兩腿（此群組有 {len(legs)} 腿）")
    out = [leg for leg in legs if leg.get("transfer_leg") == "out"]
    incoming = [leg for leg in legs if leg.get("transfer_leg") == "in"]
    if len(out) == 1 and len(incoming) == 1:
        return dict(out[0]), dict(incoming[0])
    ordered = sorted(
        legs, key=lambda leg: (int(leg.get("signed_amount_minor") or 0), int(leg["id"]))
    )
    return dict(ordered[0]), dict(ordered[1])


def _transfer_patch(
    connection: sqlite3.Connection,
    meta: Metadata,
    legs: Sequence[Mapping[str, Any]],
    patch: Mapping[str, Any],
) -> list[_Change]:
    """Build both after-rows of a transfer group (§7.3.6: both or neither)."""

    before_out, before_in = _ordered_legs(legs)
    transaction_type = str(before_out["transaction_type"])
    if str(before_in["transaction_type"]) != transaction_type:
        _invalid("id", "轉帳兩腿的 transaction_type 不一致")

    # Only resolve the accounts the patch actually names: editing the note of an
    # old transfer must keep working even if one of its accounts was archived.
    from_account = (
        _resolve_account(meta, patch.get("from_account_key"), "from_account_key")
        if "from_account_key" in patch
        else None
    )
    to_account = (
        _resolve_account(meta, patch.get("to_account_key"), "to_account_key")
        if "to_account_key" in patch
        else None
    )
    currency_out = (
        from_account.currency if from_account is not None else str(before_out["currency"])
    )
    currency_in = (
        to_account.currency if to_account is not None else str(before_in["currency"])
    )
    if currency_out != str(before_out["currency"]) and "amount_out" not in patch:
        # A new account brings its own currency; never re-denominate silently.
        if currency_out != currency_in:
            _invalid("amount_out", "換帳戶造成幣別變更，必須提供 amount_out")
    after_out = dict(before_out)
    after_in = dict(before_in)
    if from_account is not None:
        after_out["account_key"] = from_account.key
    if to_account is not None:
        after_in["account_key"] = to_account.key
    after_out["currency"] = currency_out
    after_in["currency"] = currency_in
    if str(after_out["account_key"]) == str(after_in["account_key"]):
        raise errors.WriteError(
            errors.TRANSFER_SAME_ACCOUNT,
            "轉帳的兩個帳戶不可相同",
            details={"to_account_key": [str(after_in["account_key"])]},
        )
    if (
        transaction_type == "credit_card_payment"
        and to_account is not None
        and to_account.group != "credit_card"
    ):
        raise errors.WriteError(
            errors.CARD_PAYMENT_TARGET_NOT_CARD,
            "信用卡費的收款帳戶必須是信用卡",
            details={"to_account_key": [to_account.key]},
        )

    out_moved = "amount_out" in patch or currency_out != str(before_out["currency"])
    in_moved = "amount_in" in patch or currency_in != str(before_in["currency"])
    out_amount: Decimal | None = None
    out_minor = 0
    if out_moved:
        out_amount, out_minor = _parse_amount(
            patch.get("amount_out")
            if "amount_out" in patch
            else _existing_decimal(meta, before_out),
            "amount_out",
            meta.exponent(currency_out),
        )
        after_out["amount"] = _real(out_amount)
        after_out["signed_amount"] = _real(-out_amount)
        after_out["amount_minor"] = out_minor
        after_out["signed_amount_minor"] = -out_minor

    in_amount: Decimal | None = None
    in_minor = 0
    if "amount_in" in patch:
        in_amount, in_minor = _parse_amount(
            patch.get("amount_in"), "amount_in", meta.exponent(currency_in)
        )
    elif in_moved or out_moved:
        if currency_in != currency_out:
            # A cross-currency transfer cannot infer the credited amount.
            _invalid("amount_in", "跨幣別轉帳必須提供 amount_in")
        if out_amount is None:
            out_amount, out_minor = _parse_amount(
                _existing_decimal(meta, before_out),
                "amount_out",
                meta.exponent(currency_out),
            )
        in_amount, in_minor = out_amount, out_minor
    if in_amount is not None:
        after_in["amount"] = _real(in_amount)
        after_in["signed_amount"] = _real(in_amount)
        after_in["amount_minor"] = in_minor
        after_in["signed_amount_minor"] = in_minor

    timestamp = (
        _occurred_at(patch) if "occurred_at" in patch else str(before_out["timestamp"])
    )
    _caller_date_time(patch, timestamp)
    if "occurred_at" in patch:
        for row in (after_out, after_in):
            row["timestamp"] = timestamp
            row["date"] = timestamp[:10]
            row["time"] = timestamp[11:19]
    if "note" in patch:
        note = _text(patch, "note")
        after_out["note"] = note
        after_in["note"] = note

    changes: list[_Change] = []
    for before, after in ((before_out, after_out), (before_in, after_in)):
        tags = _fetch_tags(connection, int(before["id"]))
        changes.append(
            _Change(before=before, before_tags=tags, after=after, after_tags=tags)
        )
    return changes


def _prepare_patch(
    connection: sqlite3.Connection,
    meta: Metadata,
    current: Mapping[str, Any],
    patch: Mapping[str, Any],
) -> list[_Change]:
    if current.get("fee_of_transaction_id") is not None:
        _invalid("id", "手續費請從原轉帳整組修改")
    kind = _row_kind(current)
    if kind == "unsupported":
        _invalid(
            "id",
            f"此交易類型（{current['transaction_type']}）不支援更新；請刪除後重建",
        )
    if kind == "transfer":
        _check_patch_keys(patch, allowed=UPDATE_TRANSFER_KEYS, label="轉帳更新")
        legs = _fetch_group(connection, str(current["transfer_group_id"]))
        if len(legs) != 2:
            _invalid("id", "轉帳群組不是兩腿，拒絕只更新一腿")
        if int(current["id"]) not in {int(leg["id"]) for leg in legs}:
            _invalid("id", "轉帳群組資料不一致")
        changes = _transfer_patch(connection, meta, legs, patch)
        fees = _linked_fees(connection, legs)
        if not fees and ({"fee_amount", "fee_category_key"} & patch.keys()):
            _invalid("fee", "此轉帳沒有手續費；請另記支出")
        for fee in fees:
            fee_patch = {"account_key": changes[0].after["account_key"]}
            for field in ("occurred_at", "note"):
                if field in patch: fee_patch[field] = patch[field]
            if "fee_amount" in patch: fee_patch["amount"] = patch["fee_amount"]
            if "fee_category_key" in patch: fee_patch["category_key"] = patch["fee_category_key"]
            after, before_tags, after_tags = _single_patch(connection, meta, fee, fee_patch)
            changes.append(_Change(before=fee, before_tags=before_tags, after=after, after_tags=after_tags))
        return changes
    _check_patch_keys(patch, allowed=UPDATE_SINGLE_KEYS, label="交易更新")
    after, before_tags, after_tags = _single_patch(connection, meta, current, patch)
    return [
        _Change(
            before=dict(current),
            before_tags=before_tags,
            after=after,
            after_tags=after_tags,
        )
    ]


# ---------------------------------------------------------------------------
# trash helpers (§7.3.4)
# ---------------------------------------------------------------------------
TRASH_COLUMNS: tuple[str, ...] = (
    "id",
    "row_json",
    "idempotency_key",
    "transfer_group_id",
    "date",
    "account_key",
    "deleted_at",
    "deleted_by",
    "delete_reason",
    "purge_after",
)


def _plus_days(stamp: str, days: int) -> str:
    """``stamp + days`` in the same ``+08:00`` literal form as ``now()``."""

    value = datetime.fromisoformat(stamp)
    return (value + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _operation_key(rows: Sequence[Mapping[str, Any]]) -> str:
    """The key a lifecycle raw event is filed under: the group, else the row."""

    for row in rows:
        group = row.get("transfer_group_id")
        if group:
            return str(group)
    return str(rows[0]["idempotency_key"])


def _insert_trash(
    connection: sqlite3.Connection,
    record: Mapping[str, Any],
    *,
    deleted_by: str,
    reason: str | None,
    stamp: str,
    purge_after: str,
) -> None:
    connection.execute(
        "INSERT INTO transactions_trash (id, row_json, idempotency_key,"
        " transfer_group_id, date, account_key, deleted_at, deleted_by,"
        " delete_reason, purge_after) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            int(record["id"]),
            _canonical_json(record),
            str(record["idempotency_key"]),
            record.get("transfer_group_id"),
            str(record["date"]),
            str(record["account_key"]),
            stamp,
            deleted_by,
            reason,
            purge_after,
        ),
    )


def _trash_rows(
    connection: sqlite3.Connection,
    rows: Sequence[Mapping[str, Any]],
    *,
    origin: _Origin,
    reason: str | None,
    stamp: str,
    purge_after: str,
) -> tuple[tuple[int, ...], list[dict[str, Any]]]:
    """Serialize → trash → delete → history, one row at a time (§5.3, §9.3).

    ``row_json.updated_at`` is the deletion's ``now()`` *before* the row is
    serialized, so the trash copy carries an observable change time even though
    the deleted row keeps its ``version`` (§9.3).  Tags travel inside
    ``row_json.tag_ids``; the ``transaction_tags`` rows go away with the row
    through the schema's ``ON DELETE CASCADE``.
    """

    ids: list[int] = []
    pairs: list[dict[str, Any]] = []
    for row in rows:
        record = _record_of(connection, row)
        trashed = dict(record)
        trashed["updated_at"] = stamp
        _insert_trash(
            connection,
            trashed,
            deleted_by=origin.actor,
            reason=reason,
            stamp=stamp,
            purge_after=purge_after,
        )
        connection.execute("DELETE FROM transactions WHERE id = ?", (int(row["id"]),))
        _insert_history(
            connection,
            int(row["id"]),
            action=ACTION_DELETE,
            actor=origin.actor,
            request_id=origin.request_id,
            before=record,
            after=trashed,
            changed=_changed_fields(record, trashed),
            stamp=stamp,
        )
        ids.append(int(row["id"]))
        pairs.append({"before": record, "trash": trashed})
    return tuple(ids), pairs


def _linked_fees(connection, legs):
    out, _ = _ordered_legs(legs)
    rows = connection.execute(f"SELECT {', '.join(TRANSACTION_COLUMNS)} FROM transactions WHERE fee_of_transaction_id=? ORDER BY id", (out["id"],)).fetchall()
    fees = [dict(zip(TRANSACTION_COLUMNS, row)) for row in rows]
    if len(fees)>1: _invalid("fee", "手續費連結不唯一")
    if any(f["transaction_type"]!="expense" or f["account_key"]!=out["account_key"] or f["currency"]!=out["currency"] or f["transfer_group_id"] is not None for f in fees):
        _invalid("fee", "手續費與原轉帳不一致")
    return fees


def _delete_targets(
    connection: sqlite3.Connection, current: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """One row, or the whole two-leg group -- never half a transfer."""

    if current.get("fee_of_transaction_id") is not None:
        parent = _fetch_transaction(connection,int(current["fee_of_transaction_id"]))
        if parent is None: _invalid("fee", "原轉帳不存在")
        return _delete_targets(connection,parent)
    if _row_kind(current) != "transfer":
        return [dict(current)]
    group = str(current.get("transfer_group_id") or "")
    if not group:
        _invalid("id", "轉帳列缺少 transfer_group_id，拒絕只刪一腿")
    legs = _fetch_group(connection, group)
    _ordered_legs(legs)
    if int(current["id"]) not in {int(leg["id"]) for leg in legs}:
        _invalid("id", "轉帳群組資料不一致")
    return legs + _linked_fees(connection, legs)


def _fetch_trash_row(
    connection: sqlite3.Connection, transaction_id: int
) -> dict[str, Any] | None:
    row = connection.execute(
        f"SELECT {', '.join(TRASH_COLUMNS)} FROM transactions_trash WHERE id = ?",
        (transaction_id,),
    ).fetchone()
    if row is None:
        return None
    return dict(zip(TRASH_COLUMNS, row))


def _trash_targets(
    connection: sqlite3.Connection, row: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The trash rows one restore puts back: the row, or its whole group."""

    group = row.get("transfer_group_id")
    record = _decode_trash(row)
    if record.get("fee_of_transaction_id") is not None:
        parent = _fetch_trash_row(connection,int(record["fee_of_transaction_id"]))
        if parent is None: _invalid("fee", "原轉帳不在最近刪除")
        return _trash_targets(connection,parent)
    if not group:
        return [dict(row)]
    rows = connection.execute(
        f"SELECT {', '.join(TRASH_COLUMNS)} FROM transactions_trash"
        " WHERE transfer_group_id = ? ORDER BY id",
        (str(group),),
    ).fetchall()
    targets = [dict(zip(TRASH_COLUMNS, value)) for value in rows]
    out, _ = _ordered_legs([_decode_trash(value) for value in targets])
    extra = connection.execute(f"SELECT {', '.join(TRASH_COLUMNS)} FROM transactions_trash WHERE json_extract(row_json,'$.fee_of_transaction_id')=? ORDER BY id", (out["id"],)).fetchall()
    if len(extra)>1: _invalid("fee", "手續費連結不唯一")
    targets.extend(dict(zip(TRASH_COLUMNS, value)) for value in extra)
    return targets


def _decode_trash(row: Mapping[str, Any]) -> dict[str, Any]:
    """The authoritative row copy inside ``row_json``, validated (§7.3.4)."""

    try:
        record = json.loads(str(row["row_json"]))
    except (TypeError, ValueError):
        _invalid("row_json", "垃圾桶資料無法解析")
    if not isinstance(record, dict):
        _invalid("row_json", "垃圾桶資料格式錯誤")
    missing = sorted(RESTORE_REQUIRED_COLUMNS - set(record))
    if missing:
        _invalid("row_json", f"垃圾桶資料缺少必要欄位：{', '.join(missing)}")
    if isinstance(record["id"], bool) or not isinstance(record["id"], int):
        _invalid("row_json", "垃圾桶資料的 id 格式錯誤")
    if int(record["id"]) != int(row["id"]):
        _invalid("row_json", "垃圾桶資料的 id 與記錄不一致")
    key = record["idempotency_key"]
    if not isinstance(key, str) or not key.strip():
        _invalid("row_json", "垃圾桶資料缺少 idempotency_key")
    return record


def _check_restore_conflicts(
    connection: sqlite3.Connection, rows: Sequence[Mapping[str, Any]]
) -> None:
    """§7.3.4: an occupied id or ``idempotency_key`` is ``RESTORE_CONFLICT``."""

    for row in rows:
        record = _decode_trash(row)
        occupant = connection.execute(
            f"SELECT {', '.join(TRANSACTION_COLUMNS)} FROM transactions"
            " WHERE id = ? OR idempotency_key = ? ORDER BY id LIMIT 1",
            (int(row["id"]), str(record["idempotency_key"])),
        ).fetchone()
        if occupant is None:
            continue
        current = dict(zip(TRANSACTION_COLUMNS, occupant))
        if int(current["id"]) == int(row["id"]):
            message = "無法還原：原交易 id 已被新的交易占用"
        else:
            message = "無法還原：原 idempotency_key 已被新的交易占用"
        raise _restore_conflict(_record_of(connection, current), message)


def _restore_real(value: object, field: str) -> float:
    """Turn the stored decimal text back into the exact same REAL."""

    if isinstance(value, bool):
        _invalid(field, "垃圾桶資料的金額格式錯誤")
    if isinstance(value, float):
        return value
    if isinstance(value, int):
        return float(value)
    if isinstance(value, str):
        try:
            decimal = Decimal(value.strip())
        except (ArithmeticError, ValueError):
            _invalid(field, "垃圾桶資料的金額格式錯誤")
        if not decimal.is_finite():
            _invalid(field, "垃圾桶資料的金額必須是有限數值")
        return float(decimal)
    _invalid(field, "垃圾桶資料的金額格式錯誤")


def _insert_restored_row(
    connection: sqlite3.Connection, record: Mapping[str, Any]
) -> None:
    columns = [column for column in TRANSACTION_COLUMNS if column in record]
    values = [
        _restore_real(record[column], column)
        if column in REAL_COLUMNS and record[column] is not None
        else record[column]
        for column in columns
    ]
    connection.execute(
        f"INSERT INTO transactions ({', '.join(columns)})"
        f" VALUES ({', '.join('?' for _ in columns)})",
        values,
    )


# ---------------------------------------------------------------------------
# bulk argument handling
# ---------------------------------------------------------------------------
def _bulk_ids(value: object) -> tuple[int, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        _invalid("ids", "ids 必須是陣列")
    if not value:
        _invalid("ids", "ids 不可為空")
    result: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item < 1:
            _invalid("ids", "ids 只能包含正整數")
        if item not in result:
            result.append(item)
    if len(result) > BULK_LIMIT:
        _invalid("ids", f"bulk 一次最多 {BULK_LIMIT} 筆")
    return tuple(result)


def _bulk_rows(
    connection: sqlite3.Connection, ids: Sequence[int]
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    missing: list[int] = []
    for transaction_id in ids:
        row = _fetch_transaction(connection, transaction_id)
        if row is None:
            missing.append(transaction_id)
        else:
            rows.append(row)
    if missing:
        raise errors.WriteError(
            errors.NOT_FOUND,
            "找不到這些交易",
            details={"ids": [str(value) for value in missing]},
        )
    return rows


# ---------------------------------------------------------------------------
# public lifecycle operations
# ---------------------------------------------------------------------------
def update_transaction(
    connection: sqlite3.Connection,
    transaction_id: int,
    payload: Mapping[str, Any],
    *,
    now: datetime | str | None = None,
    origin: Mapping[str, Any] | None = None,
    locked_guard: Callable[[sqlite3.Connection], None] | None = None,
    before_commit: Callable[[], None] | None = None,
) -> UpdateResult:
    """Update one transaction under the optimistic lock (§7.3.3, §9.3).

    ``payload`` is ``{"expected_version": int, "patch": {...}}``.  A transfer
    leg is patched through ``amount_out`` / ``amount_in`` / ``from``/``to``
    account keys; the whole group is rewritten in one transaction and both
    versions move by one, so no client can ever see a half-updated transfer.
    """

    data = _mapping(payload)
    tx_id = _transaction_id(transaction_id)
    expected = _expected_version(data.get("expected_version"))
    patch = _patch_of(data.get("patch"))
    stamp = _stamp_now(now)
    org = _origin_or_core(origin)

    # ---- phase 1: every refusal that can be decided without the write lock ----
    current = _fetch_transaction(connection, tx_id)
    if current is None:
        raise _no_transaction(tx_id)
    meta = _metadata(connection)
    changes = _prepare_patch(connection, meta, current, patch)
    _check_versions(
        connection, [change.before for change in changes], expected, addressed=current
    )

    # ---- phase 2: authoritative re-check, write, audit, commit ----
    _begin(connection)
    try:
        if locked_guard is not None:
            locked_guard(connection)
        meta = _metadata(connection)
        ids = [int(change.before["id"]) for change in changes]
        _refuse_if_unsupported(connection, meta, ids=ids)
        reread: list[dict[str, Any]] = []
        for value in ids:
            row = _fetch_transaction(connection, value)
            if row is None:
                raise _no_transaction(tx_id)
            reread.append(row)
        subject = next(row for row in reread if int(row["id"]) == tx_id)
        _check_versions(connection, reread, expected, addressed=subject)
        for change, row in zip(changes, reread):
            change.after["version"] = _version_of(row) + 1
            change.after["updated_at"] = stamp
        applied = _apply_changes(
            connection, changes, action=ACTION_UPDATE, origin=org, stamp=stamp
        )
        raw_event_id = _insert_raw_event(
            connection,
            key=_operation_key(reread),
            source=org.source,
            event_type=EVENT_TYPE_UPDATE,
            payload={
                "operation": "update_transaction",
                "request_id": org.request_id,
                "source": org.source,
                "client": org.client,
                "actor": org.actor,
                "expected_version": expected,
                "patch": _jsonable(patch),
                "before": [
                    _record(change.before, change.before_tags) for change in changes
                ],
                "after": [
                    _record(change.after, change.after_tags) for change in changes
                ],
            },
            stamp=stamp,
        )
        _refuse_if_unsupported(connection, meta, ids=ids)
        if before_commit is not None:
            before_commit()
        connection.commit()
        changed = tuple(sorted({field for _, fields in applied for field in fields}))
        return UpdateResult(
            ids=tuple(int(row["id"]) for row in reread),
            version=max(_version_of(change.after) for change in changes),
            changed_fields=changed,
            raw_event_id=raw_event_id,
        )
    except BaseException as exc:
        _rollback(connection)
        mapped = _map_failure(exc)
        if mapped is exc:
            raise
        raise mapped from exc


def delete_transaction(
    connection: sqlite3.Connection,
    transaction_id: int,
    *,
    expected_version: object,
    reason: str | None = None,
    now: datetime | str | None = None,
    origin: Mapping[str, Any] | None = None,
    locked_guard: Callable[[sqlite3.Connection], None] | None = None,
    before_commit: Callable[[], None] | None = None,
) -> DeleteResult:
    """Soft-delete one transaction (or both legs of a transfer) into the trash.

    The whole row -- tags included -- is serialised into
    ``transactions_trash.row_json`` under its original id, ``purge_after`` is
    exactly 30 days after the single ``now()`` of this request, and the row
    leaves ``transactions`` in the same ``BEGIN IMMEDIATE`` transaction.
    """

    tx_id = _transaction_id(transaction_id)
    expected = _expected_version(expected_version)
    reason_text = _reason(reason)
    stamp = _stamp_now(now)
    org = _origin_or_core(origin)

    current = _fetch_transaction(connection, tx_id)
    if current is None:
        raise _no_transaction(tx_id)
    targets = _delete_targets(connection, current)
    _check_versions(connection, targets, expected, addressed=current)
    purge_after = _plus_days(stamp, TRASH_RETENTION_DAYS)

    _begin(connection)
    try:
        if locked_guard is not None:
            locked_guard(connection)
        meta = _metadata(connection)
        ids = [int(row["id"]) for row in targets]
        _refuse_if_unsupported(connection, meta, ids=ids)
        reread: list[dict[str, Any]] = []
        for value in ids:
            row = _fetch_transaction(connection, value)
            if row is None:
                raise _no_transaction(tx_id)
            reread.append(row)
        subject = next(row for row in reread if int(row["id"]) == tx_id)
        _check_versions(connection, reread, expected, addressed=subject)
        trashed_ids, pairs = _trash_rows(
            connection,
            reread,
            origin=org,
            reason=reason_text,
            stamp=stamp,
            purge_after=purge_after,
        )
        raw_event_id = _insert_raw_event(
            connection,
            key=_operation_key(reread),
            source=org.source,
            event_type=EVENT_TYPE_DELETE,
            payload={
                "operation": "delete_transaction",
                "request_id": org.request_id,
                "source": org.source,
                "client": org.client,
                "actor": org.actor,
                "expected_version": expected,
                "reason": reason_text,
                "purge_after": purge_after,
                "deleted": pairs,
            },
            stamp=stamp,
        )
        _refuse_if_unsupported(connection, meta, ids=ids)
        if before_commit is not None:
            before_commit()
        connection.commit()
        return DeleteResult(
            ids=trashed_ids,
            deleted_at=stamp,
            purge_after=purge_after,
            raw_event_id=raw_event_id,
        )
    except BaseException as exc:
        _rollback(connection)
        mapped = _map_failure(exc)
        if mapped is exc:
            raise
        raise mapped from exc


def restore_transaction(
    connection: sqlite3.Connection,
    transaction_id: int,
    *,
    now: datetime | str | None = None,
    origin: Mapping[str, Any] | None = None,
    locked_guard: Callable[[sqlite3.Connection], None] | None = None,
    before_commit: Callable[[], None] | None = None,
) -> RestoreResult:
    """Put a trashed row back under its original id (§7.3.4, §9.3).

    ``version`` becomes the deleted row's version + 1, so a client still
    holding the pre-delete version cannot overwrite the restored row.  An
    occupied id or ``idempotency_key`` is ``RESTORE_CONFLICT`` and nothing is
    written.  A trashed transfer is restored as a whole.
    """

    tx_id = _transaction_id(transaction_id)
    stamp = _stamp_now(now)
    org = _origin_or_core(origin)

    trash_row = _fetch_trash_row(connection, tx_id)
    if trash_row is None:
        raise _no_trash(tx_id)
    targets = _trash_targets(connection, trash_row)
    _check_restore_conflicts(connection, targets)

    _begin(connection)
    try:
        if locked_guard is not None:
            locked_guard(connection)
        meta = _metadata(connection)
        ids = [int(row["id"]) for row in targets]
        _refuse_if_unsupported(connection, meta, ids=ids)
        reread: list[dict[str, Any]] = []
        for value in ids:
            row = _fetch_trash_row(connection, value)
            if row is None:
                raise _no_trash(tx_id)
            reread.append(row)
        _check_restore_conflicts(connection, reread)
        restored: list[dict[str, Any]] = []
        for row in reread:
            record = _decode_trash(row)
            after = dict(record)
            after["version"] = _version_of(record) + 1
            after["updated_at"] = stamp
            _insert_restored_row(connection, after)
            _insert_tags(connection, int(after["id"]), tuple(record.get("tag_ids") or ()))
            connection.execute(
                "DELETE FROM transactions_trash WHERE id = ?", (int(row["id"]),)
            )
            _insert_history(
                connection,
                int(after["id"]),
                action=ACTION_RESTORE,
                actor=org.actor,
                request_id=org.request_id,
                before=record,
                after=after,
                changed=_changed_fields(record, after),
                stamp=stamp,
            )
            restored.append(after)
        raw_event_id = _insert_raw_event(
            connection,
            key=_operation_key(restored),
            source=org.source,
            event_type=EVENT_TYPE_RESTORE,
            payload={
                "operation": "restore_transaction",
                "request_id": org.request_id,
                "source": org.source,
                "client": org.client,
                "actor": org.actor,
                "restored": restored,
            },
            stamp=stamp,
        )
        _refuse_if_unsupported(connection, meta, ids=ids)
        if before_commit is not None:
            before_commit()
        connection.commit()
        return RestoreResult(
            ids=tuple(int(record["id"]) for record in restored),
            version=max(_version_of(record) for record in restored),
            raw_event_id=raw_event_id,
        )
    except BaseException as exc:
        _rollback(connection)
        mapped = _map_failure(exc)
        if mapped is exc:
            raise
        raise mapped from exc


def bulk_update(
    connection: sqlite3.Connection,
    ids: Sequence[int],
    patch: Mapping[str, Any],
    *,
    now: datetime | str | None = None,
    origin: Mapping[str, Any] | None = None,
) -> BulkResult:
    """Apply one narrow patch to many transactions, all or nothing (§7.3.7).

    Only ``category_key`` / ``account_key`` / ``tag_ids_add`` /
    ``tag_ids_remove`` / ``project_id`` may be patched; anything else is a
    ``VALIDATION_ERROR``.  The request is capped at :data:`BULK_LIMIT` ids and
    runs as a single ``BEGIN IMMEDIATE`` transaction, so one failing row leaves
    every row -- and every count -- exactly as it was.
    """

    target_ids = _bulk_ids(ids)
    data = _mapping(patch)
    unknown = sorted(set(data) - BULK_PATCH_KEYS)
    if unknown:
        raise errors.WriteError(
            errors.VALIDATION_ERROR,
            "bulk_update 只允許 category_key、account_key、tag_ids_add、"
            "tag_ids_remove、project_id",
            details={key: ["不允許批次修改"] for key in unknown},
        )
    if not data:
        _invalid("patch", "patch 不可為空")
    stamp = _stamp_now(now)
    org = _origin_or_core(origin)

    # ---- phase 1: resolve every reference before the write lock ----
    meta = _metadata(connection)
    rows = _bulk_rows(connection, target_ids)
    add = _tag_list(data.get("tag_ids_add"), "tag_ids_add")
    remove = set(_tag_list(data.get("tag_ids_remove"), "tag_ids_remove"))
    if add:
        _validate_tags(connection, add)
    project_id: str | None = None
    if "project_id" in data:
        project_id = _project_id(data)
        if project_id is not None:
            _validate_project(connection, project_id)

    changes: list[_Change] = []
    for row in rows:
        if _row_kind(row) != "single":
            _invalid("ids", "批次更新只支援 expense／income；轉帳請逐筆更新")
        after = dict(row)
        if "category_key" in data:
            category = _resolve_category(
                connection,
                meta,
                data.get("category_key"),
                kind=str(row["transaction_type"]),
            )
            after["category_key"] = category.key
        if "account_key" in data:
            account = _resolve_account(meta, data.get("account_key"), "account_key")
            if account.currency != str(row["currency"]):
                _invalid("account_key", "幣別必須等於帳戶幣別")
            after["account_key"] = account.key
        if "project_id" in data:
            after["project_id"] = project_id
        before_tags = _fetch_tags(connection, int(row["id"]))
        after_tags = before_tags
        if add or remove:
            merged = [tag for tag in before_tags if tag not in remove]
            for tag in add:
                if tag not in merged:
                    merged.append(tag)
            if len(merged) > TAG_LIMIT:
                _invalid("tag_ids_add", f"標籤不可超過 {TAG_LIMIT} 個")
            after_tags = tuple(merged)
        changes.append(
            _Change(
                before=row,
                before_tags=before_tags,
                after=after,
                after_tags=after_tags,
            )
        )

    # ---- phase 2: one transaction for the whole block ----
    _begin(connection)
    try:
        meta = _metadata(connection)
        applied_ids = [int(change.before["id"]) for change in changes]
        _refuse_if_unsupported(connection, meta, ids=applied_ids)
        for change in changes:
            row = _fetch_transaction(connection, int(change.before["id"]))
            if row is None:
                raise _no_transaction(int(change.before["id"]))
            change.after["version"] = _version_of(row) + 1
            change.after["updated_at"] = stamp
        applied = _apply_changes(
            connection, changes, action=ACTION_UPDATE, origin=org, stamp=stamp
        )
        _insert_raw_event(
            connection,
            key=f"bulk:{org.request_id}",
            source=org.source,
            event_type=EVENT_TYPE_UPDATE,
            payload={
                "operation": "bulk_update",
                "request_id": org.request_id,
                "source": org.source,
                "client": org.client,
                "actor": org.actor,
                "ids": list(applied_ids),
                "patch": _jsonable(data),
            },
            stamp=stamp,
        )
        _refuse_if_unsupported(connection, meta, ids=applied_ids)
        connection.commit()
        return BulkResult(
            action="update",
            affected=len(applied),
            ids=tuple(value for value, _ in applied),
        )
    except BaseException as exc:
        _rollback(connection)
        mapped = _map_failure(exc)
        if mapped is exc:
            raise
        raise mapped from exc


def bulk_delete(
    connection: sqlite3.Connection,
    ids: Sequence[int],
    *,
    reason: str | None = None,
    now: datetime | str | None = None,
    origin: Mapping[str, Any] | None = None,
) -> BulkResult:
    """Soft-delete many transactions in one transaction, all or nothing (§7.3.7).

    A transfer leg brings its whole group: an id that belongs to a group
    deletes both legs, so a bulk request cannot leave half a transfer behind.
    """

    target_ids = _bulk_ids(ids)
    reason_text = _reason(reason)
    stamp = _stamp_now(now)
    org = _origin_or_core(origin)

    rows = _bulk_rows(connection, target_ids)
    expanded: list[dict[str, Any]] = []
    seen: set[int] = set()
    for row in rows:
        group = row.get("transfer_group_id")
        group_rows = _fetch_group(connection, str(group)) if group else [row]
        if group:
            _ordered_legs(group_rows)
        for item in group_rows:
            if int(item["id"]) not in seen:
                seen.add(int(item["id"]))
                expanded.append(item)
    purge_after = _plus_days(stamp, TRASH_RETENTION_DAYS)

    _begin(connection)
    try:
        meta = _metadata(connection)
        ids_all = [int(row["id"]) for row in expanded]
        _refuse_if_unsupported(connection, meta, ids=ids_all)
        reread: list[dict[str, Any]] = []
        for value in ids_all:
            row = _fetch_transaction(connection, value)
            if row is None:
                raise _no_transaction(value)
            reread.append(row)
        trashed_ids, pairs = _trash_rows(
            connection,
            reread,
            origin=org,
            reason=reason_text,
            stamp=stamp,
            purge_after=purge_after,
        )
        _insert_raw_event(
            connection,
            key=f"bulk:{org.request_id}",
            source=org.source,
            event_type=EVENT_TYPE_DELETE,
            payload={
                "operation": "bulk_delete",
                "request_id": org.request_id,
                "source": org.source,
                "client": org.client,
                "actor": org.actor,
                "ids": list(ids_all),
                "reason": reason_text,
                "purge_after": purge_after,
                "deleted": pairs,
            },
            stamp=stamp,
        )
        _refuse_if_unsupported(connection, meta, ids=ids_all)
        connection.commit()
        return BulkResult(
            action="delete", affected=len(trashed_ids), ids=trashed_ids
        )
    except BaseException as exc:
        _rollback(connection)
        mapped = _map_failure(exc)
        if mapped is exc:
            raise
        raise mapped from exc

