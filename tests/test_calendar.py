import unittest
from datetime import date, datetime

from iqts.data.calendar import (
    IST,
    is_market_open,
    is_trading_day,
    latest_expected_trading_date,
    next_trading_date,
)


class TestCalendar(unittest.TestCase):
    def test_holidays_and_session(self):
        holidays = {"2026-01-26": "Republic Day"}
        self.assertFalse(is_trading_day(date(2026, 1, 26), holidays))
        self.assertFalse(is_trading_day(date(2026, 12, 13), holidays))  # Sunday
        self.assertTrue(is_trading_day(date(2026, 12, 14), holidays))   # Monday

        open_dt = datetime(2026, 12, 14, 10, 30, tzinfo=IST)
        closed_dt = datetime(2026, 12, 14, 16, 0, tzinfo=IST)
        self.assertTrue(is_market_open(open_dt, holidays))
        self.assertFalse(is_market_open(closed_dt, holidays))
        self.assertEqual(latest_expected_trading_date(closed_dt, holidays), date(2026, 12, 14))
        self.assertEqual(next_trading_date(date(2026, 1, 23), holidays), date(2026, 1, 27))


if __name__ == "__main__":
    unittest.main()
