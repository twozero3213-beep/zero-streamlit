from datetime import date
import unittest

import check_freshness as check


class FreshnessTest(unittest.TestCase):
    def test_weekends_and_a_long_holiday_do_not_alarm(self):
        ok = {'site': 'OK'}
        self.assertEqual(check.problems('2026-12-24', ok, date(2026, 12, 28)), [])
        self.assertEqual(check.problems('2027-09-13', ok, date(2027, 9, 17)), [])

    def test_stopped_closes_and_an_unreadable_origin_are_reported(self):
        self.assertIn('2026-12-18', check.problems('2026-12-18', None, date(2026, 12, 25))[0])
        self.assertIn('NOT_CONFIGURED', check.problems('2026-12-24', {'site': 'NOT_CONFIGURED'}, date(2026, 12, 28))[0])


if __name__ == '__main__':
    unittest.main()
