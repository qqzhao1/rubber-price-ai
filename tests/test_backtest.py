import unittest

import numpy as np
import pandas as pd

from backend.backtesting.rolling import (
    empirical_calibration,
    mature_training,
    settlement_index,
    weekly_samples,
)
from scripts.collect_exchange_data import contract_rows


class ExchangeArchiveTest(unittest.TestCase):
    def test_grouped_contract_and_chinese_columns(self):
        rows = [
            ["合约", "交易日期", "结算价", "成交量", "持仓量"],
            ["nr2405", "20240102", 12000, 30, 100],
            ["", "20240103", 12100, 40, 110],
            ["ru2405", "20240103", 13000, 45, 110],
        ]
        self.assertEqual(list(contract_rows(rows, {"nr"})), [
            ("20240102", "nr", "nr2405", 12000.0, 30.0, 100.0),
            ("20240103", "nr", "nr2405", 12100.0, 40.0, 110.0),
        ])


class BacktestTimingTest(unittest.TestCase):
    def test_roll_uses_prior_open_interest_and_same_contract_return(self):
        rows = [
            ("2024-01-02", "nr2402", 100, 100, 100),
            ("2024-01-02", "nr2403", 110, 75, 75),
            ("2024-01-03", "nr2402", 105, 65, 65),
            ("2024-01-03", "nr2403", 120, 200, 200),
            ("2024-01-04", "nr2402", 106, 30, 30),
            ("2024-01-04", "nr2403", 126, 300, 300),
        ]
        tape = pd.DataFrame(rows, columns=["date", "contract", "settle", "volume", "open_interest"])
        tape["date"] = pd.to_datetime(tape["date"])
        index = settlement_index(tape)
        self.assertEqual(index["contract"].tolist(), ["nr2402", "nr2402", "nr2403"])
        np.testing.assert_allclose(index["index"], [100, 105, 110.25])

    def test_target_never_moves_past_due_or_uses_unfinished_window(self):
        dates = pd.to_datetime(["2024-01-05", "2024-01-11", "2024-01-19", "2024-01-24"])
        nr = pd.DataFrame({"index": [100, 105, 108, 109]}, index=dates)
        result = weekly_samples(nr, pd.DataFrame({"lag": 1}, index=dates), 7)
        self.assertEqual(result.index.tolist(), [dates[0]])
        self.assertEqual(result["target"].tolist(), [dates[1]])

    def test_training_and_interval_wait_until_due_date(self):
        training_dates = pd.to_datetime(["2024-01-01", "2024-01-02"])
        samples = pd.DataFrame({"due": pd.to_datetime(["2024-01-08", "2024-01-09"])}, index=training_dates)
        origin = pd.Timestamp("2024-01-08")
        self.assertEqual(mature_training(samples, origin, 3).index.tolist(), [training_dates[0]])
        history = [(origin, 0.02)] * 26 + [(origin + pd.Timedelta(days=1), 0.50)] * 30
        p10, p50, p90, p_up, count = empirical_calibration(history, origin, 0.01, 100)
        np.testing.assert_allclose([p10, p50, p90], 100 * np.exp(0.03))
        self.assertEqual((p_up, count), (1.0, 26))


if __name__ == "__main__":
    unittest.main()
