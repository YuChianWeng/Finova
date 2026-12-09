"""Authenticated n8n webhook adapter. The local Finova process owns the ledger."""
import base64
import hashlib
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path

from finova_consumer_client import call

SOCKET = '/home/node/data/finance/.finova-consumers/ledger.sock'
SECRET = Path(__file__).resolve().with_name('.intake-key')
KINDS = {'支出':'expense','花費':'expense','消費':'expense','收入':'income','利息':'loan_interest_payment',
         '貸款利息':'loan_interest_payment','還本金':'loan_principal_repayment','貸款本金':'loan_principal_repayment',
         'loan_interest':'loan_interest_payment','loan_principal':'loan_principal_repayment'}
LIMIT = 12000


def authenticate(packet, secret):
    if not secret or set(packet) != {'envelope','proof'}:
        return None
    envelope, proof = packet['envelope'], packet['proof']
    if not isinstance(envelope,str) or not isinstance(proof,str) or len(proof) != 64:
        return None
    expected = hashlib.sha256(envelope.encode('ascii') + b'.' + secret).hexdigest()
    if not compare_digest(expected,proof.lower()):
        return None
    payload = json.loads(base64.b64decode(envelope,validate=True), parse_float=str)
    return payload if isinstance(payload,dict) else None


NOTICE_FIELDS = {'event_type', 'app', 'title', 'body'}


def translate(payload):
    if payload.get('event_type') == 'finance_notification':
        if not set(payload) <= NOTICE_FIELDS:
            raise ValueError('通知欄位錯誤')
        return 'notification', {field: payload[field] for field in ('app', 'title', 'body') if field in payload}
    if payload.get('event_type', 'finance_transaction') != 'finance_transaction':
        raise ValueError('請從 Finova「對帳」處理餘額資料')
    kind = payload.get('transaction_type') or payload.get('type') or 'expense'
    kind = KINDS.get(kind, kind)
    if kind not in ('expense','income','loan_interest_payment','loan_principal_repayment'):
        raise ValueError('捷徑只支援一般收支與指定貸款的還款')
    amount = payload.get('amount')
    if amount is not None and not isinstance(amount, bool):
        amount = str(amount).strip().removeprefix('-')
    key = payload.get('idempotency_key')
    if not isinstance(key, str) or not key.strip():
        raise ValueError('請保留原請求的 idempotency_key')
    data = {'type':kind, 'amount':amount, 'account':payload.get('account'), 'category':payload.get('category'),
            'timestamp':payload.get('timestamp') or payload.get('created_at'), 'currency':payload.get('currency'),
            'merchant':payload.get('merchant'), 'note':payload.get('note'), 'idempotency_key':key.strip()}
    if kind in ('loan_interest_payment','loan_principal_repayment'):
        data['loan_key'] = payload.get('loan_key') or payload.get('loan')
        if not data['loan_key']:
            raise ValueError('貸款還款須指定 loan_key')
    dry = payload.get('dry_run', False)
    if dry not in (True, False, 'true', 'false', '1', '0', 'yes', 'no'):
        raise ValueError('dry_run 須為布林值')
    return 'preview' if dry in (True,'true','1','yes') else 'record', data


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, result):
        raw = json.dumps(result, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == '/health':
            self.reply(200, {'ok':True,'service':'finova-intake-v2','configured':bool(self.server.secret)})
        else:
            self.reply(404, {'ok':False})

    def do_POST(self):
        if self.path != '/intake':
            self.reply(404, {'ok':False})
            return
        try:
            self.connection.settimeout(8)
            length = int(self.headers.get('Content-Length','0'))
            if not 0 < length <= LIMIT:
                raise ValueError('請求大小無效')
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload,dict):
                raise ValueError('請求格式無效')
            payload = authenticate(payload,self.server.secret)
            if payload is None:
                self.reply(403, {'ok':False,'status':'error','code':'FORBIDDEN','error':'請核對捷徑的存取碼'})
                return
            operation, data = translate(payload)
        except (ValueError, TypeError, TimeoutError):
            self.reply(422, {'ok':False,'status':'error','code':'VALIDATION_ERROR','error':'請核對捷徑輸入、請求識別鍵與記帳類型'})
            return
        result = call(operation, 'iphone', data, path=SOCKET)
        if not result.get('ok'):
            status = {'WRITE_SERVICE_UNAVAILABLE':503,'METHOD_NOT_ALLOWED':503,'IDEMPOTENCY_CONFLICT':409}.get(result.get('code'),422)
            self.reply(status, result)
            return
        result['storage_mode'] = 'sqlite'
        self.reply(200, result)

    def log_request(self, code='-', size='-'):
        print(f'finance-intake status={code}', flush=True)


if __name__ == '__main__':
    try:
        secret = SECRET.read_bytes().strip()
        if len(secret) != 64:
            raise ValueError()
        int(secret,16)
    except (OSError,ValueError):
        secret = None
    with ThreadingHTTPServer(('0.0.0.0',8787), Handler) as server:
        server.secret = secret
        server.serve_forever()
