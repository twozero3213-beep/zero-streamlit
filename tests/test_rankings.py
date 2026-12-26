"""Ranking guards: only the latest day's traded stocks are ranked, by board, and internal errors never reach the client."""
import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import zero_proxy  # noqa: E402
import zero_rankings  # noqa: E402
from starlette.requests import Request  # noqa: E402


def call(method, query=b''):
    scope = {'type': 'http', 'method': method, 'path': '/zero/api/market-rank', 'query_string': query, 'headers': [], 'path_params': {'path': 'market-rank'}}
    return asyncio.run(zero_proxy.api(Request(scope)))


def close(name, board, rate, volume, date='2026-12-23'):
    return {'name': name, 'board': board, 'current_price': 1000.0, 'change_percent': rate, 'volume': volume, 'base_date': date}


QUOTES = {'005930': close('삼성전자', 'KOSPI', 1.5, 900), '000660': close('하이닉스', 'KOSPI', -2.0, 500), '000270': close('기아', 'KOSPI', 0.0, 700),
          '247540': close('에코프로비엠', 'KOSDAQ', 30.0, 10), '0001A0': close('덕양에너젠', 'KOSDAQ', 30.0, 20), '069500': close('KODEX 200', None, 9.0, 9999),
          '111111': close('거래 없음', 'KOSPI', 0.0, 0), '222222': close('상장폐지', 'KOSPI', -90.0, 9999, '2026-12-22'),
          '333333': close('코넥스', 'KONEX', 15.0, 9999), '444444': close('등락 미확인', 'KOSPI', None, 9999)}


class RankingTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(zero_proxy._cache.clear); self.addCleanup(zero_proxy._failed.clear)

    def collect(self, quotes=QUOTES):
        with mock.patch.object(zero_rankings.rq, 'daily_close', return_value=(None, quotes)):
            return zero_rankings.collect()

    def test_each_board_ranks_the_latest_day_and_leaves_out_what_it_cannot_place(self):
        value = self.collect()
        self.assertEqual({(entry['kind'], entry['market']): [item['code'] for item in entry['items']] for entry in value['lists']},
                         {('VOLUME', 'KOSPI'): ['005930', '000270', '000660'], ('VOLUME', 'KOSDAQ'): ['0001A0', '247540'],
                          ('UP', 'KOSPI'): ['005930'], ('UP', 'KOSDAQ'): ['0001A0', '247540'], ('DOWN', 'KOSPI'): ['000660']})
        self.assertEqual((value['base_date'], value['orders_authorized']), ('2026-12-23', False))
        self.assertEqual(value['lists'][0]['items'][0],
                         {'code': '005930', 'name': '삼성전자', 'market': 'KOSPI', 'price': 1000.0, 'change_rate': 1.5, 'volume': 900})
        many = {f'{number:06d}': close('회사', 'KOSPI', 1.0, number + 1) for number in range(30)}
        self.assertEqual([item['volume'] for item in self.collect(many)['lists'][0]['items']], list(range(30, 20, -1)))

    def test_a_table_without_ranks_is_refused(self):
        for quotes in ({}, {'069500': QUOTES['069500']}):
            with self.assertRaisesRegex(ValueError, 'RANK_EMPTY'):
                self.collect(quotes)

    def test_search_lists_every_name_of_the_latest_day(self):
        with mock.patch.object(zero_rankings.rq, 'daily_close', return_value=(None, QUOTES)):
            value = zero_rankings.listings()
            self.assertEqual(json.loads(zero_proxy.get_listings())['items'], value['items'])
        self.assertEqual((value['base_date'], value['items'][0], len(value['items'])), ('2026-12-23', ['0001A0', '덕양에너젠'], len(QUOTES) - 1))
        with mock.patch.object(zero_rankings.rq, 'daily_close', return_value=(None, {})), self.assertRaisesRegex(ValueError, 'LISTINGS_EMPTY'):
            zero_rankings.listings()

    def test_market_value_lists_follow_the_latest_closes(self):
        stored = [{'id': 'KOSPI', 'market_date': '2026-10-08', 'collected_at': 'old', 'source_url': 'https://www.data.go.kr/x', 'rows': [{}, {}]},
                  {'id': 'SP500', 'market_date': '2026-10-08', 'rows': [{}]}, {'id': 'KOSDAQ', 'market_date': '2026-12-23', 'rows': [{}]}]
        def valued(code, cap):
            return {**close('회사' + code, 'KOSPI', 1.0, 5), 'symbol': code, 'identity': 'KR:' + code, 'market_cap': cap}
        quotes = {row['symbol']: row for row in (valued('000010', 5e9), valued('000020', 9e9), valued('000030', 7e9), valued('000015', 8e9))}
        with mock.patch.object(zero_rankings.rq, 'daily_close', return_value=(None, quotes)):
            kospi, us, current = zero_rankings.fresh_universes(stored)
        self.assertEqual([(row['id'], row['rank']) for row in kospi['rows']], [('KR:000020', 1), ('KR:000030', 2)], 'a preferred share is left out and the length is kept')
        self.assertEqual((kospi['market_date'], kospi['source_url'], us, current), ('2026-12-23', 'https://www.data.go.kr/x', stored[1], stored[2]))

    def test_route_caches_success_and_hides_errors(self):
        with mock.patch.object(zero_rankings, 'collect', return_value=self.collect()) as collect:
            first, second = call('GET'), call('GET')
        self.assertEqual((first.status_code, second.body, collect.call_count), (200, first.body, 1))
        zero_proxy._cache.clear(); zero_proxy._failed.clear()
        with mock.patch.object(zero_rankings, 'collect', side_effect=OSError('SECRET-TOKEN-XYZ-31415')):
            response = call('GET')
        self.assertEqual((response.status_code, json.loads(response.body)), (503, {'error': 'RANK_UNAVAILABLE'}))
        self.assertNotIn('market-rank', zero_proxy._cache)
        self.assertEqual((call('GET', b'kind=VOLUME').status_code, call('POST').status_code), (404, 403))


if __name__ == '__main__':
    unittest.main()
