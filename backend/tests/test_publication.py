"""Publishing must not disclose deployment bindings or alter installed policy."""
from pathlib import Path
import hashlib
import importlib.util
import json
import os
import pytest

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('publication_config',ROOT/'scripts/verify-portal/local_config.py')
cfg=importlib.util.module_from_spec(spec);spec.loader.exec_module(cfg)


def config(tmp_path,monkeypatch):
    monkeypatch.setattr(cfg,'ROOT',tmp_path)
    directory=tmp_path/'.finova-private';directory.mkdir(mode=0o700)
    values={cfg.PUBLIC_AUTHORITY:'fixture.example.test:18450','deployment-personal-mcp':'fixture-mcp','ExampleInsuranceAccount':'FixtureInsurance','ExampleLiabilityAccount':'FixtureLiability'}
    path=directory/'source-bindings.json';path.write_text(json.dumps(values));path.chmod(0o600)
    return path,values


def test_private_bindings_are_required_for_packaging_but_not_for_unit_imports(tmp_path,monkeypatch):
    monkeypatch.setattr(cfg,'ROOT',tmp_path)
    assert cfg.authority()==cfg.PUBLIC_AUTHORITY
    with pytest.raises(ValueError,match='PRIVATE_DEPLOYMENT_BINDINGS_REQUIRED'):cfg.materialize_runtime(tmp_path)


def test_materialization_changes_only_explicit_literals_in_private_candidate(tmp_path,monkeypatch):
    _,values=config(tmp_path,monkeypatch)
    candidate=tmp_path/'candidate';candidate.mkdir()
    for name,tokens in cfg.BINDINGS.items():
        p=candidate/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('\n'.join(tokens)+'\n')
    before={p:p.read_text() for p in candidate.rglob('*.py')}
    cfg.materialize_runtime(candidate)
    for p,source in before.items():
        for token in cfg.BINDINGS[p.relative_to(candidate).as_posix()]:source=source.replace(token,values[token])
        assert p.read_text()==source


def test_world_readable_bindings_are_refused(tmp_path,monkeypatch):
    path,_=config(tmp_path,monkeypatch);path.chmod(0o644)
    with pytest.raises(ValueError,match='PRIVATE_BINDINGS_PERMISSIONS_REQUIRED'):cfg.authority()


def test_redacted_owner_changes_only_the_literal_when_private_bindings_exist():
    # CI needs no private deployment file. On the operator host, also prove
    # that rehydration recovers the exact protected original source bytes.
    data=cfg.read_private()
    if not data:return
    p=ROOT/'runtime/finova_v1/owner_bearer.py'
    materialized=p.read_text().replace(cfg.PUBLIC_AUTHORITY,data[cfg.PUBLIC_AUTHORITY])
    baseline=json.loads((ROOT/'tests/runtime/baseline.json').read_text())
    assert hashlib.sha256(materialized.encode()).hexdigest()==baseline['private_materialized_source_sha256']['finova_v1/owner_bearer.py']
