import unittest

import numpy as np
import pandas as pd

from backend.home_board import aligned_metrics, calibrated_quantiles, nodes_forecast


class HomeBoardTest(unittest.TestCase):
    def test_quantiles_ignore_unmatured_errors(self):
        history = pd.DataFrame({
            "origin": ["2025-01-01"] * 27, "due": ["2025-02-01"] * 26 + ["2025-05-01"],
            "prediction": [10.] * 27, "actual_index": [11.] * 26 + [500.],
        })
        q = calibrated_quantiles(history, "2025-03-01", 100)
        self.assertAlmostEqual(q["p30"], 110)
        self.assertAlmostEqual(q["p70"], 110)
        self.assertIsNone(calibrated_quantiles(history.tail(26), "2025-03-01", 100))

    def test_compare_requires_identical_task_origins_and_targets(self):
        records = pd.DataFrame({
            "origin_year": [2026, 2026], "origin": ["2026-01-01", "2026-01-08"],
            "due": ["2026-01-08", "2026-01-15"], "target": ["2026-01-08", "2026-01-15"],
            "origin_index": [100., 110.], "actual_index": [110., 103.], "prediction": [100., 110.],
        })
        self.assertEqual(aligned_metrics(records, records)[0]["mae_gain_pct"], 0)
        self.assertEqual(aligned_metrics(records.head(1), records), [])
        with self.assertRaisesRegex(ValueError, "Outcome mismatch"):
            aligned_metrics(records.assign(actual_index=[109., 103.]), records)

    def test_forward_status_uses_exact_version_and_valid_probs(self):
        row = dict(model="x", model_version="v1", horizon_days=90, origin="2026-12-04", due="2027-03-04",
                   prediction=102., origin_index=100., p10=95., p50=102., p90=110., p_up=.6, p_down=.2, p_flat=.2)
        market = dict(date="2026-12-04", index=100., settlement=1000.)
        key = ("2026-12-04", "2027-03-04", 90, "x", "v1")
        valid = nodes_forecast(row, pd.DataFrame(), market, {key: {"prediction": 102, "evaluation": "pending"}})
        self.assertEqual(valid["value"], 1020)
        self.assertIn("已登记", valid["forward"])
        self.assertIsNone(valid["quantiles"]["p30"])
        invalid = nodes_forecast(dict(row, p_flat=np.nan), pd.DataFrame(), market, {})
        self.assertTrue(all(p is None for p in invalid["probabilities"].values()))
        self.assertIn("尚未登记", invalid["forward"])
