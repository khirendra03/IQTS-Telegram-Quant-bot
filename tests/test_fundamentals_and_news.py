import tempfile
import unittest
from pathlib import Path

from iqts.core.config import load_config
from iqts.database.migrations import run_migrations
from iqts.engines.fundamentals import evaluate_fundamentals, upsert_fundamentals
from iqts.engines.news import get_sentiment_summary, parse_rss_xml
from iqts.universe.security_master import seed_universe_from_config


class TestFundamentalsAndNews(unittest.TestCase):
    def test_fundamental_scoring_and_insufficient_data_guard(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)

            # Only 3 of 13 metrics -> < 60% -> INSUFFICIENT_DATA
            upsert_fundamentals(db_path, "TCS", "2026-12-01", {"roe_pct": 45.0, "pe_ratio": 28.0, "debt_to_equity": 0.05})
            ev_low = evaluate_fundamentals(db_path, "TCS")
            self.assertEqual(ev_low.status, "INSUFFICIENT_DATA")
            self.assertIsNone(ev_low.score)

            # Complete metrics -> EVALUATED + FAST_GROWER
            upsert_fundamentals(
                db_path,
                "RELIANCE",
                "2026-12-01",
                {
                    "revenue_cagr_pct": 18.0,
                    "eps_cagr_pct": 22.0,
                    "roe_pct": 16.0,
                    "roce_pct": 17.0,
                    "operating_margin_pct": 18.0,
                    "debt_to_equity": 0.4,
                    "interest_coverage": 6.0,
                    "ocf_inr": 100000.0,
                    "fcf_inr": 45000.0,
                    "pe_ratio": 22.0,
                    "pb_ratio": 2.5,
                    "ev_ebitda": 13.0,
                    "earnings_consistency_years": 6,
                },
            )
            ev_full = evaluate_fundamentals(db_path, "RELIANCE")
            self.assertEqual(ev_full.status, "EVALUATED")
            self.assertGreaterEqual(ev_full.score, 85)
            self.assertEqual(ev_full.lynch_category, "FAST_GROWER")

    def test_rss_parsing_sentiment_and_dedup(self):
        cfg = load_config(config_dir=Path("config"), env_file=None, require_token=False)
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "iqts.db"
            run_migrations(db_path)
            seed_universe_from_config(db_path, cfg.seed_universe)

            rss = """<?xml version="1.0" encoding="UTF-8"?>
            <rss><channel>
                <item><title>RELIANCE Q3 profit jump beats estimates</title><link>https://example.com/1</link></item>
                <item><title>TCS faces regulatory penalty warning</title><link>https://example.com/2</link></item>
            </channel></rss>"""
            items = parse_rss_xml(db_path, rss)
            self.assertEqual(len(items), 2)
            self.assertEqual(items[0].symbol, "RELIANCE")
            self.assertEqual(items[0].sentiment, "POSITIVE")
            self.assertEqual(items[1].sentiment, "NEGATIVE")

            # Re-parse same RSS -> deduplicated in SQLite
            parse_rss_xml(db_path, rss)
            summ = get_sentiment_summary(db_path)
            self.assertEqual(summ["POSITIVE"], 1)
            self.assertEqual(summ["NEGATIVE"], 1)


if __name__ == "__main__":
    unittest.main()
