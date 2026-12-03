"""Inside the isolated container; the only DB/CA/credential here is disposable."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from hashlib import sha256
from http.client import HTTPSConnection
from pathlib import Path
import json
import os
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
from time import monotonic, sleep
import traceback

sys.path.insert(0, '/fixture/previous-verify')
import isolated_fixture as prev

SUITE = Path('/fixture/portal')
OLD = Path('/fixture/predecessor/runtime')
TARGET = prev.TARGET/'runtime'
SCREENS = Path('/fixture/screens')
V2 = 'finova_v2.runtime' in (TARGET/'launch.py').read_text()
BATCH=(TARGET/'finova_v2/portal.py').exists()
DAILY=(TARGET/'finance_core/metadata_write.py').exists()
ACCOUNTS=(TARGET/'finance_core/accounts_write.py').exists()
SEARCH=(TARGET/'finova_v2/search.py').exists()
EFFICIENCY=(TARGET/'finova_bridge/templates.py').exists()
ACCOUNT_TOOLS=(TARGET/'finova_bridge/account_tools.py').exists()
CLEANUP=(TARGET/'finova_bridge/account_cleanup.py').exists()
ADVANCED_MERGE=(TARGET/'finova_bridge/account_merge.py').exists()
ALIGNED_MERGE=ADVANCED_MERGE and "'merge-aligned'" in (TARGET/'finova_bridge/account_cleanup.py').read_text()
SINGLE_MERGE=ALIGNED_MERGE and "'merge-single'" in (TARGET/'finova_bridge/account_cleanup.py').read_text()
CATEGORY_STRUCTURE=(TARGET/'finova_bridge/category_structure.py').exists()
ORGANIZATION=(TARGET/'finova_bridge/organization.py').exists()
CARD_FX=(TARGET/'finova_bridge/card_statements.py').exists()
PLANNING=(TARGET/'finova_bridge/planning.py').exists()
COMPLETION=(TARGET/'finova_bridge/obligations.py').is_file()
FOREIGN=PLANNING and 'foreign_cashflow=True' in (TARGET/'finova_v2/projection.py').read_text()
ACCOUNT_DELETE=(TARGET/'finova_bridge/account_delete.py').exists()
BULK_EDIT=(TARGET/'finova_bridge/bulk_edit.py').exists()
BULK_FINANCIAL=BULK_EDIT and 'bulk_financial=True' in (TARGET/'finova_v2/projection.py').read_text()


def migrate_fixture(run,f):
    if not V2: return
    p=f.sandbox_db(run)
    with closing(sqlite3.connect(p)) as c:
        version=c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
    if version=='2': return
    from finance_core import migrate
    with closing(sqlite3.connect(p)) as c:
        assert c.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]==0
    assert migrate.migrate_database(p)['status']=='migrated'
    with closing(sqlite3.connect(p)) as c:
        # Fictional keys are explicitly grouped; no real account is inferred.
        c.execute("UPDATE accounts SET account_group='cash' WHERE account_key='Living_Cash'")
        c.commit()


@contextmanager
def fixture_app(run, edge, f, runtime=TARGET, seconds=900):
    edge.v2=V2 and runtime==TARGET
    edge.batch=BATCH and runtime==TARGET
    edge.daily=DAILY and runtime==TARGET
    edge.accounts=ACCOUNTS and runtime==TARGET
    edge.search=SEARCH and runtime==TARGET
    edge.efficiency=EFFICIENCY and runtime==TARGET
    edge.planning=PLANNING and runtime==TARGET
    if V2 and runtime!=OLD: migrate_fixture(run,f)
    # Separate interpreters load each package's own exact pins, including during upgrade.
    app = subprocess.Popen([prev.PY,'-IBS',str(SUITE/'serve_fixture.py'),str(runtime),str(f.sandbox_db(run)),
                            str(prev.CLI),str(edge.server_port),str(seconds)], text=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           cwd=run, env={'PATH':'/usr/bin:/bin','HOME':str(run/'home'),'LANG':'C.UTF-8'})
    try:
        import select
        assert select.select([app.stdout],[],[],8)[0]
        line = app.stdout.readline()
        m = re.fullmatch(r'FINOVA_READY loopback_port=([1-9]\d{3,4}) writes=(on|off)\n',line)
        assert m, 'fixture_startup'
        edge.upstream = int(m[1])
        yield app, m[2]
    finally:
        if app.poll() is None:
            app.send_signal(signal.SIGTERM)
        out, err = app.communicate(timeout=16)
        edge.upstream = None
        assert app.returncode == 0 and not err and 'FINOVA_STOPPED\n' in out, 'fixture_shutdown'


def browser(run, engine, phase, edge, peer, credential, **options):
    doc = {'origin':f'https://127.0.0.1:{edge.server_port}', 'sibling':f'https://127.0.0.1:{peer.server_port}',
           'playwright_version':os.environ.get('FINOVA_PLAYWRIGHT_VERSION','1.55.1'),
           'bundled_chromium':os.environ.get('FINOVA_BUNDLED_CHROMIUM')=='1',
           'engine':engine, 'phase':phase, 'profile':str(run/'profile'), 'credential':credential,
           'screens':SCREENS.is_dir(), 'v2':getattr(edge,'v2',False),'batch':getattr(edge,'batch',False),'daily':getattr(edge,'daily',False),'accounts':getattr(edge,'accounts',False),'searchBatch':getattr(edge,'search',False),'efficiency':getattr(edge,'efficiency',False),'planningBatch':getattr(edge,'planning',False), **options}
    home = run/'home'
    env = {'HOME':str(home),'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','NODE_PATH':'/fixture/node_modules',
           'TMPDIR':str(run),'PLAYWRIGHT_BROWSERS_PATH':'/ms-playwright','XDG_DATA_HOME':str(home/'.local/share'),
           'XDG_CONFIG_HOME':str(home/'.config'),'XDG_CACHE_HOME':str(home/'.cache')}
    p = subprocess.run(['/usr/bin/node',str(SUITE/'portal_ui.cjs')], input=json.dumps(doc), cwd=run,
                       env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=150 if phase in ('daily-batch','accounts-batch','efficiency-batch','account-tools-batch','account-cleanup-batch','card-fx-batch','planning-batch','foreign-batch','completion-batch') else 83)
    if p.returncode or p.stderr:
        if SCREENS.is_dir():
            (SCREENS/'transport-error.json').write_text(json.dumps(edge.capture))
            (SCREENS/'browser-error.txt').write_text(re.sub(r'[A-Za-z0-9_-]{40,}','[redacted]',p.stderr.replace(credential,'[credential]')))
        for line in p.stderr.splitlines():
            if re.fullmatch(r'PORTAL_FAIL [A-Za-z0-9_. :/\-]+',line):
                print(line,file=sys.stderr)
        raise RuntimeError('browser_'+phase)
    assert credential not in p.stdout
    return json.loads(p.stdout)


def pins(runtime):
    dist = runtime/'dist-ios-pwa'
    sw = (dist/'sw.js').read_text()
    name = json.loads(sw.splitlines()[0].removeprefix('const SHELL_CACHE = ').removesuffix(';'))
    assert re.fullmatch(r'finova-ios-shell-[a-f0-9]{64}',name)
    files = {'/finance/'+p.relative_to(dist).as_posix():sha256(p.read_bytes()).hexdigest()
             for p in dist.rglob('*') if p.is_file() and p.name!='sw.js'}
    assert len(files)==11
    return {'cache':name,'assets':files}


def read_fixture(run, f, engine, *, labels=False):
    p = f.build_ddl(run)
    if V2:
        # v2 refuses a naive timestamp at the global integrity gate. Build a
        # clean synthetic starting ledger; keep all malformed v1 cases in the
        # independent v1 unit suite instead of weakening the v2 audit.
        with closing(sqlite3.connect(p)) as c:
            c.execute('DELETE FROM transactions WHERE id<>1');c.commit()
    seed = {'wallet':'合成｜週末午餐','living':'合成｜捷運交通'}
    if labels:
        now = datetime.now(f.TAIPEI).replace(microsecond=0)-timedelta(minutes=30)
        entries = [(seed['wallet'],now, 'food','測試錢包','145.50'),
                   (seed['living'],now-timedelta(days=1),'transport','Living_Cash','35'),
                   ('合成｜文具',now-timedelta(days=3),'shopping','測試錢包','128'),
                   ('合成｜日常餐飲',now-timedelta(days=34),'food','測試錢包','87.25')]
        for name, when, cat, acct, amt in entries:
            assert f.chat(run,name,when.isoformat(),account=acct,category=cat,amount=amt,note='隔離瀏覽器驗收・本筆為合成資料')['status']=='created'
    credential = secrets.token_urlsafe(32)
    (run/'owner.sha256').write_text(sha256(credential.encode()).hexdigest()+'\n')
    home = run/'home'; home.mkdir()
    if engine=='chromium':
        prev.adopt_nss(home,prev.INPUT/'trusted-ca.pem')
    assert p == f.sandbox_db(run)
    return p,credential,seed


def suite(rp, f, root, engine, mode):
    class Edge(rp.Front):
        def serve(self):
            latch = getattr(self.server,'delay_recent',None)
            if latch and self.command=='GET' and self.path.partition('?')[0]==f.TX and not latch.exists():
                end = monotonic()+12
                while not latch.exists() and monotonic()<end:
                    sleep(0.025)
            return super().serve()
        do_GET = do_POST = do_OPTIONS = serve

        def send_response_only(self, code, message=None):
            path, _, query = self.path.partition('?')
            if self.server.upstream is None or path.startswith(f.API):
                own = f'https://127.0.0.1:{self.server.server_port}'
                def shape(value, exact):
                    return 'absent' if value is None else 'null' if value == 'null' else 'exact' if value == exact else 'local-peer' if value.startswith(own+'/') else 'other'
                rec = {'path':path if path in (f.LOGIN, f.LOGOUT, f.SESSION, f.TX, f.CAT, f.API+'capabilities', f.API+'history', '/during-login')
                                             else path if path.startswith(f.API+'portal/') else 'detail' if re.fullmatch(re.escape(f.TX)+r'/[1-9]\d*',path) else 'other',
                     'query':query if query in ('','limit=25&types=expense') else 'bounded-history' if path==f.API+'history' else 'bounded-report' if path==f.API+'portal/report' else 'bounded-search' if path in (f.API+'portal/search',f.API+'portal/export') else 'bounded-suggestions' if path==f.API+'portal/suggestions' else 'bounded-balances' if path==f.API+'portal/balance-series' else 'card-cycle' if path==f.API+'portal/card-statement' else 'budget-month' if path==f.API+'portal/budget' else 'record-query' if path in (f.API+'portal/record-extras',f.API+'portal/receipt-photo',f.API+'portal/project-detail') else 'other', 'method':self.command,'status':code,
                     'origin':shape(self.headers.get('Origin'),own), 'referer':shape(self.headers.get('Referer'),own+'/'),
                     'site':self.headers.get('Sec-Fetch-Site'), 'csrf':self.headers.get('X-Ledger-CSRF') == '1',
                     'cookie':'Cookie' in self.headers, 'authorization':'Authorization' in self.headers, 'tls':self.connection.version()}
                self.server.capture.append(rec)
                if self.command=='POST' and (path==f.TX and getattr(self.server,'drop_ack',False) or path==f.API+'portal/transfers' and getattr(self.server,'drop_transfer_ack',False) or path==f.API+'portal/accounts/create' and getattr(self.server,'drop_account_ack',False) or path==f.API+'portal/templates/create' and getattr(self.server,'drop_template_ack',False) or path==f.API+'portal/opening-batch/confirm' and getattr(self.server,'drop_batch_ack',False) or path==f.API+'portal/account-cleanup/confirm' and getattr(self.server,'drop_cleanup_ack',False) or path==f.API+'portal/bulk-edit/confirm' and getattr(self.server,'drop_bulk_ack',False)):
                    assert code==200
                    self.server.drop_ack = False
                    self.server.drop_transfer_ack = False
                    self.server.drop_account_ack = False
                    self.server.drop_template_ack = False
                    self.server.drop_batch_ack = False
                    self.server.drop_cleanup_ack = False
                    if path==f.API+'portal/bulk-edit/confirm':self.server.drop_bulk_ack = False
                    rec['dropped_after_backend_response'] = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    raise ConnectionAbortedError()  # do not send bytes after the real commit
            return super().send_response_only(code,message)

    rp.Front = Edge
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(prev.INPUT/'trusted-cert.pem',prev.INPUT/'trusted-key.pem')
    trust = ssl.create_default_context(cafile=prev.INPUT/'trusted-ca.pem')
    current, previous = pins(TARGET), pins(OLD)
    with rp.front(tls) as edge, rp.front(tls) as peer:
        edge.capture, peer.capture = [], []
        origin = f'https://127.0.0.1:{edge.server_port}'
        sibling = f'https://127.0.0.1:{peer.server_port}'
        auth = lambda t: {'Authorization':'Bearer '+t}
        std = {'Origin':origin,'Sec-Fetch-Site':'same-origin','X-Ledger-CSRF':'1','Content-Type':'application/json'}
        report = {'ui':{},'http_controls':{},'sqlite':{}}

        def raw(method,path,headers=None,body=None):
            with closing(HTTPSConnection('127.0.0.1',edge.server_port,context=trust,timeout=6)) as c:
                c.request(method,path,body=json.dumps(body).encode() if body is not None else None,headers=headers or {})
                r = c.getresponse()
                return r.status, {k.lower():v for k,v in r.getheaders()}, r.read()

        def ask(label,status,method,path,*,headers=None,body=None,error=None,allow=None):
            code,h,data = raw(method,path,headers,body)
            assert code==status, label
            assert h['cache-control']=='private, no-store' and h['referrer-policy']=='no-referrer', label
            assert h['content-type'].startswith('application/json') and int(h['content-length'])==len(data), label
            assert h.get('allow')==allow and "connect-src 'self'" in h['content-security-policy'], label
            assert not any(k.startswith('access-control-') or k in ('location','set-cookie') for k in h), label
            j = json.loads(data)
            assert j['version']==1, label
            if status==200:
                assert 'data' in j and 'error' not in j, label
            else:
                assert 'data' not in j and j['error']['code']==error, label
            report['http_controls'][label] = {'status':code,'type':h['content-type'],'bytes':len(data),'private_no_store':True}
            return j.get('data')

        def preflight_assets():
            dist = TARGET/'dist-ios-pwa'
            assets = current['assets'] | {'/finance/sw.js':sha256((dist/'sw.js').read_bytes()).hexdigest()}
            for path,digest in assets.items():
                code,h,data = raw('GET',path)
                assert code==200 and sha256(data).hexdigest()==digest, 'served_byte_pin'
                assert h['cache-control']=='no-store' and h['referrer-policy']=='no-referrer'
            for path in ('/finance/', '/finance/?source=pwa', '/finance/accounts', '/finance/new')+(('/finance/settings/accounts','/finance/settings/accounts/opening','/finance/reconcile') if ACCOUNTS else ()):
                code,h,data = raw('GET',path)
                assert code==200 and h['content-type'].startswith('text/html') and data==(dist/'index.html').read_bytes()
            return len(assets)

        def locate_transport(phase, expected_posts, *, peer_options=False):
            rows = edge.capture[:]; edge.capture.clear()
            posts = [x for x in rows if x['method']=='POST']
            gets = [x for x in rows if x['method']=='GET']
            opts = [x for x in rows if x['method']=='OPTIONS']
            assert len(rows)==len(posts)+len(gets)+len(opts), 'method_surface'
            assert all(not x['cookie'] and x['tls'] in ('TLSv1.2','TLSv1.3') for x in rows), 'cookie_tls'
            assert all((x['path'] in (f.LOGIN,f.LOGOUT,f.TX) or re.fullmatch(f.API+r'portal/transactions/[1-9]\d*/(update|delete|restore)',x['path']) or ACCOUNTS and re.fullmatch(f.API+r'portal/(?:accounts/(?:create|update)|(?:opening|reconcile)/(?:preview|confirm))',x['path']) or CLEANUP and re.fullmatch(f.API+r'portal/account-cleanup/(preview|confirm)',x['path']) or BULK_EDIT and re.fullmatch(f.API+r'portal/bulk-edit/(preview|confirm)',x['path']) or CATEGORY_STRUCTURE and x['path']==f.API+'portal/categories/structure' or PLANNING and re.fullmatch(f.API+r'portal/planning/(budget|budget-remove|project|project-budget|project-budget-remove|goal|goal-entry|reminder-settings|rule|rule-confirm|rule-skip)',x['path']) or CARD_FX and re.fullmatch(f.API+r'portal/(?:cards/(?:refund|preview|import|match|unmatch|ignore|finalize|reopen)|fx/(?:preview|confirm|account))',x['path']) or ORGANIZATION and re.fullmatch(f.API+r'portal/organization/(preview|confirm|schedule)',x['path']) or COMPLETION and re.fullmatch(f.API+r'portal/(?:record-extras/(?:edit|attachment|remove-attachment)|obligations/(?:open|settle|reverse))',x['path']) or ACCOUNT_TOOLS and re.fullmatch(f.API+r'portal/(?:opening-batch/(preview|confirm)|accounts/impact)',x['path']) or EFFICIENCY and re.fullmatch(f.API+r'portal/templates/(create|update|delete)',x['path']) or DAILY and (x['path']==f.API+'portal/transfers' or re.fullmatch(f.API+r'portal/(categories|tags)/(create|update|delete)',x['path']))) and x['query']=='' and x['origin']=='exact' and
                       x['site']=='same-origin' and x['csrf'] and x['referer'] in ('exact','absent') and x['authorization']==(x['path']!=f.LOGIN) for x in posts), 'exact_origin_posts'
            actual_posts=[x['status'] for x in posts if x['path']==f.TX]
            assert actual_posts == expected_posts, 'expected_browser_posts_'+phase+'_'+str(actual_posts).replace(' ','').replace('[','').replace(']','').replace(',','_')
            assert all(x['status']==200 or phase in ('portal-batch','daily-batch','accounts-batch') and x['status'] in (400,409) for x in posts if x['path']!=f.TX)
            assert gets and all((x['path'] in (f.SESSION,f.CAT,f.TX,f.API+'capabilities',f.API+'history','detail') or x['path'].startswith(f.API+'portal/')) and
                                (x['query'] in ('','limit=25&types=expense') if x['path']==f.TX else x['query']=='bounded-history' if x['path']==f.API+'history' else x['query']=='bounded-report' if x['path']==f.API+'portal/report' else x['query']=='bounded-search' if x['path'] in (f.API+'portal/search',f.API+'portal/export') else x['query']=='bounded-suggestions' if x['path']==f.API+'portal/suggestions' else x['query']=='bounded-balances' if x['path']==f.API+'portal/balance-series' else x['query']=='card-cycle' if x['path']==f.API+'portal/card-statement' else x['query']=='budget-month' if x['path']==f.API+'portal/budget' else x['query']=='record-query' if x['path'] in (f.API+'portal/record-extras',f.API+'portal/receipt-photo',f.API+'portal/project-detail') else x['query']=='') and
                                x['origin']==x['referer']=='absent' and x['authorization'] and not x['csrf'] for x in gets), 'read_scope'
            if peer_options:
                assert len(opts)==1 and opts[0]['status']==403 and opts[0]['path']==f.TX and not opts[0]['authorization'], 'sibling_preflight'
            else:
                assert not opts, 'unexpected_options'
            report['ui'][phase]['transport'] = {'posts':posts,'reads':{key:sorted(x['status'] for x in gets if x['path']==key) for key in sorted({x['path'] for x in gets})},
                                                    'sibling_options':[x['status'] for x in opts], 'no_other_api_calls':True}

        def ui(run,phase,credential,expected_posts=(),**options):
            edge.capture.clear()
            settings={'pins':previous if phase=='old' else current,'oldCache':previous['cache'],**options}
            result=browser(run,engine,phase,edge,peer,credential,**settings)
            report['ui'][phase]=result['facts']
            locate_transport(phase,list(expected_posts),peer_options=phase=='layout')
            return result

        def history_case():
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp)
                _,cred,_=read_fixture(run,f,engine)
                now=datetime.now(f.TAIPEI).replace(microsecond=0)
                for i in range(64):
                    stamp=(now-timedelta(seconds=60+i)).isoformat()
                    f.chat(run,f'合成歷史 {i:02d}',stamp,account='Living_Cash' if i%2 else '測試錢包')
                original=f.sql_snapshot(run)
                with fixture_app(run,edge,f) as (_,state):
                    assert state=='off'
                    ui(run,'history',cred)
                assert f.sql_snapshot(run)==original
                report['sqlite']['history_rows_changed']=0

        def operator_case():
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp)
                db,_,_=read_fixture(run,f,engine)
                fixed=Path('/home/ubuntu/data/finance/finance.db')
                assert not fixed.exists()
                shutil.copyfile(db,fixed)
                completed=subprocess.run([prev.PY,'-IBS',str(SUITE/'transition_v2.py'),
                    '--runtime',str(TARGET),'--apply'],capture_output=True,text=True,timeout=20)
                if completed.returncode or completed.stderr:
                    locations=re.findall(r'File "([^"]+)", line ([0-9]+)',completed.stderr)
                    for name,line in locations:
                        print('FIXTURE_FAIL operator '+Path(name).name+':'+line,file=sys.stderr)
                    kind=completed.stderr.splitlines()[-1].split(':',1)[0] if completed.stderr else 'no_error'
                    if re.fullmatch('[A-Za-z_]+',kind): print('FIXTURE_FAIL operator '+kind,file=sys.stderr)
                    raise AssertionError('synthetic_operator_transition')
                facts=json.loads(completed.stdout)
                assert facts['phase']=='committed' and facts['backup_verified']
                assert facts['original_rows_unchanged'] and facts['conservation_unchanged']
                with closing(sqlite3.connect(fixed.as_uri()+'?mode=ro',uri=True)) as c:
                    assert c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()==('2',)
                    assert c.execute('SELECT COUNT(*) FROM transactions').fetchone()==(1,)
                from finance_core import db as guarded
                try: guarded.open_rw(fixed)
                except guarded.ProductionPathRefused: pass
                else: raise AssertionError('core_production_guard_must_remain')
                report['operator']={'verified_backup':True,'committed_schema':2,'original_rows_unchanged':True,
                    'conservation_unchanged':True,'core_production_guard_retained':True,'fixed_input_is_synthetic':True}

        def daily_case():
            assert DAILY
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp);db,cred,_=read_fixture(run,f,engine)
                stamp=datetime.now(f.TAIPEI).replace(microsecond=0).isoformat()
                with closing(sqlite3.connect(db)) as c:
                    c.execute("INSERT INTO accounts(account_key,display_name,currency,account_type,bucket,created_at,updated_at) VALUES('ESunBank','合成銀行','TWD','cash','living',?,?)",(stamp,stamp))
                    c.execute("INSERT INTO accounts(account_key,display_name,currency,account_type,bucket,is_debt,created_at,updated_at) VALUES('CubeCreditCard','合成信用卡','TWD','credit_card','living',1,?,?)",(stamp,stamp))
                    c.commit()
                f.arm(run);edge.drop_transfer_ack=True
                with fixture_app(run,edge,f):ui(run,'daily-batch',cred,[200,200])
                assert edge.drop_transfer_ack is False
                with closing(sqlite3.connect(db)) as c:
                    assert c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]==8
                    assert c.execute('SELECT COUNT(*) FROM transactions_trash').fetchone()[0]==0
                    assert c.execute("SELECT COUNT(*) FROM transactions WHERE fee_of_transaction_id IS NOT NULL").fetchone()[0]==1
                    assert c.execute("SELECT COUNT(*) FROM raw_events WHERE event_type='finance_metadata'").fetchone()[0]>=5
                    if CATEGORY_STRUCTURE:
                        moves=c.execute("SELECT payload_json FROM raw_events WHERE idempotency_key LIKE 'category-structure:%' ORDER BY id").fetchall()
                        assert len(moves)==2
                        promoted, moved=map(lambda row:json.loads(row[0]),moves)
                        assert promoted['after']['parent_category'] is None and promoted['after']['sort_order']==-15
                        assert moved['after']['parent_category']==promoted['before']['parent_category']
                        assert moved['after']['category_key']==promoted['before']['category_key']
                        assert c.execute('SELECT COUNT(*) FROM transactions WHERE category_key=?',(moved['after']['category_key'],)).fetchone()[0]>=2
                        report['sqlite']['category_structure']={'moves':2,'history_key_preserved':True}
                    assert c.execute('PRAGMA foreign_key_check').fetchall()==[]
                    assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
                report['sqlite']['daily_batch']={'transactions':8,'fee_rows':1,'duplicate_transfer_rows_added':0,'trash_remaining':0,'schema_version':2}

        def accounts_case():
            assert ACCOUNTS
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp);db,cred,_=read_fixture(run,f,engine)
                f.arm(run);edge.drop_account_ack=True
                with fixture_app(run,edge,f):ui(run,'accounts-batch',cred,[200])
                assert edge.drop_account_ack is False
                with closing(sqlite3.connect(db)) as c:
                    assert c.execute("SELECT COUNT(*) FROM accounts WHERE account_key LIKE 'webacc:%'").fetchone()[0]==1
                    assert c.execute('SELECT COUNT(*) FROM reconciliations').fetchone()[0]==3
                    assert c.execute("SELECT COUNT(*) FROM transactions WHERE transaction_type='adjustment'").fetchone()[0]==1
                    assert c.execute('PRAGMA foreign_key_check').fetchall()==[]
                    assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
                report['sqlite']['accounts_batch']={'new_accounts':1,'reconciliations':3,'adjustments':1,'schema_version':2,'same_key_account_replay':True}

        def search_case():
            assert SEARCH
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp);db,cred,_=read_fixture(run,f,engine)
                stamp=datetime.now(f.TAIPEI).replace(hour=0,minute=0,second=0,microsecond=0).isoformat()
                for i in range(32):
                    assert f.chat(run,f'合成查詢 {i+1:02d}',(datetime.fromisoformat(stamp)-timedelta(days=i%4)).isoformat(),account='測試錢包',category='food',amount=str(i+1),note='中文查詢與匯出')['status']=='created'
                before=f.sql_snapshot(run)
                with fixture_app(run,edge,f):ui(run,'search-batch',cred)
                assert f.sql_snapshot(run)==before
                report['sqlite']['search_batch']={'ledger_unchanged':True,'rows':32,'export_all_matches':True}

        def efficiency_case():
            assert EFFICIENCY
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp);db,cred,_=read_fixture(run,f,engine)
                stamp=datetime.now(f.TAIPEI).replace(hour=0,minute=0,second=0,microsecond=0).isoformat()
                for i in range(2):assert f.chat(run,'合成常用早餐',stamp,account='測試錢包',category='food',amount='9.50',note='合成名稱紀錄'+str(i))['status']=='created'
                f.arm(run);edge.drop_template_ack=True
                with fixture_app(run,edge,f):ui(run,'efficiency-batch',cred,[200])
                assert edge.drop_template_ack is False
                with closing(sqlite3.connect(db)) as c:
                    assert c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]==4
                    assert c.execute("SELECT COUNT(*) FROM raw_events WHERE event_type='finance_template'").fetchone()[0]==3
                    assert c.execute("SELECT COUNT(*) FROM meta WHERE key LIKE 'finova.template.v1:%'").fetchone()[0]==1
                    assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok' and c.execute('PRAGMA foreign_key_check').fetchall()==[]
                report['sqlite']['efficiency_batch']={'financial_rows_added':1,'template_events':3,'lost_ack_replay_added':0,'schema_version':2}

        def account_tools_case():
            assert ACCOUNT_TOOLS
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp);db,cred,_=read_fixture(run,f,engine)
                migrate_fixture(run,f)
                stamp=datetime.now(f.TAIPEI).replace(microsecond=0).isoformat()
                with closing(sqlite3.connect(db)) as c:
                    for key,label,group,debt in [('ToolsBank','合成工具銀行','bank',0),('ToolsCard','合成工具信用卡','credit_card',1)]:
                        c.execute("INSERT INTO accounts(account_key,display_name,currency,account_type,account_group,bucket,is_debt,created_at,updated_at) VALUES(?,?,'TWD',?,?,'living',?,?,?)",(key,label,'credit_card' if debt else 'other',group,debt,stamp,stamp))
                    c.commit()
                f.arm(run);edge.drop_batch_ack=True
                with fixture_app(run,edge,f):ui(run,'account-tools-batch',cred)
                assert edge.drop_batch_ack is False
                with closing(sqlite3.connect(db)) as c:
                    assert c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]==1
                    assert c.execute("SELECT COUNT(*) FROM raw_events WHERE idempotency_key LIKE 'opening-batch:%'").fetchone()[0]==1
                    assert c.execute('SELECT COUNT(*) FROM accounts WHERE opening_date IS NOT NULL').fetchone()[0]==3
                    assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok' and c.execute('PRAGMA foreign_key_check').fetchall()==[]
                report['sqlite']['account_tools_batch']={'financial_rows_added':0,'batch_events':1,'opening_accounts':3,'schema_version':2,'lost_ack_replay_added':0}

        def cleanup_case():
            assert CLEANUP
            def linked_rows(c, ids):
                return [tuple(row) for row in c.execute(
                    'SELECT id,account_key,version,amount_minor,transfer_group_id,fee_of_transaction_id '
                    'FROM transactions WHERE id IN (?,?,?) ORDER BY id', ids)]
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp);db,cred,_=read_fixture(run,f,engine)
                migrate_fixture(run,f)
                stamp=datetime.now(f.TAIPEI).replace(microsecond=0).isoformat()
                import uuid
                from contextlib import nullcontext
                sys.path.insert(0,str(TARGET))
                from finova_bridge.web_transaction import create as seed_create,parse as seed_parse
                from finova_bridge.web_transfer import create as seed_transfer
                with closing(sqlite3.connect(db)) as c:
                    c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON')
                    for key,label in [('CleanupEmpty','合成整理空帳戶'),('CleanupSource','合成整理來源'),('CleanupTarget','合成整理目標'),('CleanupBlocked','合成整理已有期初')]:
                        c.execute("INSERT INTO accounts(account_key,display_name,currency,account_type,account_group,bucket,created_at,updated_at) VALUES(?,?,'TWD','other','bank','living',?,?)",(key,label,stamp,stamp))
                    c.execute("UPDATE accounts SET opening_date=?,opening_balance_minor=10000 WHERE account_key='CleanupBlocked'",(stamp[:10],));c.commit()
                    seeded=[]
                    for i,amount in enumerate(['9.25','5.50']):
                        body={'idempotency_key':'web:'+str(uuid.uuid4()),'type':'expense','amount':amount,'currency':'TWD','account_key':'CleanupSource','category_key':'food','occurred_at':stamp,'merchant':'合成整理支出'+str(i),'note':'隔離合成資料','tag_ids':[],'project_id':None}
                        created=seed_create(c,seed_parse(body),now=datetime.now(f.TAIPEI),request_id=str(uuid.uuid4()),check_enabled=lambda:None,authorized=nullcontext)
                        seeded.extend(created.ids)
                    if ADVANCED_MERGE:
                        accounts=[('LinkedSource','合成進階來源',10025),('LinkedTarget','合成進階目標',20050),
                                  ('LinkedOther','合成交易對手',None)]
                        for key,label,opening in accounts:
                            c.execute("""INSERT INTO accounts(account_key,display_name,currency,account_type,account_group,bucket,
                                                              created_at,updated_at,opening_date,opening_balance_minor)
                                         VALUES(?,?,'TWD','other','bank','living',?,?,?,?)""",
                                      (key,label,stamp,stamp,stamp[:10] if opening is not None else None,opening))
                        c.execute("INSERT INTO account_aliases(alias,account_key,created_at) VALUES('合成進階別名','LinkedSource',?)",(stamp,))
                        c.commit()
                        send={'idempotency_key':'web:'+str(uuid.uuid4()),'type':'transfer','from_account_key':'LinkedSource',
                              'to_account_key':'LinkedOther','amount_out':'11.25','occurred_at':stamp,
                              'fee':{'amount':'1.25','category_key':'food'}}
                        transfer=seed_transfer(c,send,now=datetime.now(f.TAIPEI),request_id=str(uuid.uuid4()),check_enabled=lambda:None,authorized=nullcontext)
                        linked_ids=transfer.ids
                        original_linked=linked_rows(c,linked_ids)
                    if ALIGNED_MERGE:
                        earlier=datetime.now(f.TAIPEI)-timedelta(days=1)
                        for key,label,day,opening in [('AlignedSource','合成對齊來源',earlier.date().isoformat(),10025),
                                                       ('AlignedTarget','合成對齊目標',stamp[:10],20050)]:
                            c.execute("""INSERT INTO accounts(account_key,display_name,currency,account_type,account_group,bucket,
                                                              created_at,updated_at,opening_date,opening_balance_minor)
                                         VALUES(?,?,'TWD','other','bank','living',?,?,?,?)""",(key,label,stamp,stamp,day,opening))
                        c.commit()
                        created=seed_create(c,seed_parse({'idempotency_key':'web:'+str(uuid.uuid4()),'type':'expense','amount':'1.25',
                            'currency':'TWD','account_key':'AlignedSource','category_key':'food','occurred_at':earlier.isoformat()}),
                            now=datetime.now(f.TAIPEI),request_id=str(uuid.uuid4()),check_enabled=lambda:None,authorized=nullcontext)
                        aligned_id=created.ids[0]
                    if SINGLE_MERGE:
                        for key,label,day,opening in [('SingleSource','合成有期初',stamp[:10],10025),
                                                       ('SingleTarget','合成缺期初',None,None)]:
                            c.execute("""INSERT INTO accounts(account_key,display_name,currency,account_type,account_group,bucket,
                                                              created_at,updated_at,opening_date,opening_balance_minor)
                                         VALUES(?,?,'TWD','other','bank','living',?,?,?,?)""",(key,label,stamp,stamp,day,opening))
                        c.commit()
                    if ACCOUNT_DELETE:
                        for key,label in [('DeleteSource','合成刪除來源'),('DeleteOther','合成刪除對手')]:
                            c.execute("INSERT INTO accounts(account_key,display_name,currency,account_type,account_group,bucket,created_at,updated_at) VALUES(?,?,'TWD','other','bank','living',?,?)",(key,label,stamp,stamp))
                        source=dict(c.execute("SELECT * FROM accounts WHERE account_key='DeleteOther'").fetchone())
                        expired_id='webop:'+str(uuid.uuid4())
                        old=datetime.now(f.TAIPEI)-timedelta(days=45)
                        expired={'id':expired_id,'kind':'empty','source':'DeleteOther','target':None,'source_before':source,
                                 'source_name':'合成先前到期','target_name':None,'transaction_ids':[],
                                 'created_at':old.isoformat(),'purge_after':(old+timedelta(days=30)).isoformat(),
                                 'restored_at':None,'after_fingerprint':'0'*64}
                        c.execute('INSERT INTO meta(key,value,updated_at) VALUES(?,?,?)',('finova.account-operation.v1:'+expired_id,json.dumps(expired),stamp))
                        c.commit()
                        ordinary=[]
                        for i,amount in enumerate(['6.25','7.50']):
                            body={'idempotency_key':'web:'+str(uuid.uuid4()),'type':'expense','amount':amount,'currency':'TWD',
                                  'account_key':'DeleteSource','category_key':'food','occurred_at':stamp,'merchant':'合成批次支出'+str(i)}
                            created=seed_create(c,seed_parse(body),now=datetime.now(f.TAIPEI),request_id=str(uuid.uuid4()),check_enabled=lambda:None,authorized=nullcontext)
                            ordinary.extend(created.ids)
                        send={'idempotency_key':'web:'+str(uuid.uuid4()),'type':'transfer','from_account_key':'DeleteOther',
                              'to_account_key':'DeleteSource','amount_out':'15','occurred_at':stamp,
                              'fee':{'amount':'1.25','category_key':'food'}}
                        transfer=seed_transfer(c,send,now=datetime.now(f.TAIPEI),request_id=str(uuid.uuid4()),check_enabled=lambda:None,authorized=nullcontext)
                        deleted_group=transfer.ids
                        if BULK_EDIT:
                            from finance_core.metadata_write import mutate as seed_metadata
                            change_origin={'source':'web','client':'wealth-dashboard','actor':'fixture@example.test','request_id':str(uuid.uuid4())}
                            category_id='webcat:'+str(uuid.uuid4())
                            for kind,body in [('categories',{'id':category_id,'name':'合成批次新分類','kind':'expense','parent_key':None}),
                                              ('tags',{'id':'webtag:'+str(uuid.uuid4()),'name':'合成批次標籤'})]:
                                seed_metadata(c,kind,'create',dict(body,idempotency_key='web:'+str(uuid.uuid4())),
                                              now=datetime.now(f.TAIPEI),origin=change_origin,check_enabled=lambda:None)
                    if ORGANIZATION:
                        from finance_core.write import delete_transaction
                        from finova_bridge import bulk_edit,templates
                        now=datetime.now(f.TAIPEI)
                        make_key=lambda:'web:'+str(uuid.uuid4())
                        for key,label in [('RefsSource','合成範本來源'),('RefsTarget','合成範本目標'),('RefsOther','合成帳務整理樣本')]:
                            c.execute("INSERT INTO accounts(account_key,display_name,currency,account_type,account_group,bucket,created_at,updated_at) VALUES(?,?,'TWD','other','bank','living',?,?)",(key,label,stamp,stamp))
                        c.commit()
                        source_category='webcat:'+str(uuid.uuid4())
                        seed_metadata(c,'categories','create',{'id':source_category,'name':'合成待合併分類','kind':'expense',
                            'parent_key':None,'idempotency_key':make_key()},now=now,origin=change_origin,check_enabled=lambda:None)
                        template_id='webtpl:'+str(uuid.uuid4())
                        templates.mutate(c,'create',{'id':template_id,'name':'合成轉移範本','idempotency_key':make_key(),
                            'template':{'type':'expense','amount':'1.25','currency':'TWD','account_key':'RefsSource',
                                        'category_key':source_category,'merchant':'測試','note':None,'tag_ids':[]}},
                            now=now,origin=change_origin,check_enabled=lambda:None)
                        def organization_entry(category,merchant):
                            draft=seed_parse({'idempotency_key':make_key(),'type':'expense','amount':'2.50','currency':'TWD',
                                'account_key':'RefsOther','category_key':category,'occurred_at':stamp,'merchant':merchant})
                            return seed_create(c,draft,now=now,request_id=str(uuid.uuid4()),check_enabled=lambda:None,authorized=nullcontext).ids[0]
                        category_tx=organization_entry(source_category,'合成分類合併交易')
                        undo_tx=organization_entry('food','合成批次復原交易')
                        purge_tx=organization_entry('food','合成到期清理交易')
                        delete_transaction(c,purge_tx,expected_version=1,now=now-timedelta(days=45),origin=change_origin)
                        tag_id=c.execute("SELECT tag_id FROM tags WHERE name='合成批次標籤'").fetchone()[0]
                        batch={'action':'add-tag','value':tag_id,'ids':[undo_tx]}
                        batch_plan,*_=bulk_edit.prepare(c,batch,now=now)
                        bulk_edit.mutate(c,dict(batch,expected_preview=batch_plan['proof'],idempotency_key=make_key()),
                            now=now,origin={**change_origin,'request_id':str(uuid.uuid4())},check_enabled=lambda:None)
                f.arm(run);edge.drop_cleanup_ack=True
                edge.drop_bulk_ack=BULK_EDIT
                with fixture_app(run,edge,f):ui(run,'account-cleanup-batch',cred)
                assert edge.drop_cleanup_ack is False and edge.drop_bulk_ack is False
                with closing(sqlite3.connect(db)) as c:
                    assert c.execute('SELECT COUNT(*) FROM transactions').fetchone()[0]==3+3*ADVANCED_MERGE+5*ACCOUNT_DELETE+ALIGNED_MERGE+2*ORGANIZATION
                    assert {r[0] for r in c.execute("SELECT id FROM transactions WHERE account_key='CleanupTarget'")}==set(seeded)
                    assert c.execute("SELECT COUNT(*) FROM transactions WHERE account_key='CleanupSource'").fetchone()[0]==0
                    assert c.execute("SELECT COUNT(*) FROM raw_events WHERE idempotency_key LIKE 'account-cleanup:%'").fetchone()[0]==5+2*ADVANCED_MERGE+2*ACCOUNT_DELETE+2*ALIGNED_MERGE+2*SINGLE_MERGE+2*ORGANIZATION
                    assert c.execute("SELECT COUNT(*) FROM transaction_history WHERE action='update'").fetchone()[0]==6+6*ADVANCED_MERGE+6*BULK_EDIT+2*BULK_FINANCIAL+2*ALIGNED_MERGE+3*ORGANIZATION
                    if ADVANCED_MERGE:
                        assert linked_rows(c,linked_ids)==[(id,key,3,amount,group,fee)
                                                          for id,key,_,amount,group,fee in original_linked]
                        assert c.execute("SELECT account_key FROM account_aliases WHERE alias='合成進階別名'").fetchone()[0]=='LinkedSource'
                        assert c.execute("SELECT opening_balance_minor FROM accounts WHERE account_key='LinkedTarget'").fetchone()[0]==20050
                        report['sqlite']['advanced_merge']={'financial_rows_added':0,'versions':[3,3,3],'target_opening_restored':True,'alias_preserved':True}
                    if ALIGNED_MERGE:
                        assert c.execute('SELECT account_key,version FROM transactions WHERE id=?',(aligned_id,)).fetchone()==('AlignedSource',3)
                        assert c.execute("SELECT opening_balance_minor FROM accounts WHERE account_key='AlignedTarget'").fetchone()[0]==20050
                        report['sqlite']['aligned_merge']={'opening_restored':True,'transaction_preserved':True}
                    if SINGLE_MERGE:
                        assert c.execute("SELECT opening_date,opening_balance_minor FROM accounts WHERE account_key='SingleTarget'").fetchone()==(None,None)
                        report['sqlite']['single_merge']={'unknown_restored':True}
                    if ACCOUNT_DELETE:
                        assert [r[2] for r in linked_rows(c,deleted_group)]==[2,2,2]
                        assert c.execute("SELECT COUNT(*) FROM transactions_trash").fetchone()[0]==0
                        assert c.execute("SELECT COUNT(*) FROM transaction_history WHERE action IN ('delete','restore')").fetchone()[0]==10+4*BULK_FINANCIAL+ORGANIZATION
                        report['sqlite']['account_delete']={'restored':5,'versions_preserved':True,'expired_rows_retained':1}
                    if BULK_EDIT:
                        assert c.execute("SELECT COUNT(*) FROM raw_events WHERE idempotency_key LIKE 'bulk-edit:%'").fetchone()[0]==3+3*BULK_FINANCIAL+ORGANIZATION
                        assert c.execute("SELECT COUNT(*) FROM transaction_tags").fetchone()[0]==0
                        versions=7 if BULK_FINANCIAL else 5
                        assert c.execute("SELECT COUNT(*) FROM transactions WHERE category_key=? AND id IN (?,?) AND version=?",
                                         (category_id,*ordinary,versions)).fetchone()[0]==2
                        report['sqlite']['bulk_edit']={'edited':2,'events':3,'versions':[5,5],'no_new_transactions':True}
                    if BULK_FINANCIAL:
                        assert c.execute("SELECT COUNT(*) FROM transactions WHERE account_key='DeleteOther' AND id IN (?,?)",
                                         ordinary).fetchone()[0]==2
                        flow=c.execute("SELECT action,COUNT(*) FROM transaction_history WHERE transaction_id IN (?,?) GROUP BY action",
                                       ordinary).fetchall()
                        assert dict(flow)=={'create':2,'delete':4,'restore':4,'update':8}
                        report['sqlite']['bulk_financial']={'moved_and_restored':2,'versions':[7,7],'empty_trash':True}
                    if ORGANIZATION:
                        assert c.execute('SELECT category_key,amount_minor FROM transactions WHERE id=?',(category_tx,)).fetchone()==('food',250)
                        assert c.execute('SELECT is_hidden FROM categories WHERE category_key=?',(source_category,)).fetchone()==(1,)
                        assert c.execute('SELECT version,amount_minor FROM transactions WHERE id=?',(undo_tx,)).fetchone()==(3,250)
                        assert [r[0] for r in c.execute('SELECT action FROM transaction_history WHERE transaction_id=? ORDER BY id',(purge_tx,))]==['create','delete','purge']
                        assert c.execute("SELECT COUNT(*) FROM raw_events WHERE event_type='finance_organization'").fetchone()[0]==3
                        data=templates.stored(c,template_id)['template']
                        assert data['account_key']=='RefsSource' and data['category_key']=='food'
                        report['sqlite']['organization']={'metadata_restored':True,'source_hidden':True,'audit_preserved':True,'operation_events':3}
                    assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok' and c.execute('PRAGMA foreign_key_check').fetchall()==[]
                report['sqlite']['account_cleanup_batch']={'financial_rows_added':0,'cleanup_events':5,'moved_ids_preserved':2,'row_updates':6,'schema_version':2,'lost_ack_replay_added':0}

        def card_fx_case():
            assert CARD_FX
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp); db,cred,_=read_fixture(run,f,engine)
                migrate_fixture(run,f)
                now=datetime.now(f.TAIPEI)
                stamp=now.replace(microsecond=0).isoformat()
                close=now.date()-timedelta(days=1)
                opening=close-timedelta(days=65)
                with closing(sqlite3.connect(db)) as c, c:
                    c.execute("INSERT INTO accounts(account_key,display_name,account_type,account_group,currency,bucket,opening_date,opening_balance_minor,created_at,updated_at) VALUES('PBank','合成付款銀行','other','bank','TWD','living',?,200000,?,?)",(opening.isoformat(),stamp,stamp))
                    c.execute("INSERT INTO accounts(account_key,display_name,account_type,account_group,currency,bucket,is_debt,opening_date,opening_balance_minor,statement_day,due_day,created_at,updated_at) VALUES('PCard','合成信用卡','credit_card','credit_card','TWD','living',1,?,0,?,5,?,?)",(opening.isoformat(),close.day,stamp,stamp))
                f.arm(run)
                with fixture_app(run,edge,f):
                    ui(run,'card-fx-batch',cred,[200],cardFixture={'close':close.isoformat(),'opening':opening.isoformat(),'today':now.date().isoformat(),'mapped':FOREIGN})
                with closing(sqlite3.connect(db)) as c:
                    assert c.execute("SELECT transaction_type,signed_amount_minor FROM transactions WHERE account_key='PCard' ORDER BY id").fetchall()==[
                        ('expense',-10000),('adjustment',3000),('credit_card_payment',3000),('credit_card_payment',4000)]
                    fee=c.execute("SELECT currency,amount_minor FROM transactions WHERE fee_of_transaction_id IS NOT NULL").fetchall()
                    assert fee==[('TWD',600)]
                    assert c.execute("SELECT currency,amount_minor,version FROM transactions WHERE transfer_leg='in' AND transaction_type='transfer'").fetchall()==[('USD',2150,3)]
                    assert c.execute("SELECT COUNT(*) FROM transactions_trash").fetchone()[0]==0
                    assert c.execute("SELECT COUNT(*) FROM raw_events WHERE event_type='finance_card_refund'").fetchone()[0]==1
                    assert c.execute("SELECT COUNT(*) FROM raw_events WHERE event_type='finance_card_statement'").fetchone()[0]==5
                    assert c.execute("SELECT COUNT(*) FROM meta WHERE substr(key,1,21)='finova.card-match.v1:'").fetchone()[0]==2
                    assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok' and c.execute('PRAGMA foreign_key_check').fetchall()==[]
                report['sqlite']['card_fx']={'card_rows':4,'fx_restored_versions':3,'refund_events':1,
                                            'statement_events':5,'trash_empty':True}

        def planning_case():
            assert PLANNING
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp); db,cred,_=read_fixture(run,f,engine)
                migrate_fixture(run,f)
                now=datetime.now(f.TAIPEI)
                stamp=now.replace(microsecond=0).isoformat()
                opening=now.date()-timedelta(days=35)
                with closing(sqlite3.connect(db)) as c, c:
                    c.execute("INSERT INTO accounts(account_key,display_name,account_type,account_group,currency,bucket,opening_date,opening_balance_minor,created_at,updated_at) VALUES('QBank','合成目標銀行','other','bank','TWD','living',?,125000,?,?)",(opening.isoformat(),stamp,stamp))
                f.arm(run)
                with fixture_app(run,edge,f):
                    ui(run,'planning-batch',cred,[200],planFixture={'today':now.date().isoformat()})
                with closing(sqlite3.connect(db)) as c:
                    assert c.execute("SELECT amount_minor,rollover FROM budgets ORDER BY effective_from").fetchall()==[(10000,1),(12000,1)]
                    assert c.execute("SELECT COUNT(*) FROM project_budgets").fetchone()[0]==1
                    assert c.execute("SELECT COUNT(*) FROM savings_goals").fetchone()[0]==2
                    assert c.execute("SELECT amount_minor FROM savings_goal_entries ORDER BY rowid").fetchall()==[(30000,),(-5000,)]
                    assert c.execute("SELECT status FROM recurring_occurrences").fetchall()==[('confirmed',)]
                    assert c.execute("SELECT amount_minor FROM transactions WHERE project_id IS NOT NULL").fetchall()==[(8000,)]
                    assert c.execute("SELECT amount_minor FROM transactions WHERE recurring_rule_id IS NOT NULL").fetchall()==[(2000,)]
                    assert c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]==3
                    assert c.execute("SELECT COUNT(*) FROM raw_events WHERE event_type='finance_planning'").fetchone()[0]==10
                    assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok' and c.execute('PRAGMA foreign_key_check').fetchall()==[]
                report['sqlite']['planning']={'budget_rows':2,'project_expenses':1,'goals':2,'goal_entries':2,
                                              'confirmed_occurrences':1,'planning_audits':10}

        def foreign_case():
            assert FOREIGN
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp);db,cred,_=read_fixture(run,f,engine)
                migrate_fixture(run,f)
                now=datetime.now(f.TAIPEI)
                stamp=now.replace(microsecond=0).isoformat()
                today=now.date().isoformat()
                opening=(now.date()-timedelta(days=40)).isoformat()
                with closing(sqlite3.connect(db)) as c,c:
                    c.execute("""INSERT INTO accounts(account_key,display_name,account_type,account_group,currency,bucket,
                        opening_date,opening_balance_minor,created_at,updated_at) VALUES
                        ('RUSD','合成美元日常','other','bank','USD','living',?,5000,?,?)""",(opening,stamp,stamp))
                    c.executemany("""INSERT INTO categories(category_key,display_name,kind,parent_category,created_at,updated_at)
                        VALUES(?,?,'expense',?,?,?)""",[(key,name,parent,stamp,stamp) for key,name,parent in
                        [('RSource','合成舊主分類',None),('RTarget','合成新主分類',None),('RLeaf','合成子分類','RSource')]])
                    c.execute("INSERT INTO category_aliases VALUES('合成別名','RSource',?)",(stamp,))
                    c.executemany("""INSERT INTO budgets(budget_id,category_key,currency,amount_minor,effective_from,created_at,updated_at)
                        VALUES(?,?,'USD',?,?,?,?)""",[(key,key,amount,today[:7],stamp,stamp) for key,amount in
                        [('RSource',3450),('RTarget',5175)]])
                f.arm(run)
                with fixture_app(run,edge,f):
                    ui(run,'foreign-batch',cred,[200],foreignFixture={'today':today})
                with closing(sqlite3.connect(db)) as c:
                    rows=c.execute("""SELECT transaction_type,currency,amount_minor,version FROM transactions
                                      WHERE account_key='RUSD' ORDER BY id""").fetchall()
                    assert rows==[('expense','USD',1234,2),('expense','USD',425,1)]
                    assert c.execute("SELECT parent_category FROM categories WHERE category_key='RLeaf'").fetchone()==('RTarget',)
                    assert c.execute("SELECT category_key FROM category_aliases WHERE alias='合成別名'").fetchone()==('RTarget',)
                    assert c.execute("SELECT category_key,amount_minor FROM budgets").fetchall()==[('RTarget',5175)]
                    assert c.execute("SELECT COUNT(*) FROM transactions_trash").fetchone()==(0,)
                    assert c.execute('PRAGMA integrity_check').fetchone()==('ok',) and c.execute('PRAGMA foreign_key_check').fetchall()==[]
                report['sqlite']['foreign']={'original_minor_units':[1234,425],'bulk_version':2,'child_alias_moved':True,
                                             'budget_retained':True,'trash_empty':True}

        def completion_case():
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp);db,cred,_=read_fixture(run,f,engine)
                migrate_fixture(run,f)
                now=datetime.now(f.TAIPEI)
                stamp=now.replace(microsecond=0).isoformat()
                opening=(now.date()-timedelta(days=40)).isoformat()
                with closing(sqlite3.connect(db)) as c,c:
                    c.execute("""INSERT INTO accounts(account_key,display_name,account_type,account_group,currency,bucket,
                        opening_date,opening_balance_minor,created_at,updated_at) VALUES
                        ('SUSD','合成美元銀行','other','bank','USD','living',?,5000,?,?)""",(opening,stamp,stamp))
                f.arm(run)
                with fixture_app(run,edge,f):
                    ui(run,'completion-batch',cred,[200],completionFixture={'today':now.date().isoformat()})
                with closing(sqlite3.connect(db)) as c:
                    assert c.execute("SELECT transaction_type,currency,amount_minor FROM transactions WHERE account_key='SUSD' ORDER BY id").fetchall()==[
                        ('expense','USD',368),('transfer','USD',1245),('transfer','USD',510)]
                    assert c.execute("SELECT count(*) FROM raw_events WHERE event_type='finance_obligation'").fetchone()==(2,)
                    assert c.execute("SELECT count(*) FROM raw_events WHERE event_type='finance_record_extras'").fetchone()==(2,)
                    assert c.execute("SELECT count(*) FROM meta WHERE key LIKE 'finova.receipt-photo.v1:%'").fetchone()==(1,)
                    assert c.execute('PRAGMA integrity_check').fetchone()==('ok',) and c.execute('PRAGMA foreign_key_check').fetchall()==[]
                report['sqlite']['completion']={'expenses':1,'obligation_movements':2,'receipt_photos':1,'record_metadata_changes':2}

        if mode=='completion':
            completion_case()
            return report

        if mode=='foreign':
            foreign_case()
            card_fx_case()
            return report

        if mode=='planning':
            planning_case()
            return report

        if mode=='card-fx':
            card_fx_case()
            return report

        if mode=='cleanup':
            cleanup_case()
            return report

        if mode=='account-tools':
            account_tools_case()
            return report

        if mode=='efficiency':
            efficiency_case()
            return report

        if mode=='search':
            search_case()
            return report

        if mode=='accounts':
            accounts_case()
            return report

        if mode=='daily':
            daily_case()
            return report

        if mode=='operator':
            assert V2
            operator_case()
            return report

        if mode=='history':
            history_case()
            return report

        with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
            run=Path(temp)
            _,cred,seed=read_fixture(run,f,engine,labels=mode!='red')
            original=f.sql_snapshot(run)
            with fixture_app(run,edge,f) as (_, state):
                assert state=='off'
                if mode=='red':
                    # Same positive auth and mobile navigation assertion as GREEN.
                    browser(run,engine,'layout',edge,peer,cred,pins=current,seed=seed)
                    raise RuntimeError('unexpected_red_pass')
                report['served_dist_sha256_verified'] = preflight_assets()
                ask('anonymous_catalog_off',401,'GET',f.CAT,error='AUTH_EXPIRED')
                ask('anonymous_capabilities',401,'GET',f.API+'capabilities',error='AUTH_EXPIRED')
                ask('anonymous_history',401,'GET',f.API+'history?from=2026-11-01&to=2026-11-30',error='AUTH_EXPIRED')
                if BATCH:
                    for suffix in (('metadata',) if DAILY else ()) + ('settings','trash','report?from=2026-11-01&to=2026-11-30','transactions/1/history'):
                        ask('anonymous_portal_'+suffix.split('?')[0].replace('/','_'),401,'GET',f.API+'portal/'+suffix,error='AUTH_EXPIRED')
                    for action in ('update','delete','restore'):
                        ask('anonymous_'+action,401,'POST',f.API+'portal/transactions/1/'+action,headers=std,body={},error='AUTH_EXPIRED')
                if DAILY:
                    for suffix in ('transfers','categories/create','categories/update','tags/create','tags/update','tags/delete'):
                        ask('anonymous_daily_'+suffix.replace('/','_'),401,'POST',f.API+'portal/'+suffix,headers=std,body={},error='AUTH_EXPIRED')
                if ACCOUNTS:
                    ask('anonymous_accounts_read',401,'GET',f.API+'portal/accounts',error='AUTH_EXPIRED')
                    for suffix in ('accounts/create','accounts/update','opening/preview','opening/confirm','reconcile/preview','reconcile/confirm'):
                        ask('anonymous_accounts_'+suffix.replace('/','_'),401,'POST',f.API+'portal/'+suffix,headers=std,body={},error='AUTH_EXPIRED')
                ask('anonymous_write_off',401,'POST',f.TX,headers=std,body=f.payload(),error='AUTH_EXPIRED')
                ask('unknown_api_not_shell',404,'GET',f.API+'not-an-endpoint',error='NOT_FOUND')
                identity = ask('positive_fixture_auth',200,'POST',f.LOGIN,headers=std,body={'credential':cred})['access_token']
                ask('authenticated_catalog_control',200,'GET',f.CAT,headers=auth(identity))
                caps=ask('authenticated_capabilities',200,'GET',f.API+'capabilities',headers=auth(identity))
                assert caps['features']['cash_expense_history'] and caps['features']['income_create']==V2
                if BATCH:
                    ask('portal_settings_read',200,'GET',f.API+'portal/settings',headers=auth(identity))
                    ask('portal_report_read',200,'GET',f.API+'portal/report?from=2026-11-01&to=2026-11-30',headers=auth(identity))
                    ask('report_unknown_selector',400,'GET',f.API+'portal/report?from=2026-11-01&to=2026-11-30&q=bad',headers=auth(identity),error='VALIDATION_ERROR')
                    for action in ('update','delete','restore'):
                        ask('paused_'+action,405,'POST',f.API+'portal/transactions/1/'+action,headers=std|auth(identity),body={},error='METHOD_NOT_ALLOWED',allow='GET')
                if DAILY:
                    for suffix in ('transfers','categories/create','tags/create'):
                        ask('paused_daily_'+suffix.replace('/','_'),405,'POST',f.API+'portal/'+suffix,headers=std|auth(identity),body={},error='METHOD_NOT_ALLOWED',allow='GET')
                if ACCOUNTS:
                    for suffix in ('accounts/create','accounts/update','opening/preview','opening/confirm','reconcile/preview','reconcile/confirm'):
                        ask('paused_accounts_'+suffix.replace('/','_'),405,'POST',f.API+'portal/'+suffix,headers=std|auth(identity),body={},error='METHOD_NOT_ALLOWED',allow='GET')
                ask('history_rejects_unknown_selector',400,'GET',f.API+'history?from=2026-11-01&to=2026-11-30&q=anything',headers=auth(identity),error='VALIDATION_ERROR')
                ask('paused_authenticated_write',405,'POST',f.TX,headers=std|auth(identity),body=f.payload(),error='METHOD_NOT_ALLOWED',allow='GET')
                ask('no_new_date_selector',400,'GET',f.TX+'?from=2026-01-01&to=2026-01-02',headers=auth(identity),error='VALIDATION_ERROR')
                ask('no_write_to_categories',404,'POST',f.API+'categories',headers=std|auth(identity),body={},error='NOT_FOUND')
                for label,h in {'null_origin':std|{'Origin':'null'},'sibling_origin':std|{'Origin':sibling},
                                'wrong_fetch_site':std|{'Sec-Fetch-Site':'same-site'},
                                'no_csrf':{k:v for k,v in std.items() if k!='X-Ledger-CSRF'}}.items():
                    ask('login_'+label,403,'POST',f.LOGIN,headers=h,body={'credential':cred},error='FORBIDDEN')
                    ask('expense_'+label,403,'POST',f.TX,headers=h|auth(identity),body=f.payload(),error='FORBIDDEN')
                    if BATCH:
                        for action in ('update','delete','restore'):
                            ask(action+'_'+label,403,'POST',f.API+'portal/transactions/1/'+action,headers=h|auth(identity),body={},error='FORBIDDEN')
                    if DAILY:
                        for suffix in ('transfers','categories/create','tags/create'):
                            ask('daily_'+suffix.replace('/','_')+'_'+label,403,'POST',f.API+'portal/'+suffix,headers=h|auth(identity),body={},error='FORBIDDEN')
                    if ACCOUNTS:
                        for suffix in ('accounts/create','accounts/update','opening/preview','opening/confirm','reconcile/preview','reconcile/confirm'):
                            ask('accounts_'+suffix.replace('/','_')+'_'+label,403,'POST',f.API+'portal/'+suffix,headers=h|auth(identity),body={},error='FORBIDDEN')
                ask('control_revoke',200,'POST',f.LOGOUT,headers=std|auth(identity),body={})
                edge.delay_recent=run/'release.flag'
                try:
                    layout=ui(run,'layout',cred,seed=seed,latch=str(edge.delay_recent))
                finally:
                    edge.delay_recent=None
                ask('browser_logout_revoked',401,'GET',f.CAT,headers=auth(layout['token']),error='AUTH_EXPIRED')
                assert any(x['path']=='/during-login' and x['status']==200 and x['referer']=='absent' for x in peer.capture)
                assert all(not (x['cookie'] or x['authorization']) and x['referer'] in ('absent','local-peer','exact') for x in peer.capture), 'sibling_no_leak'
                report['sibling'] = {'same_host_distinct_https_ports':True,'sibling_credential_headers':0,'sibling_private_referer':0,'sibling_observed_requests':len(peer.capture)}
            assert f.sql_snapshot(run)==original
            with fixture_app(run,edge,f,seconds=5) as (_, state):
                assert state=='off'
                expired=ui(run,'expiry',cred)
                ask('expired_bearer_server_refused',401,'GET',f.CAT,headers=auth(expired['token']),error='AUTH_EXPIRED')
            assert f.sql_snapshot(run)==original
            report['sqlite']['layout_anonymous_and_paused_rows_changed']=0

        with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
            run=Path(temp)
            db,cred,_=read_fixture(run,f,engine)
            original=f.sql_snapshot(run)
            with fixture_app(run,edge,f,OLD) as (_, state):
                assert state=='off'
                draft=ui(run,'old',cred,[405])['drafts']
            assert f.sql_snapshot(run)==original
            with fixture_app(run,edge,f) as (_, state):
                assert state=='off'
                ui(run,'off',cred,[405,405],drafts=draft)
            assert f.sql_snapshot(run)==original
            report['sqlite']['predecessor_upgrade_off_rows_changed']=0
            f.arm(run)
            with fixture_app(run,edge,f) as (proc, state):
                assert state=='on'
                ask('anonymous_write_on',401,'POST',f.TX,headers=std,body=f.payload(),error='AUTH_EXPIRED')
                assert f.sql_snapshot(run)==original
                replay=ui(run,'on',cred,[200],drafts=draft)
                added=f.sql_snapshot(run)
                f.expect_inserts(original,added,1)
                token=ask('replay_readback_login',200,'POST',f.LOGIN,headers=std,body={'credential':cred})['access_token']
                get=ask('replayed_detail_readback',200,'GET',f.TX+'/'+str(replay['id']),headers=auth(token))
                assert get['merchant']==draft[0]['body']['merchant'] and get['id']==replay['id']
                ask('replay_readback_logout',200,'POST',f.LOGOUT,headers=std|auth(token),body={})
                report['sqlite']['upgrade_replay_added']={'transactions':1,'raw_events':1}
                edge.drop_ack=True
                online=ui(run,'online-lost',cred,[200])['drafts']
                assert not edge.drop_ack
                assert any(x.get('dropped_after_backend_response') for x in report['ui']['online-lost']['transport']['posts'])
                committed=f.sql_snapshot(run)
                f.expect_inserts(added,committed,1)
                report['sqlite']['explicit_online_capture_added']={'transactions':1,'raw_events':1}
                ui(run,'retry',cred,[200],drafts=online)
                assert f.sql_snapshot(run)==committed
                report['sqlite']['same_key_browser_retry_rows_changed']=0
                both=ui(run,'collect',cred)['drafts']
                assert f.sql_snapshot(run)==committed
                token=ask('conflict_setup_owner',200,'POST',f.LOGIN,headers=std,body={'credential':cred})['access_token']
                setup=both[0]['body']|{'amount':'96','merchant':'合成｜既有同鍵但不同內容'}
                assert ask('fixture_conflict_setup',200,'POST',f.TX,headers=std|auth(token),body=setup)['status']=='created'
                ask('conflict_setup_logout',200,'POST',f.LOGOUT,headers=std|auth(token),body={})
                after_setup=f.sql_snapshot(run); f.expect_inserts(committed,after_setup,1)
                ui(run,'conflict',cred,[409,200],drafts=both)
                after_conflict=f.sql_snapshot(run); f.expect_inserts(after_setup,after_conflict,1)
                report['sqlite']['409_next_added']={'transactions':1,'raw_events':1}
                (run/'write.enabled').unlink()
                proc.send_signal(signal.SIGUSR1)
                import select
                assert select.select([proc.stdout],[],[],6)[0]
                assert proc.stdout.readline()=='FINOVA_WEB_OFF_DRAINED\n'
                token=ask('cutoff_owner',200,'POST',f.LOGIN,headers=std,body={'credential':cred})['access_token']
                ask('disarm_drained_refuses',405,'POST',f.TX,headers=std|auth(token),body=f.payload(),error='METHOD_NOT_ALLOWED',allow='GET')
                ask('cutoff_owner_logout',200,'POST',f.LOGOUT,headers=std|auth(token),body={})
                assert f.sql_snapshot(run)==after_conflict
                report['sqlite']['disarm_rows_changed']=0
            with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
                assert c.execute('PRAGMA journal_mode').fetchone()==('wal',)
                assert c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()==('2' if V2 else '1',)
            report['sqlite']['v2_wal' if V2 else 'v1_wal']=True

        history_case()

        for phase in ('empty','error'):
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp)
                db,cred,_=read_fixture(run,f,engine)
                if phase=='empty':
                    with closing(sqlite3.connect(db)) as c:
                        c.execute('DELETE FROM transactions'); c.commit()
                original=f.sql_snapshot(run)
                with fixture_app(run,edge,f) as (_,state):
                    assert state=='off'
                    missing=db.with_name('held.fixture')
                    if phase=='error':
                        db.rename(missing)
                    try:
                        ui(run,phase,cred)
                    finally:
                        if phase=='error': missing.rename(db)
                assert f.sql_snapshot(run)==original
        if V2:
            with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                run=Path(temp)
                db,cred,_=read_fixture(run,f,engine)
                stamp=datetime.now(f.TAIPEI).replace(microsecond=0).isoformat()
                with closing(sqlite3.connect(db)) as c:
                    c.execute("INSERT INTO accounts(account_key,display_name,currency,account_type,bucket,created_at,updated_at) VALUES('ESunBank','合成銀行','TWD','cash','living',?,?)",(stamp,stamp))
                    c.execute("INSERT INTO categories(category_key,display_name,parent_category,created_at,updated_at) VALUES('food.lunch','合成午餐分類','food',?,?)",(stamp,stamp))
                    c.commit()
                original=f.sql_snapshot(run)
                f.arm(run)
                with fixture_app(run,edge,f) as (_,state):
                    assert state=='on'
                    ui(run,'income-bank',cred,[200,200])
                after=f.sql_snapshot(run)
                f.expect_inserts(original,after,2)
                fallback=Path('/fixture/candidate/fallback')
                with fixture_app(run,edge,f,runtime=fallback) as (_,state):
                    assert state=='on'
                    ui(run,'compat',cred,[],pins=pins(fallback),oldCache=current['cache'])
                assert f.sql_snapshot(run)==after
                report['sqlite']['compatible_fallback_rows_changed']=0
                report['sqlite']['income_bank_added']={'transactions':2,'raw_events':2,'history':2}
            if BATCH:
                with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                    run=Path(temp);db,cred,_=read_fixture(run,f,engine)
                    f.arm(run)
                    with fixture_app(run,edge,f) as (_,state):
                        assert state=='on'
                        ui(run,'portal-batch',cred)
                    with closing(sqlite3.connect(db)) as c:
                        assert c.execute('SELECT COUNT(*) FROM transactions_trash').fetchone()[0]==0
                        assert c.execute('SELECT COUNT(*) FROM transaction_history').fetchone()[0]==4
                        assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
                    report['sqlite']['portal_batch']={'updates':2,'deletes':1,'restores':1,'trash_remaining':0}
                with tempfile.TemporaryDirectory(dir=root,prefix='v1-replay-') as temp:
                    run=Path(temp);db,cred,_=read_fixture(run,f,engine);f.arm(run)
                    with fixture_app(run,edge,f):ui(run,'home-sync',cred,[200])
                    report['sqlite']['home_refresh_after_create']=True
            if DAILY:daily_case()
            if ACCOUNTS:accounts_case()
            if SEARCH:search_case()
            if EFFICIENCY:efficiency_case()
            if ACCOUNT_TOOLS:account_tools_case()
            if CLEANUP:cleanup_case()
            if CARD_FX:card_fx_case()
            if PLANNING:planning_case()
            if FOREIGN:foreign_case()
            if COMPLETION:completion_case()
            operator_case()
        return report


def main():
    assert __debug__ and os.geteuid() != 0
    assert {p.name for p in Path('/sys/class/net').iterdir()} == {'lo'}
    assert re.search(r'^CapEff:\s+0+$',Path('/proc/self/status').read_text(),re.M)
    engine, mode = sys.argv[1:]
    assert engine in ('chromium','webkit') and mode in ('red','full','history','operator','daily','accounts','search','efficiency','account-tools','cleanup','card-fx','planning','foreign','completion')
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir='/tmp',prefix='finova-portal-') as temp:
        root = Path(temp)
        os.chdir(root)
        rp, f = prev.configure(root,'127.0.0.1')
        if V2:
            # Compare exactly the original columns before/after an additive
            # migration, and independently prove every new native history/audit.
            from collections import Counter
            from finance_core.schema_v1 import V1_DATA_TABLES
            specs={}
            def snapshot(run):
                p=f.sandbox_db(run)
                with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)) as c:
                    if not specs:
                        for table in V1_DATA_TABLES:
                            specs[table]=[r[1] for r in c.execute('PRAGMA table_info('+table+')')]
                    result={table:Counter(tuple(row) for row in c.execute('SELECT '+','.join(cols)+' FROM '+table)) for table,cols in specs.items()}
                    result['sqlite_sequence']=Counter(tuple(row) for row in c.execute("SELECT * FROM sqlite_sequence WHERE name IN ('transactions','raw_events','balance_snapshots','loan_payments')"))
                    # The schema_version row is expected to change, and only it.
                    result['meta']=Counter(tuple(row) for row in c.execute("SELECT * FROM meta WHERE key<>'schema_version'"))
                    if c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]=='2':
                        native=c.execute("SELECT COUNT(*) FROM transactions WHERE source='web'").fetchone()[0]
                        assert c.execute('SELECT COUNT(*) FROM transaction_history').fetchone()[0]==native
                        assert c.execute("SELECT COUNT(*) FROM raw_events WHERE source='web'").fetchone()[0]==native
                        assert c.execute("SELECT COUNT(*) FROM transactions WHERE source='web' AND (amount_minor IS NULL OR signed_amount_minor IS NULL OR version<>1)").fetchone()[0]==0
                    return result
            f.sql_snapshot=snapshot
        print(json.dumps(suite(rp,f,root,engine,mode),ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        src = traceback.extract_tb(exc.__traceback__)[-1]
        print(f'FIXTURE_FAIL {type(exc).__name__} {Path(src.filename).name}:{src.lineno}',file=sys.stderr)
        if exc.args and isinstance(exc.args[0],str) and re.fullmatch(r'[a-z0-9_/-]+',exc.args[0]):
            print(f'FIXTURE_FAIL cell {exc.args[0]}',file=sys.stderr)
        sys.exit(1)
