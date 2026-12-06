import unittest

import numpy as np
import pandas as pd

from backend.backtesting.lightgbm_explain import contributions, distribution, fit_model, training_at


class LightGBMExplanationTest(unittest.TestCase):
    def test_attribution_reconstructs_raw_score_and_market_reference(self):
        signal = np.arange(80, dtype=float)
        data = pd.DataFrame({"left": signal, "right": 80 - signal, "return": signal / 1000})
        model = fit_model(data, ["left", "right"])
        row = data.loc[[75], ["left", "right"]]
        raw, base, base_price, attributions, allocation = contributions(model, row, 16_515.)
        self.assertAlmostEqual(base + attributions.sum(), raw, places=10)
        self.assertAlmostEqual(base_price + allocation.sum(), 16_515 * np.exp(raw / 100), places=8)

    def test_training_and_residuals_exclude_immature_labels(self):
        origin = pd.Timestamp("2026-12-04")
        starts = pd.date_range("2025-02-01", periods=30, freq="W-FRI")
        history = pd.DataFrame({"origin": starts, "due": starts + pd.Timedelta(days=90),
                                "actual": np.full(len(starts), 101.), "prediction": np.full(len(starts), 100.)})
        # A large future outcome with an unmatured due date must not affect any reported quantile.
        history.loc[0, ["due", "actual"]] = [origin + pd.Timedelta(days=1), 300.]
        available = training_at(history.set_index("origin"), origin)
        self.assertEqual(len(available), 29)
        calibration = distribution(history, origin, 110, 100)
        self.assertEqual(calibration["n"], 29)
        self.assertAlmostEqual(calibration["p30"], 111.1)
        self.assertAlmostEqual(calibration["p70"], 111.1)
        self.assertEqual(calibration["p_up"], 1.)
