"""Prepare and serve one exact runtime in the network-none v1 fixture namespace."""
from pathlib import Path
import os
import re
import signal
import sys


def main():
    assert __debug__ and os.geteuid() != 0
    assert {p.name for p in Path('/sys/class/net').iterdir()} == {'lo'}
    assert re.search(r'^CapEff:\s+0+$',Path('/proc/self/status').read_text(),re.M)
    runtime, db, cli, port, secs = sys.argv[1:]
    path, database, cli = Path(runtime), Path(db), Path(cli)
    assert path in (Path('/fixture/candidate/runtime'),Path('/fixture/predecessor/runtime'),Path('/fixture/candidate/fallback'))
    assert database.parent == Path.cwd().resolve() and database.is_relative_to('/tmp')
    assert not database.is_symlink() and cli == Path('/fixture/inputs/pinned_finance_add.py')
    sys.path.insert(0, str(path))
    from finova_v1.gate import SignalFlags
    if 'finova_v2.compat_runtime' in (path/'launch.py').read_text():
        from finova_v2.compat_runtime import prepare,serve
    elif 'finova_v2.runtime' in (path/'launch.py').read_text():
        from finova_v2.runtime import prepare,serve
    else:
        from finova_v1.runtime import prepare, serve
    flags = SignalFlags()
    def handle(sig, _):
        flags.off = True
        if sig == signal.SIGTERM:
            flags.stop = True
    for sig in (signal.SIGTERM, signal.SIGUSR1):
        signal.signal(sig,handle)
    ready = prepare(authority=f'127.0.0.1:{int(port)}', port=0, digest_file=database.parent/'owner.sha256',
                    assets=path/'dist-ios-pwa',database=database,pinned_writer=cli,marker=database.parent/'write.enabled',
                    marker_uid=os.geteuid(),flags=flags,session_seconds=int(secs))
    serve(ready,flags,lambda s:print(s,flush=True))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(type(exc).__name__,file=sys.stderr)
        sys.exit(1)
