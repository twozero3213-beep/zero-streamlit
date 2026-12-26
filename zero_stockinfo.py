"""Korean stock facts for the hosted stock screen: market value, 52-week range, valuation and same-industry stocks.

Sources: the Financial Services Commission's daily closes that the owner's PC publishes (zero/realtime_stock_quote.py), and
stock_facts.json, which the source repository's scripts/build_stock_facts.py makes once a year from OpenDART annual reports and
the KRX KIND company list. No portal is read. A missing or outdated value is left out instead of guessed. Nothing here reads an
account.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from zero.realtime_stock_quote import daily_close

CODE = re.compile(r'[0-9A-Z]{6}')
REPORTS = json.loads(Path(__file__).with_name('stock_facts.json').read_text(encoding='utf-8'))
PEERS = 5


def _won(value):
    """Korean unit text: 1057007172326400 -> '1,057조 72억', 148179751 -> '1억 4,818만'."""
    if value < 1e9:  # a small company's daily turnover: rounding to 1억 would be far off
        ones, tens = divmod(round(value / 1e4), 10000)
        return ' '.join(part for part in (ones and f'{ones}억', tens and f'{tens:,}만') if part) or f'{round(value):,}'
    hundred_millions = round(value / 1e8)
    trillions, rest = divmod(hundred_millions, 10000)
    return ' '.join(part for part in (trillions and f'{trillions:,}조', rest and f'{rest:,}억') if part)


def _valuation(quote, report):
    _, _, eps, bps, dps, issued = report
    price = quote['current_price']
    # Per-share figures of the last annual report no longer fit after a split or a large share issue. A bonus issue lowers the
    # price weeks before its new shares are listed, so the price's own split factor counts too.
    if not issued or not quote['market_cap'] or not all(.8 <= change <= 1.25 for change in (quote['market_cap'] / price / issued, quote['split_factor'] or 0)):
        return {}
    facts = {'per': price / eps if eps and eps > 0 else None, 'pbr': price / bps if bps and bps > 0 else None,
             'dividend_yield': dps / price * 100 if dps else None}
    return {key: round(value, 2) for key, value in facts.items() if value is not None}


def _peers(code, closes):
    """The largest listed companies with the same KIND industry."""
    companies = REPORTS['companies']
    same = [(closes[other], report[0]) for other, report in companies.items()
            if other != code and report[1] == companies[code][1] and other in closes]
    same.sort(key=lambda item: item[0]['market_cap'] or 0, reverse=True)
    return [{'code': quote['symbol'], 'name': quote['name'], 'market': market, 'price': quote['current_price'], 'change_rate': quote['change_percent']}
            for quote, market in same[:PEERS]]


def collect(code, now=None):
    if not isinstance(code, str) or not CODE.fullmatch(code):
        raise ValueError('STOCK_CODE_INVALID')
    quote, closes = daily_close(code)
    if not quote:
        raise ValueError('STOCK_EMPTY')
    report = REPORTS['companies'].get(code)  # funds and preferred shares have no report of their own
    valuation = _valuation(quote, report) if report else {}
    facts = {'market_cap': quote['market_cap'] and _won(quote['market_cap']), 'trading_value': quote['trading_value'] and _won(quote['trading_value']),
             'high52': quote['high52'], 'low52': quote['low52'], **valuation}
    year, month, day = quote['base_date'].split('-')
    label = f'금융위원회 {int(month)}월 {int(day)}일 종가' + (f'와 DART {REPORTS["year"]}년 사업보고서' if valuation else '')
    return {'schema_version': 2, 'scope': 'PUBLIC_STOCK_INFO', 'orders_authorized': False, 'code': code, 'name': quote['name'],
            'price': quote['current_price'], 'price_date': quote['base_date'], 'change': quote['change'], 'change_rate': quote['change_percent'],
            'traded': bool(quote['volume']),
            'facts': {key: value for key, value in facts.items() if value}, 'peers': _peers(code, closes) if report else [],
            'retrieved_at': (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(),
            'source': {'label': label, 'url': 'https://www.data.go.kr/data/15094808/openapi.do'}}
