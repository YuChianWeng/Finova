"""Path classification shared by the API guard and the SPA fallback.

Two operations are deliberately kept apart:

* **Classification** (this module) answers one question: *does this request
  address the API?*  It may normalise aggressively — percent-decode up to
  :data:`MAX_DECODE_ROUNDS` rounds and collapse duplicate slashes — because a
  request that *addresses* the API must never receive the SPA's HTML shell.
* **File resolution** (:mod:`ledger_api.static`) never normalises: dot segments,
  empty segments, backslashes and NUL stay refusals, and its decoder runs
  exactly once.  Sharing one normaliser between a route guard and a static
  resolver is how traversal bugs get reintroduced, so the guard calls this
  module and the file-opening path never does.

The guard can only add refusals.  A path counts as API when *any* decoded,
slash-collapsed form addresses the API surface — the raw form, the once-decoded
form, or the twice-decoded form — so ``%61pi`` and ``%2561pi`` cannot dodge it.
A path that is still percent-decodable after :data:`MAX_DECODE_ROUNDS` rounds is
refused as well (fail closed): a bounded loop must not become a bypass.

Dot segments are **not** collapsed here.  ``/finance/x/../api/y`` stays a
non-API path and the static resolver rejects it with its own resource 404; a
normaliser that resolves ``..`` for classification is the first half of a
traversal bug.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote

#: Bound on the decode loop.  Three rounds cover ``%61pi`` (one), ``%2561pi``
#: (two) and their slash-encoded combinations; a form that still decodes after
#: the bound is refused instead of being trusted.
MAX_DECODE_ROUNDS = 3

API_PREFIX = "/api"
LEDGER_PREFIX = "/api/ledger"
FINANCE_PREFIX = "/finance"
FINANCE_API_PREFIX = "/finance/api"


def _collapse(path: str) -> str:
    """Collapse every run of ``/`` into a single slash (classification only)."""

    if "//" not in path:
        return path
    out: list[str] = []
    previous_slash = False
    for character in path:
        if character == "/":
            if previous_slash:
                continue
            previous_slash = True
        else:
            previous_slash = False
        out.append(character)
    return "".join(out)


def _decode(raw: str) -> str | None:
    """Percent-decode once; ``None`` for bytes that are not valid UTF-8."""

    try:
        return unquote(raw, encoding="utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError):
        return None


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


@dataclass(frozen=True)
class Classification:
    """The guard's view of one request path.

    ``raw`` is the request path exactly as received (query already removed),
    ``collapsed`` is the raw form with duplicate slashes collapsed (the form the
    router matches against) and ``canonical`` is the deepest decoded form.
    """

    raw: str
    collapsed: str
    canonical: str
    forms: tuple[str, ...]
    api: bool
    ledger: bool
    finance_api: bool
    undecodable: bool
    still_encoded: bool

    @property
    def refuse(self) -> bool:
        """True when the API guard must answer instead of the SPA fallback.

        ``/api/ledger/*`` keeps its own routing (and its integrity gate); every
        other API-addressed or still-encoded form is refused with the router's
        ``NOT_FOUND`` envelope.
        """

        return not self.ledger and (self.api or self.still_encoded)


def classify(raw_path: str) -> Classification:
    """Classify *raw_path* (no query string) as API-addressed or not."""

    forms: list[str] = [_collapse(raw_path)]
    undecodable = False
    current = raw_path
    for _ in range(MAX_DECODE_ROUNDS):
        decoded = _decode(current)
        if decoded is None:
            undecodable = True
            break
        if decoded == current:
            break
        current = decoded
        forms.append(_collapse(current))

    canonical = forms[-1]
    still_encoded = False
    if not undecodable:
        further = _decode(canonical)
        still_encoded = further is not None and further != canonical

    api = any(_under(form, API_PREFIX) or _under(form, FINANCE_API_PREFIX) for form in forms)
    ledger = any(_under(form, LEDGER_PREFIX) for form in forms)
    finance_api = any(_under(form, FINANCE_API_PREFIX) for form in forms)
    return Classification(
        raw=raw_path,
        collapsed=forms[0],
        canonical=canonical,
        forms=tuple(forms),
        api=api,
        ledger=ledger,
        finance_api=finance_api,
        undecodable=undecodable,
        still_encoded=still_encoded,
    )
