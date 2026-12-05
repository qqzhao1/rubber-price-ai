import unittest

import numpy as np
import pandas as pd

from backend.backtesting.reference_price import convert, paired_price_replay


class ReferencePriceTest(unittest.TestCase):
    def market(self):
        return pd.DataFrame({
            "date": ["2025-01-02", "2025-01-09"],
            "nr_index": [100., 103.], "nr_settle": [16000., 16900.],
            "nr_contract": ["nr2502", "nr2503"],
            "ru_index": [90., 88.], "ru_settle": [19000., 18900.],
            "ru_contract": ["ru2503", "ru2503"],
        })

    def test_conversion_uses_actual_origin_and_keeps_target_units(self):
        source = pd.DataFrame({"origin": ["2025-01-02", "2025-01-02"], "series": ["nr", "ru"],
                               "target_type": ["index_endpoint", "selected_settlement_cny_t"],
                               "origin_value": [100., 19000.], "prediction": [105., 19500.],
                               "p10": [95., np.nan], "p50": [103., np.nan], "p90": [110., np.nan],
                               "p_up": [.6, np.nan], "p_down": [.3, np.nan], "p_flat": [.1, np.nan],
                               "risk_lo": [92., np.nan], "risk_hi": [112., np.nan]})
        result = convert(source, self.market())
        self.assertEqual(result.loc[0, "reference_cny_t"], 16800.)
        self.assertEqual(result.loc[0, "p10_reference_cny_t"], 15200.)
        self.assertTrue(pd.isna(result.loc[1, "reference_cny_t"]))
        self.assertEqual(result.loc[1, "direct_selected_settle_cny_t"], 19500.)
        source.loc[0, "origin_value"] = 99
        with self.assertRaisesRegex(ValueError, "origin disagrees"):
            convert(source, self.market())

    def test_compare_against_same_official_target_in_currency_units(self):
        common = {"series": "nr", "family": "ridge", "horizon_days": 7, "outer_year": 2025,
                  "origin": "2025-01-02", "due": "2025-01-09", "target": "2025-01-09"}
        prediction = pd.DataFrame([dict(common, target_type="index_endpoint", prediction=105., actual=103.),
                                   dict(common, target_type="selected_settlement_cny_t", prediction=16700., actual=16900.)])
        pairs, metrics = paired_price_replay(prediction, self.market())
        self.assertTrue(pairs.loc[0, "roll_between_dates"])
        self.assertAlmostEqual(metrics.set_index("method").loc["mapped", "mae_cny_t"], 100.)
        self.assertAlmostEqual(metrics.set_index("method").loc["direct", "mae_cny_t"], 200.)
