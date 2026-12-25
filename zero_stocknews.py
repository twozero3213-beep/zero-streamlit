"""Recent filings of one Korean listed company, for the hosted stock screen's "공시" list.

Source: DART's public per-company RSS (free, no key, allowed by robots.txt), read and validated by the governance radar's
own reader. It carries about the last five business days. Only titles, filers, times and links are kept. Company news is
a link the reader opens: Naver and Google News search refuse automated collection, so no headline is fetched here.
dart_companies.json maps stock codes to DART company numbers; zero-bot's scripts/build_dart_companies.py rebuilds it.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time

from zero import governance_radar

CODE = re.compile(r'[0-9A-Z]{6}')
SIZE = 10
COMPANIES = json.loads((Path(__file__).parent / 'dart_companies.json').read_text(encoding='utf-8'))['companies']


def _fetch(url):
    return governance_radar._read(url, deadline=time.monotonic() + governance_radar.DEADLINE_SECONDS)


def collect(code, now=None, fetch=None):
    if not isinstance(code, str) or not CODE.fullmatch(code):
        raise ValueError('STOCK_CODE_INVALID')
    now = now or datetime.now(timezone.utc)
    number = COMPANIES.get(code[:5] + '0')  # a preferred share files under its common share's company
    rows = []
    if number:
        items = governance_radar.parse((fetch or _fetch)(governance_radar.COMPANY_URL.format(code=number)))
        rows = [{'title': item['report'], 'source': item['filer'] or item['company'], 'published_at': item['at'], 'url': item['url']}
                for item in sorted(items, key=lambda item: item['at'], reverse=True)[:SIZE]]
    return {'schema_version': 2, 'scope': 'PUBLIC_STOCK_DISCLOSURES', 'orders_authorized': False, 'code': code,
            'retrieved_at': now.astimezone(timezone.utc).isoformat(),
            'state': 'AVAILABLE' if rows else 'EMPTY' if number else 'NOT_COVERED', 'disclosures': rows,
            'source': {'label': 'DART 회사별 공시 RSS', 'url': 'https://dart.fss.or.kr/'}}
