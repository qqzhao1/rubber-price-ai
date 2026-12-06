from datetime import date
from unittest import TestCase

from scripts.collect_global_industry import observation, parse_release


class GlobalIndustryTest(TestCase):
    def test_current_tonnages_are_separate_from_prior_values(self):
        release = date(2026, 11, 10)
        page = b"""<html><main><span>Latest Release : 10 November 2026</span>
        <p>For current natural rubber production in September 2026, see this dashboard.</p>
        <p>Natural Rubber (NR) production recorded a rise in September 2026
        (31,657 tonnes) as compared to August 2026 (29,510 tonnes).</p>
        <p>Total stocks of NR in September 2026 increased to 142,523 tonnes.</p>
        <p>Exports of Malaysia's NR amounted to 29,438 tonnes in September 2026,
        a decrease from 33,426 tonnes in August 2026.</p></main></html>"""
        month, values = parse_release(page, release, "10.11.2026 - Monthly Rubber Statistics, September 2026")
        self.assertEqual(month, date(2026, 9, 30))
        self.assertEqual(values, {"production": 31657, "stocks": 142523, "exports": 29438})
        with self.assertRaisesRegex(ValueError, "release date"):
            parse_release(page, date(2026, 11, 9), "September 2026")

    def test_daily_availability_waits_until_the_next_local_day(self):
        actual = observation("r", date(2026, 9, 30), date(2026, 11, 10), 31, "tonne",
                             {"source": "official", "sha256": "digest", "ingested_at": "2026-12-06"})
        self.assertEqual(actual["published_at"], "2026-11-10")
        self.assertEqual(actual["available_at"], "2026-11-11")
        self.assertEqual(actual["quality_flag"], "verified_release")
