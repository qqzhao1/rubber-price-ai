from unittest import TestCase

import numpy as np
import pandas as pd

from backend.backtesting.forest_forward import HORIZON, daily_targets, empirical_and_adaptive, training


class ForestForwardTest(TestCase):
    def test_daily_target_uses_last_pre_due_trade_and_waits_for_maturity(self):
        dates = pd.bdate_range("2025-01-01", "2025-07-31")
        prices = pd.Series(np.arange(len(dates), dtype=float) + 100, index=dates)
        rows = daily_targets(prices)
        origin = pd.Timestamp("2025-01-06")
        label = rows.loc[origin]
        self.assertEqual(label["due"], origin + pd.Timedelta(days=HORIZON))
        self.assertEqual(label["target"], pd.Timestamp("2025-04-04"))
        self.assertNotIn(origin, training(rows, label["target"], 3).index)
        self.assertIn(origin, training(rows, label["due"], 3).index)

    def test_future_probability_ignores_unmatured_realization(self):
        origins = pd.date_range("2024-01-01", periods=50, freq="W-MON")
        current = origins[-1] + pd.Timedelta(days=7)
        historical = pd.DataFrame({
            "model": "rf", "horizon_days": HORIZON, "origin": origins,
            "due": origins + pd.Timedelta(days=HORIZON), "prediction": 100.,
            "origin_value": 100., "actual": 105.,
        })
        historical.loc[historical["due"].gt(current), "actual"] = 999.
        future = pd.DataFrame({"model": ["rf"], "horizon_days": [HORIZON], "origin": [current],
                               "due": [current + pd.Timedelta(days=HORIZON)], "prediction": [100.],
                               "origin_value": [100.]})
        volatility = pd.Series(.01, index=origins.append(pd.DatetimeIndex([current])))
        result = empirical_and_adaptive(historical, future, volatility)
        forecast = result.loc[result["origin"].eq(current)].iloc[0]
        self.assertEqual(forecast["n"], int(historical["due"].le(current).sum()))
        self.assertEqual(forecast["p90"], 105.)
        self.assertEqual(forecast["p_up"], 1.)
