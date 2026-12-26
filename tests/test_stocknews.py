"""Stock filing guards: DART only, newest first with original links, uncovered stocks are named, provider text never leaks."""
import asyncio
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import zero_proxy  # noqa: E402
import zero_stocknews  # noqa: E402
from starlette.requests import Request  # noqa: E402

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def call(method, path, query=b''):
    scope = {'type': 'http', 'method': method, 'path': '/zero/' + path, 'query_string': query, 'headers': [],
             'path_params': {'path': path.removeprefix('api/')}}
    return asyncio.run(zero_proxy.api(Request(scope)))


def item(number, report='주요사항보고서', filer='합성 제출인', at='Fri, 18 Dec 2026 08:21:00 GMT', link=None):
    link = link or f'https://dart.fss.or.kr/api/link.jsp?rcpNo=202612{number:08d}'
    return f'<item><title>(유가) 합성회사 - {report}</title><link>{link}</link><pubDate>{at}</pubDate><dc:creator>{filer}</dc:creator></item>'


def feed(*items):
    return ('<?xml version="1.0" encoding="UTF-8"?><rss xmlns:dc="http://purl.org/dc/elements/1.1/" version="2.0"><channel><title>x</title>'
            + ''.join(items) + '</channel></rss>').encode()


class StockNewsTests(unittest.TestCase):
    def tearDown(self):
        zero_proxy._cache.clear(); zero_proxy._failed.clear()

    def test_filings_come_from_dart_newest_first_with_original_links(self):
        asked = []
        body = feed(item(1, '먼저 낸 공시'), item(2, '나중 공시', filer='', at='Tue, 22 Dec 2026 06:45:00 GMT'), item(3, '다른 곳 링크', link='https://evil.example/?rcpNo=20261200000003'))
        value = zero_stocknews.collect('005930', NOW, fetch=lambda url: asked.append(url) or body)
        self.assertEqual(asked, ['https://dart.fss.or.kr/api/companyRSS.xml?crpCd=00126380'], 'one DART request and no portal')
        self.assertEqual(value['disclosures'], [
            {'title': '나중 공시', 'source': '합성회사', 'published_at': '2026-12-22T06:45:00+00:00', 'url': 'https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261200000002'},
            {'title': '먼저 낸 공시', 'source': '합성 제출인', 'published_at': '2026-12-18T08:21:00+00:00', 'url': 'https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20261200000001'}])
        self.assertEqual((value['state'], value['orders_authorized'], value['retrieved_at']), ('AVAILABLE', False, NOW.isoformat()))
        many = zero_stocknews.collect('005930', NOW, fetch=lambda url: feed(*map(item, range(1, 31))))
        self.assertEqual(len(many['disclosures']), zero_stocknews.SIZE)

    def test_preferred_empty_uncovered_and_failed_stocks_are_told_apart(self):
        asked = []
        value = zero_stocknews.collect('005935', NOW, fetch=lambda url: asked.append(url) or feed())
        self.assertEqual((value['state'], value['code'], asked[0][-8:]), ('EMPTY', '005935', '00126380'), 'a preferred share uses its common share company')
        fund = zero_stocknews.collect('069500', NOW, fetch=lambda url: self.fail('an ETF has no DART company to ask about'))
        self.assertEqual((fund['state'], fund['disclosures']), ('NOT_COVERED', []))
        with self.assertRaises(OSError):
            zero_stocknews.collect('005930', NOW, fetch=mock.Mock(side_effect=OSError('x')))
        with self.assertRaises(ValueError):
            zero_stocknews.collect('005930', NOW, fetch=lambda url: b'<html></html>')
        for code in ('59', 'abc123', None, '../x'):
            with self.assertRaises(ValueError):
                zero_stocknews.collect(code, NOW, fetch=lambda url: feed())

    def test_company_table_holds_public_identifiers_only(self):
        table = zero_stocknews.COMPANIES
        self.assertGreater(len(table), 2000)
        self.assertTrue(all(zero_stocknews.CODE.fullmatch(code) and len(number) == 8 and number.isdigit() for code, number in table.items()))

    def test_route_validates_code_caches_and_hides_provider_errors(self):
        good = zero_stocknews.collect('005930', NOW, fetch=lambda url: feed(item(1)))
        with mock.patch.object(zero_stocknews, 'collect', return_value=good) as collect:
            first, second = call('GET', 'api/stock-news', b'code=005930'), call('GET', 'api/stock-news', b'code=005930')
        self.assertEqual((first.status_code, second.body, json.loads(first.body)['scope']), (200, first.body, 'PUBLIC_STOCK_DISCLOSURES'))
        collect.assert_called_once_with('005930')
        zero_proxy._cache.clear(); zero_proxy._failed.clear()
        with mock.patch.object(zero_stocknews, 'collect', side_effect=OSError('SECRET-TOKEN-XYZ-31415')):
            response = call('GET', 'api/stock-news', b'code=005930')
        self.assertEqual((response.status_code, json.loads(response.body)), (503, {'error': 'STOCK_NEWS_UNAVAILABLE'}))
        self.assertNotIn(b'SECRET', response.body)
        self.assertNotIn('stock-news:005930', zero_proxy._cache)
        for query in (b'', b'code=59', b'code=005930&x=1', b'code=../x'):
            self.assertEqual(call('GET', 'api/stock-news', query).status_code, 404, query)
        self.assertEqual(call('POST', 'api/stock-news', b'code=005930').status_code, 403)


if __name__ == '__main__':
    unittest.main()
