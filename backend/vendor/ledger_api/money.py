"""Decimal money helpers.

All amounts leave the API as plain decimal strings.  Transaction amounts are
derived from ``*_minor`` integers so the string and the minor unit can never
disagree; REAL columns are converted through ``Decimal(str(value))`` and
quantised to the currency's exponent.
"""

from __future__ import annotations

import re
from decimal import (
    ROUND_CEILING,
    ROUND_FLOOR,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    Decimal,
    InvalidOperation,
    localcontext,
)

DECIMAL_RE = re.compile(r"^\d+(?:\.\d+)?$")

#: R7 §1: the one distance tolerance, shared by the integrity audit and every
#: read path.  A stored REAL is accepted as ``n`` minor units when
#: ``diff = |scaled - n|`` is below :data:`FLOAT_MINOR_MAX_DIFF` **and**
#: ``diff <= max(FLOAT_MINOR_ABS_TOLERANCE, |scaled| *
#: FLOAT_MINOR_REL_TOLERANCE)``; nothing may implement its own copy.  It is a
#: distance budget, not a source judgement: the formula cannot tell a float
#: representation error from a genuine fraction (R8 §1B).
FLOAT_MINOR_ABS_TOLERANCE = Decimal("1e-9")
FLOAT_MINOR_REL_TOLERANCE = Decimal("1e-12")

#: R7 §1: the hard cap, and it takes priority over the tolerance.  The
#: relative term grows with magnitude and is wider than half a minor once
#: ``|scaled| >= 5e11``, so on its own it admitted ``1e15 + 0.5`` (tolerance
#: 1000) as a whole minor -- the R7 P1.  A diff of exactly ``0.5`` is out.
FLOAT_MINOR_MAX_DIFF = Decimal("0.5")

# SQLite stores INTEGER (and computes SUM) in signed 64-bit.  R8 §1A freezes
# the transaction/audit cap as an *absolute* one: ``abs(nearest) <=
# SQLITE_INT_MAX``.  The negative end of SQLite's asymmetric range (-2**63) is
# therefore rejected too.  The snapshot path passes ``int64=False`` and keeps
# the full value.
SQLITE_INT_MAX = 2**63 - 1

# Currencies seeded by the v2 migration; used only when a currency row is
# missing (e.g. an old transaction with a code that predates the currencies
# table).  Unknown codes default to 2 decimals.
DEFAULT_EXPONENTS: dict[str, int] = {
    "TWD": 2,
    "USD": 2,
    "EUR": 2,
    "JPY": 0,
    "USDT": 6,
    "BTC": 8,
    "ETH": 8,
}


def exponent_for(code: str, exponents: dict[str, int] | None = None) -> int:
    if exponents and code in exponents:
        return exponents[code]
    return DEFAULT_EXPONENTS.get(code.upper(), 2)


