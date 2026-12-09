"""Read a TWD valuation from the local Watcher and expose only its aggregate."""
from contextlib import closing
from datetime import datetime, time
from decimal import Decimal, ROUND_HALF_UP
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from time import monotonic
import json
import os
import re
import socket
import struct

from finova_v1.errors import router_not_found
from finova_v1.store import TAIPEI
from .projection import Projection


ENDPOINT = '/api/ledger/portal/portfolio-value'
PORTFOLIO = '/api/watch/portfolio'
LIMIT = 2 * 1024 * 1024
SNAPSHOT_TIMEOUT = 2.0
QUOTE_STATES = {'live': 'live', 'delayed': 'delayed', 'closed': 'recent',
                'stale': 'stale', 'disconnected': 'stale', 'no_data': 'stale'}
STATES_BY_AGE = ('live', 'delayed', 'recent', 'close', 'stale')


def summary(state, amount=None, as_of=None, *, unrealized_pct=None, day_pct=None):
    return {'state': state, 'amount': amount, 'currency': 'TWD', 'as_of': as_of,
            'unrealized_pct': unrealized_pct, 'day_pct': day_pct}


def rate(value):
    if value is None:
        return None
    number = Decimal(str(value))
    if not number.is_finite():
        return None
    rounded = number.quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    return format(rounded or Decimal('0.00'), 'f')


def returns(result, holdings, valuations, observed, cents):
    if len(holdings) != len(valuations):
        return {}
    unrealized = None
    try:
        costs = [Decimal(row['cost']) for row in holdings]
        if all(cost.is_finite() and cost >= 0 for cost in costs) and (basis := sum(costs)) > 0:
            unrealized = rate((Decimal(cents).scaleb(-2) - basis) * 100 / basis)
    except (KeyError, TypeError, ArithmeticError, ValueError):
        pass
    day = None
    if (all(value[1].date() == observed.date() and value[3] in ('live', 'delayed', 'recent') for value in valuations)
            and all(row.get('day_pnl') is not None for row in holdings)):
        try:
            day = rate(result['summary'].get('day_pnl_pct'))
        except (TypeError, ArithmeticError, ValueError):
            pass
    return {'unrealized_pct': unrealized, 'day_pct': day}


class LocalWatcher(HTTPConnection):
    def __init__(self, address, timeout):
        super().__init__('localhost', timeout=timeout)
        self.address = address

    def connect(self):
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            client.settimeout(self.timeout)
            client.connect(str(self.address))
            _, peer_uid, _ = struct.unpack('3i', client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if peer_uid != os.getuid():
                raise OSError('unexpected Watcher peer')
        except BaseException:
            client.close()
            raise
        self.sock = client


def get_json(address, request, deadline):
    timeout = deadline - monotonic()
    if timeout <= 0:
        raise TimeoutError('valuation deadline expired')
    with closing(LocalWatcher(address, min(timeout, .8))) as connection:
        connection.request('GET', request, headers={'Accept': 'application/json'})
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError('Watcher request failed')
            data = response.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError('Watcher response too large')
    result = json.loads(data, parse_float=Decimal)
    if result.get('version') != 1 or type(result.get('data')) is not dict:
        raise ValueError('unsupported Watcher envelope')
    return result['data']


def quote_time(value):
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError('quote requires a timezone')
    return instant.astimezone(TAIPEI)


def current_valuation(holding, observed):
    value = holding['market_value']
    if value is None:
        return None
    if type(value) is not str or not re.fullmatch(r'(?:0|[1-9][0-9]{0,25})(?:\.[0-9]{1,2})?', value):
        raise ValueError('invalid market value')
    quote = holding['quote']
    if not quote['as_of']:
        return None
    stamp = quote_time(quote['as_of'])
    if stamp > observed:
        return None
    return int(Decimal(value) * 100), stamp, stamp.isoformat(timespec='seconds'), QUOTE_STATES[quote['status']]


def closing_valuation(holding, observed, fetch):
    symbol, quantity = holding['symbol'], holding['qty_shares']
    if (type(symbol) is not str or not re.fullmatch(r'[0-9A-Z]{3,8}', symbol)
            or type(quantity) is not int or not 0 < quantity <= 999_999_999_999):
        raise ValueError('invalid holding')
    try:
        reply = fetch(f'/api/watch/bars/{symbol}?interval=1d&adjust=none&limit=2&allow_partial=1')
        if (reply['symbol'], reply['interval'], reply['adjust']) != (symbol, '1d', 'none'):
            return None
        for bar in reversed(reply['bars']):
            if bar['partial'] is not False:
                continue
            date = datetime.strptime(bar['t'], '%Y-%m-%d').date()
            if date.isoformat() != bar['t'] or date > observed.date():
                continue
            price = Decimal(str(bar['c']))
            if not price.is_finite() or not 0 < price < 10**12:
                continue
            cents = (price * quantity * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
            return int(cents), datetime.combine(date, time.min, TAIPEI), date.isoformat(), 'close'
    except (OSError, HTTPException, ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
        return None
    return None


def aggregate(fetch):
    result = fetch(PORTFOLIO)
    observed = quote_time(result['summary']['as_of'])
    holdings = result['holdings']
    if type(holdings) is not list or len(holdings) != result['summary']['holdings_count']:
        raise ValueError('invalid holdings scope')
    if not holdings:
        return summary('empty')
    valuations = []
    for holding in holdings:
        value = current_valuation(holding, observed)
        if value is None or value[3] == 'stale':
            close = closing_valuation(holding, observed, fetch)
            if close is not None and (value is None or close[1].date() >= value[1].date()):
                value = close
        if value is not None:
            valuations.append(value)
    if not valuations:
        return summary('unpriced')
    cents = sum(value[0] for value in valuations)
    amount = f'{cents // 100}.{cents % 100:02d}'
    oldest = min(valuations, key=lambda value: value[1])[2]
    state = ('partial' if len(valuations) < len(holdings)
             else max((value[3] for value in valuations), key=STATES_BY_AGE.index))
    return summary(state, amount, oldest, **returns(result, holdings, valuations, observed, cents))


class PortfolioProjection(Projection):
    def __init__(self, address: Path):
        super().__init__()
        self.address = address

    def capabilities(self):
        result = super().capabilities()
        result['features']['portfolio_value'] = True
        return result

    def portal_route(self, path, method, query):
        if path == ENDPOINT:
            if query or method != 'GET':
                raise router_not_found()
            return ('external-read', 'portfolio-value', None)
        return super().portal_route(path, method, query)

    def portal_read(self, connection, matched, query):
        if matched[1] != 'portfolio-value':
            return super().portal_read(connection, matched, query)
        deadline = monotonic() + SNAPSHOT_TIMEOUT
        try:
            return aggregate(lambda request: get_json(self.address, request, deadline))
        except (OSError, HTTPException, ValueError, KeyError, TypeError, ArithmeticError, AttributeError):
            return summary('unavailable')


def host_projection():
    address = Path('/run/user') / str(os.getuid()) / 'stockwatch-agent/api.sock'
    return PortfolioProjection(address)
