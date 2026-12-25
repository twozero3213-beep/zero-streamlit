"""Korean stock rankings for the hosted screens: most traded, biggest risers and biggest fallers of the latest published day.

Source: the Financial Services Commission closes that zero.realtime_stock_quote already holds, so nothing is fetched here.
They arrive one trading day late and say nothing about who bought. Funds have no board in that data and stay out.
"""
from zero import realtime_stock_quote as rq

SIZE = 10


def _top(rows, kind):
    if kind == 'VOLUME':
        return sorted(rows, key=lambda row: row['volume'], reverse=True)[:SIZE]
    sign = 1 if kind == 'UP' else -1
    moved = [row for row in rows if row['change_rate'] * sign > 0]
    return sorted(moved, key=lambda row: (row['change_rate'] * sign, row['volume']), reverse=True)[:SIZE]


def collect():
    _, quotes = rq.daily_close('005930')
    latest = max((quote['base_date'] for quote in quotes.values()), default=None)
    rows = [{'code': code, 'name': quote['name'], 'market': quote['board'], 'price': quote['current_price'],
             'change_rate': quote['change_percent'], 'volume': quote['volume']} for code, quote in quotes.items()
            if quote['base_date'] == latest and quote['volume'] and quote['change_percent'] is not None]
    lists = [{'market': market, 'kind': kind, 'items': _top([row for row in rows if row['market'] == market], kind)}
             for kind in ('VOLUME', 'UP', 'DOWN') for market in ('KOSPI', 'KOSDAQ')]
    lists = [entry for entry in lists if entry['items']]
    if not lists:
        raise ValueError('RANK_EMPTY')
    return {'schema_version': 1, 'scope': 'PUBLIC_MARKET_RANK', 'orders_authorized': False, 'base_date': latest, 'lists': lists}
