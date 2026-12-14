import unittest

from iqts.indicators.technical import (
    atr,
    ema,
    period_return,
    prior_donchian_high,
    relative_strength_excess,
    relative_volume,
    rsi,
    sma,
)


class TestIndicators(unittest.TestCase):
    def test_basic_indicators(self):
        vals = [10.0, 11.0, 12.0, 13.0, 14.0]
        self.assertAlmostEqual(sma(vals, 5), 12.0)
        self.assertIsNone(sma(vals, 6))
        self.assertGreater(ema(vals, 3), 12.0)

        up_closes = [100.0 + i for i in range(20)]
        self.assertAlmostEqual(rsi(up_closes, 14), 100.0)

        highs = [102.0 + i for i in range(25)]
        lows = [98.0 + i for i in range(25)]
        closes = [100.0 + i for i in range(25)]
        atr_val = atr(highs, lows, closes, 14)
        self.assertIsNotNone(atr_val)
        self.assertAlmostEqual(atr_val, 4.0, places=2)

        self.assertEqual(prior_donchian_high(highs, 20), highs[-2])
        vols = [100.0] * 20 + [200.0]
        self.assertAlmostEqual(relative_volume(vols, 20), 2.0)

    def test_returns_and_rs(self):
        stock = [100.0] * 126 + [120.0]
        bench = [100.0] * 126 + [105.0]
        self.assertAlmostEqual(period_return(stock, 126), 0.20)
        self.assertAlmostEqual(relative_strength_excess(stock, bench, 126), 0.15)


if __name__ == "__main__":
    unittest.main()
