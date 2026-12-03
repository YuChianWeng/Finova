"""Run the Finova portal acceptance against a disposable v1 fixture, never the live host."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile

BASE = Path('/home/ubuntu/services/finance-core/private-data/ios-pwa')
PREDECESSOR = BASE/'t_d08be769/formal-webkit-origin-sealed'
PREDECESSOR_PIN = 'd863ae631389e786276f43f7ce313251a386fb1124de1944f2ef5cde337e2b50'
REVIEW = BASE/'t_133394e4/formal-webkit-origin-review'
REVIEW_PIN = '7f1e1a01dfdd4e761baf84f2ac7a4c663eaf20b452eef7bc635a341ed09496ef'
HERE = Path(__file__).resolve().parent


def sha(p):
    return sha256(p.read_bytes()).hexdigest()


def workdir():
    p = HERE.parents[1]
    assert Path.cwd().resolve(strict=True) == p
    assert (p / "package.json").is_file()
    assert p.stat().st_uid == os.geteuid() != 0
    return p


def lineage():
    assert sha(PREDECESSOR/'SHA256SUMS') == PREDECESSOR_PIN
    assert sha(REVIEW/'SHA256SUMS') == REVIEW_PIN
    sys.path[:0] = [str(PREDECESSOR/'verify')]
    import replay_isolated as old
    sys.path.insert(0,str(old.ORIGINAL/'verify'))
    from seal import verify
    assert len(verify(PREDECESSOR, PREDECESSOR_PIN)) == 50
    assert len(verify(REVIEW, REVIEW_PIN)) == 15
    old.verified_v1_inputs()
    return old, verify


def main():
    assert __debug__
    p = ArgumentParser(allow_abbrev=False, description=__doc__)
    p.add_argument('engine', choices=('webkit', 'chromium'))
    p.add_argument('--candidate', type=Path, default=HERE.parent)
    p.add_argument('--pin')
    p.add_argument('--browser-tools', type=Path, help='independent newer Playwright installation and browsers; test-only')
    p.add_argument('--bundled-chromium',action='store_true',help='use Chromium bundled in the pinned official Playwright image')
    p.add_argument('--chromium-path',type=Path,help='explicit installed Chromium directory; recorded in result')
    p.add_argument('--red', action='store_true', help='apply the same UI acceptance to the minimal predecessor')
    p.add_argument('--history-only', action='store_true', help='run the new bounded-history acceptance only')
    p.add_argument('--planning-only',action='store_true',help='run only planning and recurring acceptance')
    p.add_argument('--completion-only',action='store_true',help='run owner reporting, receipts, obligations and reminders acceptance')
    p.add_argument('--foreign-only',action='store_true',help='run foreign bookkeeping and card CSV acceptance')
    p.add_argument('--card-fx-only',action='store_true',help='run only card and cross-currency acceptance')
    p.add_argument('--cleanup-only',action='store_true',help='run only reversible account cleanup acceptance')
    p.add_argument('--account-tools-only',action='store_true',help='run only account tools acceptance')
    p.add_argument('--efficiency-only',action='store_true',help='run only suggestions and templates')
    p.add_argument('--search-only',action='store_true',help='run only search and CSV acceptance')
    p.add_argument('--accounts-only',action='store_true',help='run only account setup and reconciliation')
    p.add_argument('--daily-only',action='store_true',help='run only the daily bookkeeping milestone')
    p.add_argument('--operator-only', action='store_true', help='run only the synthetic fixed-path transition')
    p.add_argument('--screens', type=Path, help='new direct child of .finova-integration, fixture images only')
    a = p.parse_args()
    work = workdir()
    os.umask(0o077)
    old, verify = lineage()
    assert not a.bundled_chromium or a.engine=="chromium" and not a.browser_tools and not a.chromium_path
    if a.chromium_path:
        browser=a.chromium_path.absolute()
        assert a.engine=='chromium' and browser.resolve(strict=True)==browser
        assert browser.parent.parent==Path('/home/ubuntu/.hermes/tools') and (browser/'chrome').is_file()
        old.CHROMIUM=browser
    target = PREDECESSOR if a.red else a.candidate.absolute()
    assert target.resolve(strict=True) == target
    if not a.red:
        assert target.is_relative_to(work) or (target.is_relative_to(BASE) and a.pin)
        if a.pin:
            verify(target, a.pin)
    assert old.checked(['docker','image','inspect','--format','{{.Id}} {{.Architecture}}',old.IMAGE]).decode().strip() == old.IMAGE+' arm64'
    assert sha(old.CLI) == old.CLI_PIN
    deps, browsers = old.DEPS, None
    version = '1.55.1'
    if a.browser_tools:
        tools = a.browser_tools.resolve(strict=True)
        assert tools == Path('/tmp/finova-browser-tools')
        deps, browsers = tools/'node_modules', tools/'browsers'
        version = '1.65.1'
    assert all(json.loads((deps/x/'package.json').read_bytes())['version'] == version for x in ('playwright','playwright-core'))
    with tempfile.TemporaryDirectory(dir=work / ".finova-integration",prefix="portal-") as tmp:
        stage = Path(tmp)
        old.certificates(stage)
        if a.engine == 'chromium':
            runpy.run_path(str(old.ORIGINAL/'verify/d_tools.py'))['install_test_ca'](stage/'nss-home',stage/'trusted-ca.pem')
        shutil.copyfile(old.CLI, stage/'pinned_finance_add.py')
        assert sha(stage/'pinned_finance_add.py') == old.CLI_PIN
        (stage/'empty-operator-home/data/finance').mkdir(mode=0o755,parents=True)
        (stage/'empty-operator-home/data/finance/backups').mkdir(mode=0o700)
        systemctl=stage/'synthetic-systemctl'
        systemctl.write_text('#!/bin/sh\n[ "$*" = "show finova-instance.service -p ActiveState --value" ] || exit 91\nprintf "inactive\\n"\n')
        systemctl.chmod(0o755)
        args = ['docker','run','--rm','--init','--network','none','--pull=never','--read-only','--user',f'{os.getuid()}:{os.getgid()}',
                '--cap-drop=ALL','--security-opt=no-new-privileges','--tmpfs','/tmp:rw,exec,nosuid,nodev,mode=1777',
                '-e',f'FINOVA_PLAYWRIGHT_VERSION={version}','-e',f'FINOVA_BUNDLED_CHROMIUM={int(a.bundled_chromium)}']
        def mount(src, dst, *, writable=False):
            assert src.resolve(strict=True)==src
            args.extend(['--mount',f'type=bind,src={src},dst={dst}'+('' if writable else ',readonly')])
        mount(stage,'/fixture/inputs')
        # Core's path guard requires a stat-able protected root. This is an
        # EMPTY disposable directory; the host's real finance tree is never mounted.
        mount(stage/'empty-operator-home','/home/ubuntu',writable=True)
        mount(systemctl,'/usr/bin/systemctl')
        mount(HERE,'/fixture/portal')
        mount(PREDECESSOR/'verify','/fixture/previous-verify')
        mount(PREDECESSOR/'runtime','/fixture/predecessor/runtime')
        mount(old.ORIGINAL/'verify','/fixture/candidate/verify')
        mount(target/'runtime','/fixture/candidate/runtime')
        if (target/'fallback').is_dir():
            mount(target/'fallback','/fixture/candidate/fallback')
        mount(old.PYTHON,'/fixture/python')
        mount(deps,'/fixture/node_modules')
        if browsers:
            mount(browsers,'/ms-playwright')
        if a.engine == 'chromium':
            if not a.bundled_chromium:mount(old.CHROMIUM,'/fixture/chromium')
        else:
            mount(stage/'trusted-ca.pem','/etc/ssl/certs/ca-certificates.crt')
        if a.screens:
            screens = a.screens.absolute()
            assert not a.red and screens.parent == work / ".finova-integration" and not screens.exists()
            screens.mkdir(mode=0o700)
            mount(screens,'/fixture/screens',writable=True)
        args += [old.IMAGE, str(Path('/fixture/python/bin/python3.14')), '-B','/fixture/portal/portal_fixture.py',a.engine,'red' if a.red else 'completion' if a.completion_only else 'foreign' if a.foreign_only else 'planning' if a.planning_only else 'card-fx' if a.card_fx_only else 'cleanup' if a.cleanup_only else 'account-tools' if a.account_tools_only else 'efficiency' if a.efficiency_only else 'search' if a.search_only else 'accounts' if a.accounts_only else 'daily' if a.daily_only else 'operator' if a.operator_only else 'history' if a.history_only else 'full']
        done = subprocess.run(args,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=430)
        if done.returncode or done.stderr:
            for line in done.stderr.splitlines():
                if re.fullmatch(r'(?:FIXTURE_FAIL|PORTAL_FAIL) [A-Za-z0-9_. :/\-]+',line):
                    print(line,file=sys.stderr)
            raise SystemExit(f'isolated portal fixture failed (exit {done.returncode})')
        report = {'image':old.IMAGE,'network':'none','pull':'never','playwright':version,'trust':'temporary fixture CA; no TLS bypass',
                  'chromium_sha256':sha(old.CHROMIUM/'chrome') if a.engine=='chromium' and not a.bundled_chromium else None,
                  'bundled_chromium':a.bundled_chromium,'results':json.loads(done.stdout)}
        print(json.dumps(report,indent=2,sort_keys=True,ensure_ascii=False))


if __name__ == '__main__':
    main()
