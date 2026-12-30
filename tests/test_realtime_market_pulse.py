"""Only invented observations; market-pulse failure must not create market values."""
import io
import unittest
from unittest.mock import patch

from zero.analysis_feed import SPECS, _empty
from zero import realtime_market_pulse
from zero.realtime_market_pulse import RealtimeMarketPulse, get_fx_reference

DAYS = '<Cube time="2026-12-24"><Cube currency="USD" rate="1.25"/><Cube currency="JPY" rate="200"/><Cube currency="KRW" rate="1750"/></Cube>', \
       '<Cube time="2026-12-23"><Cube currency="USD" rate="1.25"/><Cube currency="JPY" rate="200"/><Cube currency="KRW" rate="1800"/></Cube>'


def rates(*days):
    return io.BytesIO(f'<Envelope xmlns="urn:synthetic"><Cube>{"".join(days)}</Cube></Envelope>'.encode())


def feed(**quoted):
    rows = [_empty(spec) for spec in SPECS]
    for row in rows:
        if row['id'] in quoted:
            row.update(quoted[row['id']], market_time='2026-12-24T06:30:00.000Z')
    return {'indices': rows}


KOSPI = dict(price=2500.25, previous_close=2512.5, change_percent=-.487562)


class RealtimeMarketPulseTests(unittest.TestCase):
    def pulse(self, indices, fx):
        with patch('zero.analysis_feed.get_feed', return_value=indices), patch('zero.realtime_market_pulse.urlopen', side_effect=fx):
            return RealtimeMarketPulse.get_market_pulse_summary()

    def test_transport_failure_has_no_fixed_values(self):
        result = self.pulse(feed(), OSError('offline'))
        self.assertEqual((result['state'], result['indices'], result['fx_rates']), ('UNAVAILABLE', [], []))

    def test_indices_are_the_analysis_feed_observations_with_their_own_time(self):
        futures = dict(price=6000, previous_close=5900, change_percent=1.694915)
        result = self.pulse(feed(KOSPI=KOSPI, SP500=dict(futures), ES_FUTURES=futures, DOW=dict(price=1, previous_close=None)), OSError('offline'))
        self.assertEqual(result['state'], 'PARTIAL')
        self.assertEqual([row['symbol'] for row in result['indices']], ['SP500', 'KOSPI'], 'no futures, nothing without a previous close')
        self.assertEqual([row['currency'] for row in result['indices']], ['USD', 'KRW'])
        kospi = result['indices'][1]
        self.assertEqual((kospi['price'], kospi['change'], kospi['updated_at']), (2500.25, -12.25, '2026-12-24T06:30:00.000Z'))
        self.assertIn('%5EKS11', kospi['source_url'])

    def test_won_rates_come_from_two_dated_reference_days(self):
        result = self.pulse(feed(KOSPI=KOSPI), [rates(*reversed(DAYS))])
        self.assertEqual(result['state'], 'AVAILABLE')
        self.assertEqual([(row['pair'], row['rate'], row['change'], row['change_percent'], row['updated_at']) for row in result['fx_rates']],
                         [('USD/KRW', 1400, -40, -2.78, '2026-12-24'), ('JPY/KRW', 875, -25, -2.78, '2026-12-24'), ('EUR/KRW', 1750, -50, -2.78, '2026-12-24')])
        self.assertEqual(result['fx_rates'][0]['name'], '미국 달러(12월 24일 기준)')

    def test_an_incomplete_rate_document_gives_no_rates(self):
        broken = [io.BytesIO(b''), io.BytesIO(b'<html>'), rates(), rates(DAYS[0])]
        broken += [rates(DAYS[0].replace('"1.25"', value), DAYS[1]) for value in ('"nan"', '"0"', '"inf"', '"N/A"')]
        broken += [rates(DAYS[0].replace('"USD"', '"CAD"'), DAYS[1]), io.BytesIO(b'<!DOCTYPE x>' + rates(*DAYS).read())]
        for response in broken:
            with self.subTest(body=response.getvalue()[:120]), patch('zero.realtime_market_pulse.urlopen', return_value=response):
                self.assertEqual(RealtimeMarketPulse.fetch_fx_rates(), [])

    def test_dollar_reference_is_dated_and_reused_but_a_failure_is_retried_soon(self):
        clock = [1000.0]
        with patch.dict(realtime_market_pulse._fx, {'at': 0.0, 'body': None}), patch('zero.realtime_market_pulse.time.monotonic', side_effect=lambda: clock[0]), \
                patch('zero.realtime_market_pulse.urlopen', side_effect=[OSError('offline'), rates(*DAYS), OSError('offline')]) as read:
            status, body = get_fx_reference()
            self.assertEqual((status, body['state'], 'usd_krw' in body), (503, 'UNAVAILABLE', False))
            clock[0] += 59
            self.assertEqual((get_fx_reference()[0], read.call_count), (503, 1))
            clock[0] += 1
            status, body = get_fx_reference()
            self.assertEqual((status, body['usd_krw'], body['base_date'], body['source_url']), (200, 1400, '2026-12-24', RealtimeMarketPulse.FX_URL))
            clock[0] += 3599
            self.assertEqual((get_fx_reference(), read.call_count), ((200, body), 2))
            clock[0] += 1
            self.assertEqual((get_fx_reference()[0], read.call_count), (503, 3), 'an old rate is not passed off as current')


if __name__ == '__main__':
    unittest.main()
