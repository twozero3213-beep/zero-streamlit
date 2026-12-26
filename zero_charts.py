"""Daily charts of Korean stocks and funds from the Financial Services Commission closes that the owner's PC publishes by month.

The market-data branch holds one fsc_closes_YYYYMM.json per month (the source repository's scripts/publish_fsc_closes.py).
Prices follow splits and share consolidations, not dividends. A chart that would cross a share change whose ratio cannot be
confirmed is refused instead of drawn. The five-year range is not covered; the caller keeps the previous route for it.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import json
import re
import threading

import zero_discovery
from zero import realtime_stock_quote as rq

IDENTITY = re.compile(r'KR:\d[0-9A-Z]{5}')
DAYS = {'1M': 31, '3M': 92, '1Y': 365}
BASIS = 'FSC_SPLIT_ADJUSTED_DAILY_CLOSE_EX_DIVIDENDS'
_LOAD = threading.Lock()  # a page asks for two ranges at once; the second waits for the first one's months


@lru_cache(maxsize=20)
def _month(name, latest):
    """One published month. The latest date is part of the key, so the running month is read again after each update."""
    # Not rq._read_body: its few slots belong to live quotes and refuse a thirteenth reader.
    month = json.loads(zero_discovery._get(rq.FSC_PUBLISHED_URL.replace('.json', f'_{name}.json'), 2_000_000))
    if month['dates'][-1] < latest:
        raise ValueError('CHART_MONTH_OUTDATED')
    return month


def _bars(code, months, first):
    rows = [row for month in months for row in zip(month['dates'], month['closes'].get(code, []))]
    ratios = {day: ratio for month in months for day, ratio in month['ratios'].get(code, {}).items()}
    bars, factor = [], 1
    for day, close in reversed(rows):
        if day < first:
            break
        if factor is None:
            raise ValueError('CHART_SHARE_CHANGE_UNCONFIRMED')
        if close:
            opened = datetime.strptime(day, '%Y%m%d').replace(tzinfo=timezone.utc)  # 09:00 in Seoul
            bars.append({'time': int(opened.timestamp()), 'close': round(close * factor, 2)})
        ratio = ratios.get(day, 1)
        factor = ratio and factor * ratio
    return bars[::-1]


def collect(identity, chart_range, now=None):
    if not IDENTITY.fullmatch(identity) or chart_range not in DAYS:
        raise ValueError('CHART_REQUEST_INVALID')
    quote, _ = rq.daily_close(identity[3:])
    if not quote:
        raise ValueError('CHART_EMPTY')
    last = date.fromisoformat(quote['base_date'])
    first = last - timedelta(days=DAYS[chart_range])
    names = [f'{index // 12}{index % 12 + 1:02}' for index in range(first.year * 12 + first.month - 1, last.year * 12 + last.month)]
    with _LOAD, ThreadPoolExecutor(6) as pool:
        months = list(pool.map(_month, names, [''] * (len(names) - 1) + [f'{last:%Y%m%d}']))
    checked = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    return {'schema_version': 1, 'identity': identity, 'name': quote['name'], 'market': 'KR', 'currency': 'KRW', 'range': chart_range,
            'interval': '1d', 'basis': BASIS, 'source_url': 'https://www.data.go.kr/data/15094808/openapi.do', 'checked_at': checked,
            'bars': _bars(identity[3:], months, f'{first:%Y%m%d}'), 'status': 'AVAILABLE'}
