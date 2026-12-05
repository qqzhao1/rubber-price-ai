from unittest import TestCase
import pandas as pd

from backend.procurement import Assumptions, history, simulate


class ProcurementReplayTest(TestCase):
    def test_received_only_after_lead_and_forecast_known_prior_day(self):
        dates = pd.bdate_range("2026-01-05", periods=10)
        market = pd.DataFrame({"date": dates, "nr_settle": 16000.})
        prediction = pd.DataFrame({"series": ["nr"], "family": ["lightgbm_core"], "target_type": ["index_endpoint"],
                                   "horizon_days": [30], "origin": [dates[0]], "last_train_due": [dates[0]],
                                   "prediction": [103.], "origin_value": [100.]})
        frame = history(market, prediction)
        self.assertTrue(pd.isna(frame["signal"].iat[0]))
        self.assertAlmostEqual(frame["signal"].iat[1], .03)
        replay = simulate(frame, "fixed_period", Assumptions())
        self.assertEqual(replay["ordered_tons"].iat[0], 20.)
        self.assertEqual(replay["received_tons"].iloc[:3].sum(), 0.)
        self.assertEqual(replay["received_tons"].iat[3], 20.)
        self.assertTrue(replay["inventory_tons"].ge(0).all())