def _plain(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("", "-0", "-0.0"):
        return "0"
    return text


def _precision_for(value: Decimal, exponent: int) -> int:
    """Decimal precision that can hold ``value * 10**exponent`` exactly.

    The default context (28 digits) silently rounds a large coefficient, and
    ``quantize`` raises ``InvalidOperation`` once the result needs more digits
    than the context allows - which is exactly how a 1e27 snapshot used to be
    rendered as ``0`` (review t_c69a35ec P1-5).
    """

    digits = len(value.as_tuple().digits)
    # ``adjusted()`` is the position of the most significant digit: quantising
    # 1E+27 to 2 decimals needs 30 coefficient digits even though the stored
    # coefficient has only one.
    return max(28, digits + abs(int(exponent)) + 2, value.adjusted() + abs(int(exponent)) + 3)


def _scaled(value: Decimal, exponent: int) -> Decimal:
    """``value * 10**-exponent`` without a silent context round."""

    with localcontext() as ctx:
        ctx.prec = _precision_for(value, exponent)
        return value.scaleb(-int(exponent))


def _real_decimal(value: object) -> Decimal | None:
    """Exact decimal for a stored REAL/INTEGER/TEXT amount, or ``None``.

    ``Decimal(str(value))`` is the shortest decimal that round-trips to the
    stored float; no float arithmetic follows.  Non-finite values have no
    Money representation and fail closed.
    """

    if value is None:
        return None
    try:
        decimal = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return decimal if decimal.is_finite() else None


def exact_minor(
    minor: int | None, real_value: object, exponent: int, *, int64: bool = True
) -> int | None:
    """Exact minor units for a row whose ``*_minor`` may be NULL.

    R4 §2 P1-4: every read path resolves a NULL minor through this one
    function.  R7 §1: a REAL amount is scaled by the currency's exponent and
    accepted as the nearest integer minor only when ``diff < 0.5`` **and**
    ``diff <= max(1e-9, |scaled| * 1e-12)``; both judgements live in
    :func:`nearest_minor`, and the audit's I2 uses this same function, so the
    supported range and the read path cannot disagree.

    With ``int64=True`` (the default, used for transaction minor amounts) the
    result must also satisfy ``abs(value) <= SQLITE_INT_MAX`` -- the frozen
    absolute cap (R8 §1A), which rejects both ``-2**63`` and ``2**63`` even
    though SQLite's signed range includes the negative end.  ``*_minor``
    columns and ``SUM`` are signed 64-bit, and returning a Python int outside
    that range from the ``ledger_minor`` SQL function raises ``DataError`` and
    turns every read into a 500, so it fails closed consistently.
    Snapshot balances are not stored as minor units and are summed in Python,
    so ``snapshot_minor`` passes ``int64=False`` to keep a huge snapshot value
    (that path has no absolute cap).
    """

    if minor is not None:
        value = int(minor)
        return value if not int64 or abs(value) <= SQLITE_INT_MAX else None
    value = nearest_minor(real_value, exponent)
    if value is None:
        return None
    return value if not int64 or abs(value) <= SQLITE_INT_MAX else None


def float_minor_tolerance(scaled: Decimal) -> Decimal:
    """R7 §1: ``max(1e-9, |scaled| * 1e-12)`` -- the tolerance term only.

    ``scaled`` is the stored amount already multiplied by ``10**exponent``.
    The relative term grows with magnitude; the absolute term keeps small
    values honest.  This is a distance budget, not a judgement about where the
    distance came from: a genuine large fraction can be inside it and the
    formula cannot tell that apart from a float representation error
    (R8 §1B).

    This value is **never the decision by itself**: past ``|scaled| >= 5e11``
    it exceeds half a minor, so :func:`nearest_minor` applies
    :data:`FLOAT_MINOR_MAX_DIFF` first and the tolerance second, in the same
    function.  Callers must not treat this as "the" acceptance rule.
    """

    return max(FLOAT_MINOR_ABS_TOLERANCE, abs(scaled) * FLOAT_MINOR_REL_TOLERANCE)


def nearest_minor(value: object, exponent: int) -> int | None:
    """Nearest integer minor for a stored amount, or ``None`` outside the range.

    This is the single implementation of the R7 §1 boundary:

    ``scaled = Decimal(str(value)) * 10**exponent``,
    ``diff = |scaled - round(scaled)|`` and both judgements happen here:

    1. ``diff < FLOAT_MINOR_MAX_DIFF`` (0.5) -- the hard cap, applied first;
       a half minor or more is always rejected, whatever the tolerance says.
    2. ``diff <= float_minor_tolerance(scaled)`` -- the distance budget.  It
       cannot tell a float representation error from a genuine fraction, so a
       large genuine fraction can pass and be rounded to the nearest integer.

    A tolerance capped at 0.5 elsewhere would accept a diff of exactly 0.5, so
    the comparison has to be this one.  No int64 cap here --
    :func:`exact_minor` applies it, and the snapshot path deliberately does
    not.
    """

    decimal = _real_decimal(value)
    if decimal is None:
        return None
    try:
        with localcontext() as ctx:
            ctx.prec = _precision_for(decimal, exponent)
            scaled = decimal.scaleb(int(exponent))
            nearest = scaled.to_integral_value(rounding=ROUND_HALF_UP)
            difference = abs(scaled - nearest)
            tolerance = float_minor_tolerance(scaled)
    except InvalidOperation:  # pragma: no cover - precision is pre-sized
        return None
    if difference >= FLOAT_MINOR_MAX_DIFF:
        # R7 §1: the hard cap wins over the (magnitude-growing) tolerance.
        return None
    if difference > tolerance:
        return None
    return int(nearest)


def format_amount(minor: int | None, real_value: object, exponent: int) -> str:
    """Render one transaction amount without ever inventing a number.

    Exact minor units (given or derived) use the currency's own exponent.
    A value that cannot be represented exactly is shown as the exact stored
    decimal - never rounded and never 0, because 0 would be a wrong amount.
    """

    if minor is not None:
        return format_minor(int(minor), exponent)
    decimal = _real_decimal(real_value)
    if decimal is None:
        return "0"  # unreachable for schema-valid rows (amount is NOT NULL)
    resolved = exact_minor(None, real_value, exponent)
    if resolved is not None:
        return format_minor(resolved, exponent)
    return _plain(decimal)


def format_minor(minor: int | None, exponent: int) -> str:
    if minor is None:
        return "0"
    return _plain(_scaled(Decimal(int(minor)), exponent))


def format_real(value: float | int | str | None, exponent: int) -> str | None:
    """Render a REAL face value, or ``None`` when it has no Money form.

    A huge but schema-legal value is quantised with enough precision instead
    of collapsing to ``0``; a non-finite value is not representable at all and
    the caller must fail closed rather than show a fabricated amount
    (review t_c69a35ec P1-5).
    """

    decimal = _real_decimal(value)
    if decimal is None:
        return None if value is None else None
    quantum = Decimal(1).scaleb(-int(exponent))
    try:
        with localcontext() as ctx:
            ctx.prec = _precision_for(decimal, exponent)
            decimal = decimal.quantize(quantum, rounding=ROUND_HALF_EVEN)
    except InvalidOperation:
        return None
    return _plain(decimal)


def format_decimal(value: Decimal, exponent: int = 2) -> str:
    quantum = Decimal(1).scaleb(-int(exponent))
    with localcontext() as ctx:
        ctx.prec = _precision_for(value, exponent)
        return _plain(value.quantize(quantum, rounding=ROUND_HALF_EVEN))


def divide_minor(minor: int, divisor: int, exponent: int) -> str:
    """Render ``minor / divisor`` with a single quantisation at the end.

    ``minor // divisor`` divides *before* the currency's precision is applied,
    so a fraction of a minor unit is discarded (0.20 TWD over 30 days became
    ``0`` instead of ``0.01``) and a negative value is rounded toward minus
    infinity.  The division therefore happens in :class:`Decimal` and the
    result is quantised exactly once, by the same ``ROUND_HALF_EVEN`` quantum
    that :func:`format_decimal` uses, so every derived amount follows the
    frozen decimal rule (TECH-SPEC §6, LEDGER-1C review ``t_e99b40fb`` P1-4).

    ``divisor`` may not be zero: callers guard the "no elapsed days" case and
    must decide what the empty period means, rather than receive a fabricated
    ``0`` from here.
    """

    if int(divisor) == 0:
        raise ZeroDivisionError("divide_minor: divisor must not be zero")
    value = Decimal(int(minor))
    with localcontext() as ctx:
        # Enough digits that the quotient is exact whenever it can be: the
        # final quantise must see the true value, not a context-rounded one.
        ctx.prec = max(28, len(str(abs(int(minor)))) + abs(int(exponent)) + 20)
        face = (value / Decimal(int(divisor))).scaleb(-int(exponent))
    return format_decimal(face, exponent)


def amount_face_value(
    minor: int | None,
    real_value: float | int | None,
    exponent: int,
) -> Decimal:
    """Exact decimal face value of one transaction amount.

    ``sort=amount`` must order by the number the API displays, not by the raw
    minor integer: the same minor value means different amounts in currencies
    with different exponents (JPY 100 is ``100``, TWD 100 is ``1``).  No
    conversion or addition happens here - each row keeps its own currency.

    The key is built by :func:`exact_minor`, the same fallback every other read
    path uses, so ordering, the cursor and the rendered amount can never
    disagree.  An unrepresentable residual keeps its exact decimal value.
    """

    resolved = exact_minor(minor, real_value, exponent)
    if resolved is not None:
        return abs(_scaled(Decimal(resolved), exponent))
    decimal = _real_decimal(real_value)
    return abs(decimal) if decimal is not None else Decimal(0)


def format_face_value(value: Decimal) -> str:
    """Canonical plain decimal string for an amount sort key.

    The string round-trips through :class:`Decimal` exactly, so a cursor can
    carry it and the next page compares with the same key that sorted the row.
    """

    return _plain(value)


def parse_positive_decimal(text: str, field: str) -> Decimal:
    """Parse a user-supplied non-negative decimal (min / max filters)."""

    value = text.strip()
    if not DECIMAL_RE.match(value):
        raise ValueError(f"{field} 必須是非負數")
    try:
        return Decimal(value)
    except InvalidOperation as exc:  # pragma: no cover - regex already guards
        raise ValueError(f"{field} 必須是非負數") from exc


def to_minor_exact(value: Decimal, exponent: int, *, lower: bool) -> int:
    """Convert a bound to a minor unit without letting rounding hide rows.

    ``amount_minor >= value * 10**exp``: rounding the bound *up* is safe for a
    lower bound, rounding it down is safe for an upper bound.
    """

    scaled = value.scaleb(int(exponent))
    rounding = ROUND_CEILING if lower else ROUND_FLOOR
    return int(scaled.to_integral_value(rounding=rounding))
