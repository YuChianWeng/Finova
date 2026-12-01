from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.fixtures import make_fixture_db  # noqa: E402


@pytest.fixture()
def fixture_db(tmp_path: Path) -> Path:
    path = tmp_path / "fixture-v1.db"
    make_fixture_db.build(path)
    return path


@pytest.fixture()
def repo_root() -> Path:
    return REPO_ROOT
