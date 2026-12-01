"""Run the pinned core and bridge against disposable synthetic ledgers only."""
from pathlib import Path
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
python = os.environ.get('FINOVA_CORE_PYTHON',sys.executable)
scratch = ROOT/'backend/vendor/private-data'
scratch.mkdir(mode=0o700,exist_ok=True)
if scratch.is_symlink() or scratch.resolve() != scratch:
    raise SystemExit('Synthetic scratch must be a canonical repository directory')
args = [python,'-B','-m','pytest','-q','-p','no:cacheprovider','--import-mode=importlib',
        '--basetemp',str(scratch/'pytest-work'),
        'backend/tests','backend/vendor/tests/test_write_core.py',
        'backend/vendor/tests/test_write_lifecycle.py','backend/vendor/tests/test_migrate.py',
        *sys.argv[1:]]
raise SystemExit(subprocess.call(args,cwd=ROOT))
