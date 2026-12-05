from datetime import datetime, timezone
import sqlite3
import unittest

import numpy as np
import pandas as pd

from backend.backtesting.ledger import SCHEMA, record, settle
from backend.backtesting.multifactor import nested_select, targets
from backend.backtesting.risk import adaptive_intervals


class BusinessControlTest(unittest.TestCase):
    def test_period_average_uses_only_genuine_sessions_after_origin(self):
        dates = pd.DatetimeIndex(["2024-01-05", "2024-01-09", "2024-01-12", "2024-01-19"])
        index = pd.Series([100, 110, 120, 130], index=dates)
        self.assertEqual(targets(index, 7).iloc[0]["actual"], 120)
        self.assertEqual(targets(index, 7, average=True).iloc[0]["actual"], 115)

    def test_nested_configuration_ignores_late_inner_outcomes(self):
        rows = []
        for config, prediction in [("one", 101), ("two", 120)]:
            for origin, due, actual in [
                ("2024-12-13", "2024-12-20", 100),
                ("2024-12-27", "2025-01-03", 200),
                ("2025-01-10", "2025-01-17", 150),
                ("2026-01-09", "2026-01-16", 100),
            ]:
                rows.append(dict(family="model", config=config, origin=pd.Timestamp(origin),
                                 due=pd.Timestamp(due), actual=actual, prediction=prediction))
        result = nested_select(pd.DataFrame(rows))
        self.assertEqual(result.loc[result["outer_year"].eq(2025), "config"].tolist(), ["one"])

    def test_interval_waits_for_delayed_error(self):
        dates = pd.date_range("2024-01-01", periods=40, freq="7D")
        history = pd.DataFrame({"origin": dates[:-1], "due": dates[:-1] + pd.Timedelta(days=14),
                                "actual_index": 102., "prediction": 100., "horizon_days": 14, "model": "n"})
        future = pd.DataFrame({"origin": [dates[-1]], "due": [dates[-1] + pd.Timedelta(days=14)],
                               "prediction": [100.], "horizon_days": [14], "model": ["n"]})
        vol = pd.Series(.01, index=dates)
        first = adaptive_intervals(history, future, vol).iloc[-1]
        history.loc[history.index[-1], "actual_index"] = 200
        second = adaptive_intervals(history, future, vol).iloc[-1]
        np.testing.assert_equal(first["risk_hi"], second["risk_hi"])
        self.assertEqual(first["adaptive_n"], 38)

    def test_ledger_once_only_and_outcome_availability(self):
        row = {"origin": "2026-12-04", "due": "2026-12-11", "horizon_days": 7, "model": "naive",
               "converged": True, "adopted": True, "origin_index": 100, "prediction": 100,
               "p10": 95, "p50": 100, "p90": 105, "p_up": .3, "p_down": .3, "p_flat": .4,
               "risk_lo": 94, "risk_hi": 106}
        issue = datetime(2026, 12, 5, tzinfo=timezone.utc)
        with sqlite3.connect(":memory:") as db:
            db.executescript(SCHEMA)
            self.assertEqual(record(db, pd.DataFrame([row]), "v1", "data", issue), 1)
            self.assertEqual(record(db, pd.DataFrame([row]), "v1", "data", issue), 0)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE forecast SET payload='{}'")
            dates = pd.to_datetime(["2026-12-04", "2026-12-11"])
            actual = pd.Series([100, 101], index=dates)
            self.assertEqual(settle(db, actual, {}, issue), 0)
            released = pd.Timestamp("2026-12-11T07:20:16Z")
            self.assertEqual(settle(db, actual, {dates[1]: released}, issue), 0)
            now = datetime(2026, 12, 12, tzinfo=timezone.utc)
            self.assertEqual(settle(db, actual, {dates[1]: released}, now), 1)
            self.assertEqual(settle(db, actual, {dates[1]: released}, now), 0)
