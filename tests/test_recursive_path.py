import unittest

import numpy as np
import pandas as pd

from backend.backtesting.recursive_path import recurse


class RecursivePathTest(unittest.TestCase):
    def test_weekend_carries_value_and_next_step_consumes_prediction(self):
        history = np.repeat(100.0, 45)
        future = pd.date_range("2026-12-04", periods=4)
        features = []
        def fit(x):
            features.append(x.copy())
            return np.array([1.])
        data = recurse(history, {"trial": fit}, future)
        np.testing.assert_allclose(data["trial"], 100 * np.exp([.01, .01, .01, .02]))
        self.assertEqual(features[0][0, 0], 0)
        self.assertAlmostEqual(features[1][0, 2], 1.)
        np.testing.assert_allclose(data["naive"], 100)
