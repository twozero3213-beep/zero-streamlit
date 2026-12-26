"""Stock facts guards: missing or outdated values are left out and internal errors never reach the client."""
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
import zero_stockinfo  # noqa: E402
from starlette.requests import Request  # noqa: E402

NOW = datetime(2026, 10, 22, 14, 0, tzinfo=timezone.utc)


def call(method, path, query=b''):
    scope = {'type': 'http', 'method': method, 'path': '/zero/' + path, 'query_string': query, 'headers': [],
             'path_params': {'path': path.removeprefix('api/')}}
    return asyncio.run(zero_proxy.api(Request(scope)))


def close(code, name, price, cap, **extra):
    return {'symbol': code, 'name': name, 'current_price': price, 'change': -5.0, 'change_percent': -.5, 'base_date': '2026-12-23',
            'market_cap': cap, 'trading_value': 2_928_991_852_100.0, 'high52': 1500.0, 'low52': 500.0, 'volume': 10, 'split_factor': 1, **extra}


REPORTS = {'year': 2025, 'companies': {
    '005930': ['KOSPI', '전자', 50, 500, 20, 1_000_000], '000660': ['KOSPI', '전자', -10, None, None, 1_000_000],
    '402340': ['KOSDAQ', '전자', 1, 1, 1, 1], '035720': ['KOSPI', '서비스', 1, 1, 1, 1], '068270': ['KOSPI', '전자', 1, 1, 1, 1]}}
CLOSES = {'005930': close('005930', '삼성전자', 1000.0, 1e9), '000660': close('000660', '적자회사', 1000.0, 1e9),
          '402340': close('402340', '큰회사', 1000.0, 9e9), '035720': close('035720', '다른업종', 1000.0, 8e9),
          '069500': close('069500', 'KODEX 200', 80785.0, 21_060_649_500_000.0, trading_value=0.0, high52=None, low52=None)}


class StockInfoTests(unittest.TestCase):
    def tearDown(self):
        zero_proxy._cache.clear(); zero_proxy._failed.clear()

    def setUp(self):
        for patch in (mock.patch.object(zero_stockinfo, 'REPORTS', REPORTS), mock.patch.object(zero_stockinfo, 'daily_close', lambda code: (CLOSES.get(code), CLOSES))):
            patch.start()
            self.addCleanup(patch.stop)

    def test_facts_join_the_close_with_the_annual_report(self):
        with mock.patch.dict(CLOSES, {'005930': close('005930', '삼성전자', 1000.0, 1e9)}):
            value = zero_stockinfo.collect('005930', NOW)
        self.assertEqual((value['name'], value['price'], value['change'], value['change_rate'], value['price_date']), ('삼성전자', 1000, -5, -.5, '2026-12-23'))
        self.assertEqual(value['facts'], {'market_cap': '10억', 'trading_value': '2조 9,290억', 'high52': 1500, 'low52': 500, 'per': 20, 'pbr': 2, 'dividend_yield': 2})
        self.assertEqual(value['source']['label'], '금융위원회 12월 23일 종가와 DART 2025년 사업보고서')
        self.assertFalse(value['orders_authorized'])

    def test_missing_and_outdated_figures_are_left_out(self):
        loss = zero_stockinfo.collect('000660', NOW)
        self.assertFalse({'per', 'pbr', 'dividend_yield'} & set(loss['facts']), 'a loss has no PER and a missing equity no PBR')
        split = close('005930', '삼성전자', 200.0, 1e9)  # five times the reported shares at a fifth of the price
        with mock.patch.dict(CLOSES, {'005930': split}):
            self.assertNotIn('per', zero_stockinfo.collect('005930', NOW)['facts'])
        for factor in (.5, None):  # a bonus issue whose new shares are not listed yet, and a change that could not be confirmed
            with mock.patch.dict(CLOSES, {'005930': close('005930', '삼성전자', 1000.0, 1e9, split_factor=factor, volume=0)}):
                value = zero_stockinfo.collect('005930', NOW)
            self.assertEqual(({'per', 'pbr', 'dividend_yield'} & set(value['facts']), value['traded']), (set(), False))
        fund = zero_stockinfo.collect('069500', NOW)
        self.assertEqual((fund['facts'], fund['peers'], fund['source']['label']), ({'market_cap': '21조 606억'}, [], '금융위원회 12월 23일 종가'))

    def test_peers_share_the_industry_and_are_ordered_by_size(self):
        self.assertEqual([(peer['code'], peer['market']) for peer in zero_stockinfo.collect('005930', NOW)['peers']], [('402340', 'KOSDAQ'), ('000660', 'KOSPI')],
                         'another industry, the stock itself and a company without a close are left out')

    def test_amounts_use_korean_units(self):
        self.assertEqual([zero_stockinfo._won(value) for value in (1_057_007_172_326_400, 2e12, 35e8, 148_179_751, 200_000_000, 1_234_000, 900)],
                         ['1,057조 72억', '2조', '35억', '1억 4,818만', '2억', '123만', '900'])

    def test_unusable_codes_raise_fixed_codes(self):
        for code in ('0059', 'abc123', 5930, '../etc', '999999'):
            with self.assertRaises(ValueError):
                zero_stockinfo.collect(code, NOW)

    def test_shipped_table_is_complete_and_consistent(self):
        table = json.loads((ROOT / 'stock_facts.json').read_text(encoding='utf-8'))
        self.assertEqual(table['fields'], ['market', 'industry', 'eps', 'bps', 'dps', 'issued_common'])
        self.assertGreater(len(table['companies']), 2000)
        self.assertTrue(all(zero_stockinfo.CODE.fullmatch(code) and len(row) == 6 and row[1] for code, row in table['companies'].items()))

    def test_route_validates_code_caches_and_hides_provider_errors(self):
        good = zero_stockinfo.collect('005930', NOW)
        with mock.patch.object(zero_stockinfo, 'collect', return_value=good) as collect:
            first, second = call('GET', 'api/stock-info', b'code=005930'), call('GET', 'api/stock-info', b'code=005930')
        self.assertEqual((first.status_code, second.body), (200, first.body))
        collect.assert_called_once_with('005930')
        zero_proxy._cache.clear(); zero_proxy._failed.clear()
        with mock.patch.object(zero_stockinfo, 'collect', side_effect=OSError('SECRET-TOKEN-XYZ-31415')):
            response = call('GET', 'api/stock-info', b'code=005930')
        self.assertEqual((response.status_code, json.loads(response.body)), (503, {'error': 'STOCK_UNAVAILABLE'}))
        self.assertNotIn(b'SECRET', response.body)
        self.assertNotIn('stock-info:005930', zero_proxy._cache)
        for query in (b'', b'code=59', b'code=005930&x=1', b'code=../x', b'code=005930&code=000660'):
            self.assertEqual(call('GET', 'api/stock-info', query).status_code, 404, query)
        self.assertEqual(call('POST', 'api/stock-info', b'code=005930').status_code, 403)


if __name__ == '__main__':
    unittest.main()
