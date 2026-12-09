from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
from socketserver import UnixStreamServer
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace

from finova_v2.portfolio_value import ENDPOINT, PORTFOLIO, LocalWatcher, PortfolioProjection, aggregate, summary
from finova_v2.trusted_device import TrustedDeviceOwner, TrustedDeviceServer


NOW = '2026-12-07T10:20:00+08:00'
OLDER = '2026-12-07T10:19:54+08:00'
BARS = '/api/watch/bars/TEST01?interval=1d&adjust=none&limit=2&allow_partial=1'


def holding(symbol='TEST01', amount=None, status='no_data', as_of=None):
    return {'symbol': symbol, 'qty_shares': 3, 'market_value': amount, 'quote': {'status': status, 'as_of': as_of}}


def portfolio(*holdings):
    return {'summary': {'as_of': NOW, 'holdings_count': len(holdings)}, 'holdings': list(holdings)}


def test_sums_live_quotes_in_cents_and_reports_oldest_quote_time():
    data = {PORTFOLIO: portfolio(holding(amount='1234.56', status='live', as_of=NOW),
                                 holding('TEST02', '98.76', 'live', OLDER))}
    assert aggregate(data.__getitem__) == summary('live', '1333.32', OLDER)


def test_uses_unadjusted_final_close_for_missing_or_older_quotes():
    data = {PORTFOLIO: portfolio(holding(), holding('TEST02', '98.76', 'delayed', OLDER)),
            BARS: {'symbol': 'TEST01', 'interval': '1d', 'adjust': 'none', 'bars': [
                {'t': '2026-12-04', 'c': '12.345', 'partial': False},
                {'t': '2026-12-07', 'c': '45', 'partial': True}]}}
    assert aggregate(data.__getitem__) == summary('close', '135.80', '2026-12-04')
    data[PORTFOLIO]['holdings'][0] = holding(amount='20', status='stale', as_of='2026-12-03T13:25:00+08:00')
    assert aggregate(data.__getitem__) == summary('close', '135.80', '2026-12-04')
    data[BARS]['bars'].pop(0)
    assert aggregate(data.__getitem__) == summary('stale', '118.76', '2026-12-03T13:25:00+08:00')


def test_missing_quotes_never_become_zero_or_a_complete_total():
    partial = {PORTFOLIO: portfolio(holding(), holding('TEST02', '15.25', 'live', OLDER))}
    assert aggregate(partial.__getitem__) == summary('partial', '15.25', OLDER)
    assert aggregate({PORTFOLIO: portfolio(holding())}.__getitem__) == summary('unpriced')
    assert aggregate({PORTFOLIO: portfolio()}.__getitem__) == summary('empty')
    assert aggregate({PORTFOLIO: portfolio(holding(amount='7', status='delayed', as_of=OLDER))}.__getitem__) == summary('delayed', '7.00', OLDER)


def test_aggregate_returns_use_current_holdings_and_only_complete_today_quotes():
    first = holding(amount='120.00', status='live', as_of=NOW) | {'cost':'100.00','day_pnl':'4.00'}
    second = holding('TEST02', '90.00', 'live', OLDER) | {'cost':'100.00','day_pnl':'-6.00'}
    data = portfolio(first, second)
    data['summary']['day_pnl_pct'] = '-0.94'
    fetch = {PORTFOLIO: data}.__getitem__
    assert aggregate(fetch) == summary('live', '210.00', OLDER, unrealized_pct='5.00', day_pct='-0.94')
    second['day_pnl'] = None
    assert aggregate(fetch)['day_pct'] is None
    second['market_value'] = None
    assert aggregate(fetch) == summary('partial', '120.00', NOW)


class LocalProxy(TrustedDeviceServer):
    _proxy_uid = os.getuid()


@contextmanager
def running(server):
    with server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
        worker.start()
        try:
            yield
        finally:
            server.shutdown()
            worker.join(timeout=2)


def test_private_http_only_exposes_summary_to_owner_and_recovers_from_failed_source():
    requests = []

    class Watcher(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            body = json.dumps({'version': 1, 'data': portfolio(holding(amount='8.40', status='live', as_of=NOW))}).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with TemporaryDirectory(prefix='finova-value-') as temp:
        root = Path(temp)
        upstream, finova, allowlist = (root / name for name in ('watcher.sock', 'finova.sock', 'devices.json'))
        allowlist.write_text(json.dumps([{'ip': '100.64.0.9', 'login': 'owner@example.test'}]))
        allowlist.chmod(0o600)
        owner = TrustedDeviceOwner.from_file('finance.test:28450', allowlist)
        projection = PortfolioProjection(upstream)
        assert projection.capabilities()['features']['portfolio_value'] is True

        headers = {'X-Forwarded-Host': 'finance.test:28450', 'X-Forwarded-Proto': 'https',
                   'X-Forwarded-For': '100.64.0.9', 'Tailscale-User-Login': 'owner@example.test'}

        def request(path=ENDPOINT, method='GET', **forwarded):
            with closing(LocalWatcher(finova, 2)) as client:
                client.request(method, path, headers=headers | forwarded)
                with client.getresponse() as response:
                    return response.status, json.loads(response.read()), response.getheader('Cache-Control')

        with running(LocalProxy(finova, owner, SimpleNamespace(csp="default-src 'none'"),
                                None, None, projection=projection)):
            with running(UnixStreamServer(str(upstream), Watcher)):
                assert request(**{'X-Forwarded-For': '100.64.0.10'})[0] == 403
                assert request(ENDPOINT + '?symbol=TEST01')[0] == 404
                assert request(method='POST')[0] == 404
                assert requests == []
                status, body, cache = request()
                assert (status, body['data']) == (200, summary('live', '8.40', NOW))
                assert 'no-store' in cache
                assert requests == [PORTFOLIO]
            assert request()[1]['data'] == summary('unavailable')
