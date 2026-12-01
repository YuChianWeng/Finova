"""Bind the imported core, its small patch and synthetic tests to provenance."""
from pathlib import Path
import hashlib
import json

ROOT = Path(__file__).resolve().parents[1]


def test_upstream_bytes_and_explicit_local_patch_are_pinned():
    manifest = json.loads((ROOT/'upstream.json').read_text())
    for name,expected in (manifest['source_sha256'] | manifest.get('local_additions_sha256',{})).items():
        if name in manifest['local_source_sha256']:
            expected = manifest['local_source_sha256'][name]
        assert hashlib.sha256((ROOT/'vendor'/name).read_bytes()).hexdigest()==expected,name
    assert set(manifest['local_source_sha256'])=={'finance_core/write.py','finance_core/schema_v2.py','tests/test_write_core.py','tests/test_write_lifecycle.py'}
    assert hashlib.sha256((ROOT/'patches/locked-replay.patch').read_bytes()).hexdigest()==manifest['patch_sha256']
