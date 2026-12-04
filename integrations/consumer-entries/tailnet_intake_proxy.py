"""Relay a single Finova webhook from local Tailscale Serve to n8n."""
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import urlsplit

from finance_intake_server import authenticate

PREFIX = '/finova-intake'
LIMIT = 12000
RETRY_KEY = re.compile(r'iphone:(?:[0-9]{3}(?:-[0-9]{3}){5}|[0-9]{9}-[0-9]{9})\Z')


class Handler(BaseHTTPRequestHandler):
    def reply(self,status,result):
        self.send_response(status)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(result)))
        self.end_headers()
        self.wfile.write(result)

    def problem(self,status,code,message):
        self.reply(status,json.dumps({'ok':False,'status':'error','code':code,'error':message},ensure_ascii=False).encode())

    def do_POST(self):
        if self.path != PREFIX:
            self.send_error(404)
            return
        try:
            self.connection.settimeout(8)
            size = int(self.headers.get('Content-Length','0'))
            if self.headers.get_content_type()!='application/json' or not 0<size<=LIMIT:
                self.send_error(400)
                return
            data = self.rfile.read(size)
            packet = json.loads(data)
            payload = authenticate(packet,self.server.secret) if isinstance(packet,dict) else None
        except (ValueError,TypeError,TimeoutError):
            self.send_error(400)
            return
        if payload is None:
            self.problem(403,'FORBIDDEN','請核對捷徑的存取碼')
            return
        if payload == {'event_type': 'finance_shortcut_catalog'}:
            from finova_v1.errors import ApiError
            from shortcut_catalog import read_shortcut_catalog
            try:
                catalog = read_shortcut_catalog(self.server.catalog_store)
            except (OSError, ValueError, sqlite3.Error, ApiError):
                self.problem(503,'WRITE_SERVICE_UNAVAILABLE','暫時無法讀取帳戶和分類，請稍後重試')
                return
            self.reply(200,json.dumps(catalog,ensure_ascii=False).encode())
            return
        if payload.get('shortcut_version') == 'menu-1':
            key = payload.get('idempotency_key')
            if not isinstance(key,str) or not RETRY_KEY.fullmatch(key):
                self.problem(422,'VALIDATION_ERROR','剪貼簿中沒有上一筆 Finova 識別鍵')
                return
        target = self.server.target
        origin = HTTPConnection(target.hostname,target.port,timeout=15)
        try:
            origin.request('POST',target.path,data,{'Content-Type':'application/json'})
            response = origin.getresponse()
            status = response.status
            result = response.read(32000)
        except (OSError,HTTPException):
            self.problem(502,'WRITE_SERVICE_UNAVAILABLE','未收到 Finova 回覆，請用原識別鍵重試')
            return
        finally:
            origin.close()
        try:
            outcome = json.loads(result)
            if not isinstance(outcome,dict) or not isinstance(outcome.get('ok'),bool):
                raise ValueError()
        except ValueError:
            self.problem(502,'WRITE_SERVICE_UNAVAILABLE','請核對輸入。若要重送，請保留原識別鍵')
            return
        self.reply(status,result)

    def log_request(self, code='-', size='-'):
        print(f'finova-iphone status={code}',flush=True)


if __name__=='__main__':
    sys.path.insert(0,'/opt/finova-instance/runtime')
    from finova_v2.store import Store
    target = urlsplit(Path(sys.argv[1]).read_text().strip())
    secret = Path(sys.argv[2]).read_bytes().strip()
    if (target.scheme!='http' or not target.hostname or target.username or target.password
            or target.query or target.fragment or not target.path.startswith('/webhook/') or len(secret)!=64):
        raise SystemExit('Expected the fixed internal n8n Finova webhook')
    with ThreadingHTTPServer(('127.0.0.1',18455),Handler) as server:
        server.target = target
        server.secret = secret
        server.catalog_store = Store(Path('/home/ubuntu/data/finance/finance.db'))
        server.serve_forever()
