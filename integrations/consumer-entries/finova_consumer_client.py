"""Stdlib client for the private Finova consumer socket."""
import json
import socket

SOCKET = '/home/ubuntu/data/finance/.finova-consumers/ledger.sock'
RESPONSE_LIMIT = 1024*1024


def call(action, channel, data, *, path=SOCKET):
    payload = json.dumps({'action': action, 'channel': channel, 'data': data}, ensure_ascii=False)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
            stream.settimeout(12)
            stream.connect(path)
            stream.sendall(payload.encode() + b'\n')
            with stream.makefile('rb') as reply:
                line = reply.readline(RESPONSE_LIMIT)
            if not line.endswith(b'\n'):
                raise ValueError()
            return json.loads(line)
    except (OSError, ValueError):
        return {'ok': False, 'status': 'error', 'code': 'WRITE_SERVICE_UNAVAILABLE',
                'error': 'Finova 暫時無法取得結果，請用原識別鍵重試'}
