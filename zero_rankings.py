"""Korean stock lists for the hosted screens: most traded, biggest risers and fallers, market value, and the names to search.

Source: the Financial Services Commission closes that zero.realtime_stock_quote already holds, so nothing is fetched here.
They arrive one trading day late and say nothing about who bought. Funds have no board in that data and stay out.
"""
from zero import realtime_stock_quote as rq

SIZE = 10
BOARDS = ('KOSPI', 'KOSDAQ')


def _top(rows, kind):
    if kind == 'VOLUME':
        return sorted(rows, key=lambda row: row['volume'], reverse=True)[:SIZE]
    sign = 1 if kind == 'UP' else -1
    moved = [row for row in rows if row['change_rate'] * sign > 0]
    return sorted(moved, key=lambda row: (row['change_rate'] * sign, row['volume']), reverse=True)[:SIZE]


def _latest():
    """(date, {code: quote}) of the newest published day."""
    _, quotes = rq.daily_close('005930')
    latest = max((quote['base_date'] for quote in quotes.values()), default=None)
    return latest, {code: quote for code, quote in quotes.items() if quote['base_date'] == latest}


def listings():
    """Every listed Korean stock and fund for the search box."""
    latest, quotes = _latest()
    if not quotes:
        raise ValueError('LISTINGS_EMPTY')
    return {'schema_version': 1, 'scope': 'PUBLIC_LISTINGS', 'base_date': latest, 'items': [[code, quote['name']] for code, quote in sorted(quotes.items())]}


def fresh_universes(universes):
    """The stored KOSPI and KOSDAQ market-value lists, ranked again from the newest closes; other lists stay as they are."""
    latest, quotes = _latest()
    result = []
    for universe in universes:
        board = universe.get('id')
        if board in BOARDS and latest and latest > (universe.get('market_date') or ''):
            # Ordinary shares end in 0; preferred shares do not. The stored list ranks ordinary shares only.
            rows = sorted((quote for quote in quotes.values() if quote['board'] == board and quote['symbol'].endswith('0') and quote['market_cap']),
                          key=lambda quote: quote['market_cap'], reverse=True)[:len(universe['rows'])]
            universe = {**universe, 'market_date': latest, 'collected_at': latest + 'T00:00:00+00:00', 'rows': [
                {'id': quote['identity'], 'symbol': quote['symbol'], 'name': quote['name'], 'market': 'KR', 'currency': 'KRW', 'market_cap': str(quote['market_cap']),
                 'source_rank': rank, 'rank': rank, 'previous_rank': None, 'rank_change': None} for rank, quote in enumerate(rows, 1)]}
        result.append(universe)
    return result


def collect():
    latest, quotes = _latest()
    rows = [{'code': code, 'name': quote['name'], 'market': quote['board'], 'price': quote['current_price'],
             'change_rate': quote['change_percent'], 'volume': quote['volume']} for code, quote in quotes.items()
            if quote['volume'] and quote['change_percent'] is not None]
    lists = [{'market': market, 'kind': kind, 'items': _top([row for row in rows if row['market'] == market], kind)}
             for kind in ('VOLUME', 'UP', 'DOWN') for market in BOARDS]
    lists = [entry for entry in lists if entry['items']]
    if not lists:
        raise ValueError('RANK_EMPTY')
    return {'schema_version': 1, 'scope': 'PUBLIC_MARKET_RANK', 'orders_authorized': False, 'base_date': latest, 'lists': lists}
