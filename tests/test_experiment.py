import unittest

import numpy as np
import pandas as pd

from backend.backtesting.experiment import available_fx, calibrate, metrics, selection
from scripts.extend_exchange_data import daily_rows


class ExperimentControlsTest(unittest.TestCase):
    def test_fx_waits_until_available(self):
        quotes = pd.DataFrame({
            "observation_date": pd.to_datetime(["2026-11-26", "2026-11-27"]),
            "available_date": pd.to_datetime(["2026-11-27", "2026-11-28"]),
            "value": [7.0, 7.1],
        })
        quotes = quotes.iloc[::-1]
        rate, age = available_fx(quotes, pd.to_datetime(["2026-11-27", "2026-11-30"]))
        self.assertEqual(rate.tolist(), [7.0, 7.1])
        self.assertEqual(age.tolist(), [1, 3])

    def test_daily_parser_rejects_wrong_date_and_subtotals(self):
        a_row = {"PRODUCTID": "nr_f", "DELIVERYMONTH": "2701", "SETTLEMENTPRICE": 14000,
                 "OPENINTEREST": 30, "VOLUME": 3}
        doc = {"report_date": "20261201", "update_date": "20261201 15:30:00",
               "o_curinstrument": [a_row, dict(a_row, DELIVERYMONTH="subtotal")]}
        self.assertEqual(len(daily_rows(doc, "20261201", "nr")), 1)
        with self.assertRaises(ValueError):
            daily_rows(doc, "20261202", "nr")

    def test_selection_filters_unstable_candidate(self):
        view = pd.DataFrame({"horizon_days": [7, 7, 7], "model": ["naive", "a:1", "a:2"],
                             "family": ["naive", "a", "a"], "mae_index": [2, 0.5, 1.2],
                             "convergence_pct": [100, 90, 100]})
        champions, slate = selection(view)
        self.assertEqual(champions, {7: "a:2"})
        self.assertEqual(slate, {7: ["a:2", "naive"]})

    def test_calibration_conditions_only_on_mature_error(self):
        origin = pd.Timestamp("2026-07-05")
        due = pd.date_range(end=origin, periods=26)
        sample = {"origin": origin, "model": "naive", "horizon_days": 7,
                  "prediction": 100, "origin_index": 100}
        history = pd.DataFrame([dict(sample, origin=day - pd.Timedelta(days=7), due=day,
                                     actual_index=105) for day in due])
        history.loc[len(history)] = dict(sample, due=origin + pd.Timedelta(days=7), actual_index=50)
        result = calibrate([sample], history).iloc[0]
        self.assertEqual(result.n_calibration, 26)
        np.testing.assert_allclose([result["p10"], result["p50"], result["p90"]], 105)
        self.assertEqual(result.p_up, 1)
        self.assertEqual(result.p_down, 0)

    def test_direction_balances_actual_classes(self):
        view = pd.DataFrame({"horizon_days": 7, "model": "naive", "family": "naive",
                             "origin_index": 100, "prediction": 100, "actual_index": [90, 100, 100, 110],
                             "mase_scale": 2, "fit_ms": 0, "predict_ms": 0, "converged": True})
        result = metrics(view).iloc[0]
        self.assertEqual(result.mae_index, 5)
        self.assertEqual(result.mase, 2.5)
        self.assertEqual(result.direction_pct, 50)
        self.assertAlmostEqual(result.balanced_accuracy_pct, 100 / 3)
