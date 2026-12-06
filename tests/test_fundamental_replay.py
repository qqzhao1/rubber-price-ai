import unittest

import numpy as np
import pandas as pd

from backend.backtesting.fundamental_features import Driver, release_panel, timeline
from backend.backtesting.fundamental_metrics import distributions, greedy_nonoverlap
from backend.backtesting.fundamental_replay import combine, daily_targets


class VintageControls(unittest.TestCase):
    def test_same_vintage_month_lags_and_before_after_cutoff(self):
        raw = pd.DataFrame({"series_id": ["monthly"] * 3,
            "observation_time": pd.to_datetime(["2025-01-31", "2025-02-28", "2025-01-31"]),
            "available_at": pd.to_datetime(["2025-02-16 00:00Z", "2025-03-16 00:00Z", "2025-03-17 11:00Z"]),
            "sensitivity_available_at": pd.to_datetime([None] * 3, utc=True),
            "published_at": ["2025-02-15", "2025-03-15", "2025-03-17"], "value": [100., 120., 110.],
            "quality_flag": ["verified_vintage"] * 3, "source": ["source"] * 3, "revision_id": ["1", "2", "3"],
            "ingested_at": pd.to_datetime(["2026-01-01"] * 3, utc=True)})
        proven = timeline(raw, "strict")
        dates = pd.to_datetime(["2025-03-15", "2025-03-16", "2025-03-17", "2025-03-18"])
        values, known = release_panel(proven, dates, {"monthly": Driver("industry", "monthly", 100)})
        self.assertTrue(np.isnan(values.iloc[0]["monthly_m1"]))
        self.assertAlmostEqual(values.iloc[1]["monthly_m1"], np.log(120 / 100))
        self.assertAlmostEqual(values.iloc[2]["monthly_m1"], np.log(120 / 100))
        self.assertAlmostEqual(values.iloc[3]["monthly_m1"], np.log(120 / 110))
        self.assertEqual(known.iloc[3]["monthly_m1"], pd.Timestamp("2025-03-17 11:00Z"))

    def test_sensitivity_never_enters_strict_replay(self):
        raw = pd.DataFrame({"series_id": ["x"], "value": [5.], "observation_time": pd.to_datetime(["2020-01-01"]),
                            "available_at": pd.to_datetime(["2026-01-01"], utc=True),
                            "sensitivity_available_at": pd.to_datetime(["2020-01-11"], utc=True),
                            "published_at": [None], "ingested_at": pd.to_datetime(["2026-01-01"], utc=True),
                            "quality_flag": ["reanalysis_lag_sensitivity_only"], "source": ["source"], "revision_id": ["1"]})
        self.assertTrue(timeline(raw, "strict").empty)
        self.assertEqual(timeline(raw, "sensitivity")["known"].iloc[0], pd.Timestamp("2020-01-11T00:00Z"))

    def test_daily_sampling_preserves_exact_endpoint_and_maturity_gate(self):
        series = pd.Series([100., 101., 103., 104.], index=pd.to_datetime(
            ["2025-01-01", "2025-01-02", "2025-01-06", "2025-01-07"]))
        rows = daily_targets(series, 4)
        self.assertEqual(rows.iloc[0]["target"], pd.Timestamp("2025-01-02"))
        self.assertEqual(rows.iloc[-1]["actual"], 103.)
        self.assertEqual(len(rows), 2)

    def test_fusion_and_intervals_ignore_immature_outcomes(self):
        origin = pd.Timestamp("2025-06-01")
        observations = []
        for i in range(30):
            for name, estimate in (("Naive", 96.), ("A_market", 101.)):
                observations.append(dict(model=name, scope="strict", horizon_days=30,
                    origin=origin - pd.Timedelta(days=90 - i), due=origin - pd.Timedelta(days=60 - i),
                    actual=100., prediction=estimate, origin_index=100.))
        immature = [dict(row, origin=origin - pd.Timedelta(days=1), due=origin + pd.Timedelta(days=29),
                         actual=1e6) for row in observations[:2]]
        current = [dict(row, origin=origin, due=origin + pd.Timedelta(days=30), actual=np.nan) for row in observations[:2]]
        self.assertEqual(combine(current, observations), combine(current, observations + immature))
        outputs = distributions(pd.DataFrame(observations + immature + current))
        today = outputs.loc[outputs["origin"].eq(origin)]
        self.assertTrue(today["p50"].eq(100).all())
        self.assertTrue(today["calibration_n"].eq(30).all())
        self.assertEqual(len(greedy_nonoverlap(outputs.loc[outputs["model"].eq("Naive") & outputs["actual"].notna()])), 2)
