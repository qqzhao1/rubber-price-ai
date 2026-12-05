import unittest

import pandas as pd

from backend.backtesting.calibration_trial import exercise


class CalibrationTrialTest(unittest.TestCase):
    def test_newest_unmatured_label_cannot_change_earlier_interval(self):
        dates = pd.date_range("2024-01-01", periods=90, freq="7D")
        history = pd.DataFrame({"origin": dates, "due": dates + pd.Timedelta(days=60),
                                "actual_index": 102., "prediction": 100., "origin_index": 100.,
                                "horizon_days": 60, "model": "n", "risk_lo": float("nan")})
        vol = pd.Series(.01, index=dates)
        before = exercise(history, vol, {60: "n"})
        history.loc[history.index[-2], "actual_index"] = 200.
        after = exercise(history, vol, {60: "n"})
        for column in ["low", "high", "p_up", "cal_p_up"]:
            self.assertEqual(before.loc[before.origin.eq(dates[-1]), column].tolist(),
                             after.loc[after.origin.eq(dates[-1]), column].tolist())
