"""Korean chart guards: splits are followed, unconfirmed share changes are refused and only the five-year range goes upstream."""
import asyncio
import json
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import zero_charts  # noqa: E402
import zero_proxy  # noqa: E402
from starlette.requests import Request  # noqa: E402

NOW = datetime(2026, 12, 25, 14, 0, tzinfo=timezone.utc)
MONTHS = {
    '202512': {'dates': ['20251201', '20251222', '20251223'], 'closes': {'005930': [500, 1000, 1000]}, 'ratios': {}},
    '202611': {'dates': ['20261120', '20261130'], 'closes': {'005930': [1100, 1000], '069500': [None, 90], '002070': [500, 5600]},
               'ratios': {'002070': {'20261130': None}}},
    '202612': {'dates': ['20261201', '20261223'], 'closes': {'005930': [210], '069500': [91, 92], '002070': [5700, 5800]},
               'ratios': {'005930': {'20261201': .2}}}}


def month(name, latest):
    return MONTHS.get(name, {'dates': [], 'closes': {}, 'ratios': {}})


def day(text):
    return int(datetime.strptime(text, '%Y%m%d').replace(tzinfo=timezone.utc).timestamp())


def call(query):
    scope = {'type': 'http', 'method': 'GET', 'path': '/zero/api/chart', 'query_string': query, 'headers': [], 'path_params': {'path': 'chart'}}
    return asyncio.run(zero_proxy.api(Request(scope)))


class ChartTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(zero_proxy._cache.clear); self.addCleanup(zero_proxy._failed.clear)
        self.addCleanup(zero_charts._month.cache_clear)
        patch = mock.patch.object(zero_charts.rq, 'daily_close', lambda code: ({'name': '이름', 'base_date': '2026-12-23'} if code != '999999' else None, {}))
        patch.start()
        self.addCleanup(patch.stop)

    def test_bars_follow_a_split_and_stay_inside_the_range(self):
        with mock.patch.object(zero_charts, '_month', side_effect=month) as read:
            value = zero_charts.collect('KR:005930', '1Y', NOW)
        self.assertEqual([(bar['time'], bar['close']) for bar in value['bars']],
                         [(day('20251223'), 200), (day('20261120'), 220), (day('20261130'), 200), (day('20261201'), 210)])
        self.assertEqual((value['status'], value['interval'], value['basis'], value['checked_at']), ('AVAILABLE', '1d', zero_charts.BASIS, NOW.isoformat()))
        names = sorted(call.args for call in read.call_args_list)
        self.assertEqual((len(names), names[0], names[-1]), (13, ('202512', ''), ('202612', '20261223')))

    def test_an_unconfirmed_share_change_stops_only_the_ranges_that_cross_it(self):
        with mock.patch.object(zero_charts, '_month', side_effect=month):
            with self.assertRaisesRegex(ValueError, 'UNCONFIRMED'):
                zero_charts.collect('KR:002070', '3M', NOW)
            with mock.patch.dict(zero_charts.DAYS, {'1M': 25}):  # starts after 20261120, on the day of the change
                self.assertEqual([bar['close'] for bar in zero_charts.collect('KR:002070', '1M', NOW)['bars']], [5600, 5700, 5800])
            self.assertEqual([bar['close'] for bar in zero_charts.collect('KR:069500', '3M', NOW)['bars']], [90, 91, 92])

    def test_the_running_month_must_reach_the_latest_close(self):
        body = json.dumps(MONTHS['202612']).encode()
        with mock.patch.object(zero_charts.zero_discovery, '_get', return_value=body) as read:
            with self.assertRaisesRegex(ValueError, 'OUTDATED'):
                zero_charts._month('202612', '20261224')
            zero_charts._month('202612', '20261223')
            zero_charts._month('202612', '20261223')
        self.assertEqual(read.call_count, 2)
        self.assertTrue(read.call_args.args[0].endswith('/market-data/fsc_closes_202612.json'))

    def test_two_ranges_at_once_read_each_month_once_and_leave_the_quote_slots_alone(self):
        empty = json.dumps({'dates': ['20261223'], 'closes': {'005930': [100]}, 'ratios': {}}).encode()
        with mock.patch.object(zero_charts.zero_discovery, '_get', return_value=empty) as read, \
             mock.patch.object(zero_charts.rq, '_read_body', side_effect=AssertionError), ThreadPoolExecutor(2) as pool:
            values = list(pool.map(lambda chart_range: zero_charts.collect('KR:005930', chart_range, NOW), ('3M', '1Y')))
        self.assertEqual([value['status'] for value in values], ['AVAILABLE'] * 2)
        self.assertEqual(read.call_count, 13)

    def test_route_serves_korean_daily_ranges_and_leaves_the_rest_upstream(self):
        with mock.patch.object(zero_charts, 'collect', return_value={'status': 'AVAILABLE'}) as collect, \
             mock.patch.object(zero_proxy, 'get_public', return_value=b'{"upstream":1}') as upstream:
            for query in (b'identity=KR%3A069500&range=1Y', b'identity=KR%3A069500&range=1Y', b'identity=KR%3A0001A0&range=1M'):
                self.assertEqual(json.loads(call(query).body), {'status': 'AVAILABLE'})
            for query in (b'identity=KR%3A005930&range=5Y', b'identity=US%3ASPY&range=1Y'):
                self.assertEqual(json.loads(call(query).body), {'upstream': 1})
        self.assertEqual((collect.call_count, upstream.call_count), (2, 2))
        zero_proxy._cache.clear(); zero_proxy._failed.clear()
        with mock.patch.object(zero_charts, 'collect', side_effect=OSError('SECRET-TOKEN-XYZ-31415')):
            response = call(b'identity=KR%3A069500&range=1Y')
        self.assertEqual((response.status_code, json.loads(response.body)), (503, {'error': 'CHART_UNAVAILABLE'}))

    def test_unusable_requests_raise(self):
        for identity, chart_range in (('US:SPY', '1Y'), ('KR:5930', '1Y'), ('KR:005930', '5Y'), ('KR:999999', '1Y')):
            with self.assertRaises(ValueError):
                zero_charts.collect(identity, chart_range, NOW)


if __name__ == '__main__':
    unittest.main()
