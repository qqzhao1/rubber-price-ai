import unittest

import pandas as pd

from scripts.collect_rubber_weather import (SENSITIVITY, STRICT, enso_bulletin, normalized_weather,
                                            rolling_features)


class RubberWeatherTest(unittest.TestCase):
    def test_enso_date_and_advisory_vintage(self):
        page = ("<p>12 March 2026</p><p>ENSO Alert System Status: "
                "La Ni&ntilde;a Advisory / El Ni&ntilde;o Watch</p>"
                "<p>Synopsis: conditions evolving. The latest weekly Ni&ntilde;o-3.4 "
                "index value was -0.5&deg;C.</p>").encode()
        meta = {"retrieved_at_utc": "2026-04-01T12:00:00Z", "url": "https://example.test/cpc", "sha256": "a"}
        records, _ = enso_bulletin(page, pd.Timestamp("2026-03-01"), meta)
        self.assertEqual(records[0]["value"], -1)
        self.assertEqual(records[1]["value"], -.5)
        self.assertEqual(records[0]["published_at"], "2026-03-12")
        self.assertEqual(records[0]["available_at"], "2026-03-13T04:00:00+00:00")
        self.assertEqual(records[0]["quality_flag"], STRICT)
        with self.assertRaisesRegex(ValueError, "archive month"):
            enso_bulletin(page, pd.Timestamp("2026-02-01"), meta)

    def test_reanalysis_has_no_verified_publication_timestamp(self):
        sample = pd.DataFrame({"precip": [8, 22]}, index=pd.date_range("2026-12-01", periods=2))
        raw = {"retrieved_at_utc": "2026-12-06T12:00:00Z", "url": "https://example.test/nasa", "sha256": "a"}
        rows = normalized_weather("test", sample, raw, {"precip": "mm/day"}, 10, pd.Timestamp("2026-12-11"))
        self.assertEqual(rows["value"].tolist(), [8])
        self.assertEqual(rows["quality_flag"].iat[0], SENSITIVITY)
        self.assertEqual(rows["published_at"].iat[0], "")
        self.assertEqual(rows["available_at"].iat[0], "")
        self.assertEqual(rows["sensitivity_available_at"].iat[0], "2026-12-12T00:00:00+00:00")

    def test_wet_streak_waits_after_gap_and_windows_require_complete_history(self):
        dates = pd.date_range("2020-01-01", periods=15)
        obs = [0., 2., 3., float("nan"), 2., 5., 0., 1., 2., 10., 2., 0., 1., 2., 3.]
        frame = pd.DataFrame({"precip": obs, "temp": 25, "temp_max": 35, "soil": .4}, index=dates)
        weather = rolling_features(frame)
        self.assertEqual(weather["wet_streak"].iloc[2], 2)
        self.assertTrue(weather["wet_streak"].iloc[4:6].isna().all())
        self.assertEqual(weather["wet_streak"].iloc[8], 2)
        self.assertTrue(pd.isna(weather["precip_7d"].iloc[9]))
        self.assertEqual(weather["precip_7d"].iloc[10], sum(obs[4:11]))
        self.assertEqual(weather["high_days_14d"].iloc[-1], 14)


if __name__ == "__main__":
    unittest.main()
