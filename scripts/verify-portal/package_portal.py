"""Package this checkout's portal and its versioned v1 runtime.

Only writes a new directory under .finova-integration. Never installs a service,
opens a ledger, reads credentials, or changes the production write marker.
"""
from argparse import ArgumentParser
from pathlib import Path
import hashlib
import json
import re
import shutil

from replay_portal import PREDECESSOR, PREDECESSOR_PIN, lineage, workdir
from local_config import materialize_runtime


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("name", help="new candidate directory name")
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--baseline-pin')
    args = parser.parse_args()
    assert re.fullmatch(r"[a-z][a-z0-9-]{0,63}", args.name)
    root = workdir()
    lineage()
    baseline, baseline_pin = PREDECESSOR, PREDECESSOR_PIN
    if args.baseline:
        baseline, baseline_pin = args.baseline.absolute(), args.baseline_pin
        assert baseline.parent == root/'.finova-integration' and baseline.resolve(strict=True) == baseline
        assert baseline_pin and digest(baseline/'SHA256SUMS') == baseline_pin
        for line in (baseline/'SHA256SUMS').read_text().splitlines():
            expected, name = line.split('  ',1)
            path = baseline/name
            assert path.resolve(strict=True).is_relative_to(baseline) and digest(path) == expected
    output = root / ".finova-integration" / args.name
    assert output.parent.resolve() == output.parent and not output.exists()
    dist = root / "dist-ios-pwa"
    assert dist.is_dir() and not dist.is_symlink()
    assets = {p.relative_to(dist).as_posix(): digest(p) for p in sorted(dist.rglob("*")) if p.is_file()}
    assert len(assets) == 12 and all(not p.is_symlink() for p in dist.rglob("*"))
    assert {"index.html", "sw.js", "manifest.webmanifest"} <= assets.keys()
    output.mkdir(mode=0o700)
    shutil.copytree(root / "runtime", output / "runtime",
                    ignore=shutil.ignore_patterns("__pycache__"), copy_function=shutil.copyfile)
    materialize_runtime(output / "runtime")
    shutil.copytree(dist, output / "runtime/dist-ios-pwa")
    pins = output / "runtime/finova_v1/pins.py"
    header = pins.read_text().split("ASSET_SHA256 = ", 1)[0]
    pins.write_text(header + "ASSET_SHA256 = " + json.dumps(assets, indent=4, sort_keys=True) + "\n")
    unchanged, changes = {}, []
    previous_paths = set()
    for p in (baseline / "runtime").rglob("*"):
        rel = p.relative_to(baseline / "runtime")
        if p.is_file() and rel.parts[0] != "dist-ios-pwa" and str(rel) != "finova_v1/pins.py":
            previous_paths.add(str(rel))
            if p.read_bytes() == (output / "runtime" / rel).read_bytes():
                unchanged[str(rel)] = digest(p)
            else:
                assert str(rel) == 'finova_v1/http.py'
                changes.append(str(rel))
    added = {str(p.relative_to(output/'runtime')) for p in (output/'runtime').rglob('*.py')} - previous_paths - {'finova_v1/pins.py'}
    assert added <= {'finova_v1/history.py'}
    changes += sorted(added)
    assert header == (baseline/'runtime/finova_v1/pins.py').read_text().split('ASSET_SHA256 = ',1)[0]
    sources = [root / "package.json", root / "vite.config.ts", root / "index.html"]
    for directory in ("src", "public", "scripts", "tests", "runtime"):
        sources += [p for p in (root / directory).rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    receipt = {"kind": "local-portal-candidate", "predecessor_manifest_sha256": baseline_pin,
               "upstream_checkpoint": "t_3970a6c2/run-1103; local continuation, not a completed historical run",
               "asset_sha256": assets, "unchanged_backend_sha256": unchanged,
               "backend_changes": sorted(changes),
               "source_sha256": {str(p.relative_to(root)): digest(p) for p in sorted(sources)},
               "independent_review": "pending", "deployed": False}
    (output / "candidate.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    files = sorted(p for p in output.rglob("*") if p.is_file())
    manifest = output / "SHA256SUMS"
    manifest.write_text("".join(f"{digest(p)}  {p.relative_to(output)}\n" for p in files))
    print(json.dumps({"candidate": str(output), "manifest_sha256": digest(manifest),
                      "static_assets": len(assets), "unchanged_backend_files": len(unchanged)}))


if __name__ == "__main__":
    main()
