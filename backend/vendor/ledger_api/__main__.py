"""``python -m ledger_api`` entry point."""

from __future__ import annotations

from .server import main

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
