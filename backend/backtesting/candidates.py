"""Price forecasting candidates and finite, predeclared tuning grids."""

from dataclasses import dataclass
from time import perf_counter
import warnings

from lightgbm import LGBMRegressor
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.linear_model import ElasticNet, Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from statsmodels.tools.sm_exceptions import ConvergenceWarning
from statsmodels.tsa.holtwinters import ExponentialSmoothing
from statsmodels.tsa.statespace.sarimax import SARIMAX
from xgboost import XGBRegressor

from backend.backtesting.rolling import HORIZONS, NR_FEATURES, RU_FEATURES


FX_FEATURES = ["fx_ret_5", "fx_ret_20", "fx_age_days"]


@dataclass(frozen=True)
class Candidate:
    family: str
    parameter: object = None
    columns: tuple = ()

    @property
    def key(self):
        return self.family if self.parameter is None else f"{self.family}:{self.parameter}"

    @property
    def direct(self):
        return bool(self.columns)


def registry():
    candidates = [Candidate("naive"), Candidate("drift"), Candidate("moving_average", 4),
                  Candidate("moving_average", 12), Candidate("arima", 1), Candidate("arima", 2),
                  Candidate("sarima", 13), Candidate("sarima", 26),
                  Candidate("ets", "level"), Candidate("ets", "damped"),
                  Candidate("sarimax", 1), Candidate("sarimax", 2)]
    for family, grid in {"elasticnet": (0.03, 0.15), "random_forest": (2, 4),
                         "lightgbm": (3, 7), "xgboost": (1, 2), "catboost": (2, 4),
                         "ridge_nr": (10,), "ridge_nr_ru": (10,), "ridge_nr_fx": (10,),
                         "ridge_nr_ru_fx": (10,)}.items():
        columns = list(NR_FEATURES)
        if family in ("ridge_nr_ru", "ridge_nr_ru_fx"):
            columns.extend(RU_FEATURES)
        if family in ("ridge_nr_fx", "ridge_nr_ru_fx"):
            columns.extend(FX_FEATURES)
        candidates.extend(Candidate(family, parameter, tuple(columns)) for parameter in grid)
    return {candidate.key: candidate for candidate in candidates}


def regressor(candidate):
    family, value = candidate.family, candidate.parameter
    if family == "elasticnet":
        return make_pipeline(StandardScaler(), ElasticNet(alpha=value, l1_ratio=0.5, max_iter=5000))
    if family.startswith("ridge_"):
        return make_pipeline(StandardScaler(), Ridge(alpha=value))
    if family == "random_forest":
        return RandomForestRegressor(n_estimators=35, max_depth=value, min_samples_leaf=8,
                                     n_jobs=1, random_state=42)
    if family == "lightgbm":
        return LGBMRegressor(n_estimators=35, num_leaves=value, learning_rate=0.05,
                             min_child_samples=12, n_jobs=1, verbosity=-1, random_state=42)
    if family == "xgboost":
        return XGBRegressor(n_estimators=35, max_depth=value, learning_rate=0.05,
                            n_jobs=1, tree_method="hist", random_state=42)
    if family == "catboost":
        from catboost import CatBoostRegressor

        return CatBoostRegressor(iterations=35, depth=value, learning_rate=0.05, thread_count=1,
                                 random_seed=42, verbose=False, allow_writing_files=False)
    raise ValueError(f"Unknown regressor: {family}")


def direct_prediction(candidate, training, row):
    columns = list(candidate.columns)
    model = regressor(candidate)
    now = perf_counter()
    model.fit(training[columns], 100 * training["return"])
    trained = perf_counter()
    prediction = float(model.predict(row[columns])[0]) / 100
    return prediction, (trained - now) * 1000, (perf_counter() - trained) * 1000, True


def weekly_history(nr, fx, origin, window_years):
    # Anchor a regular seven-day series on the last available settlement at the origin.
    start = nr.index[0]
    if window_years:
        start = max(start, origin - pd.DateOffset(years=window_years))
    weeks = (origin - start).days // 7
    dates = pd.date_range(end=origin, periods=weeks + 1, freq="7D")
    price = np.log(nr["index"].reindex(dates, method="ffill")).to_numpy()
    exchange = np.log(fx.reindex(dates, method="ffill")).to_numpy()
    return price, exchange


def path_predictions(candidate, price, exchange):
    family, value = candidate.family, candidate.parameter
    start = perf_counter()
    steps = np.arange(1, (max(HORIZONS) + 6) // 7 + 1)
    model, future, ok = None, None, True
    if family == "ets":
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ConvergenceWarning)
            model = ExponentialSmoothing(price, trend="add" if value == "damped" else None,
                                         damped_trend=value == "damped").fit()
        ok = not any(issubclass(item.category, ConvergenceWarning) for item in caught)
    if family in ("arima", "sarima", "sarimax"):
        exog = None
        if family == "sarimax":
            # Assume no additional FX changes after the forecast origin.
            exog = 100 * (exchange - exchange[0])
            future = np.full((len(steps), 1), exog[-1])
        order = (1 if family == "sarima" else value, 1, 0)
        seasonal = (1, 0, 0, value) if family == "sarima" else (0, 0, 0, 0)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ConvergenceWarning)
            warnings.filterwarnings("ignore", message="Non-stationary starting autoregressive")
            model = SARIMAX(price, exog=exog, order=order, seasonal_order=seasonal).fit(
                disp=False, maxiter=80)
        ok = bool(model.mle_retvals["converged"])
    trained = perf_counter()
    if family == "naive":
        forecasts = np.full(len(steps), price[-1])
    elif family == "drift":
        forecasts = price[-1] + steps * (price[-1] - price[0]) / (len(price) - 1)
    elif family == "moving_average":
        forecasts = np.full(len(steps), np.log(np.exp(price[-value:]).mean()))
    elif family == "sarimax":
        forecasts = model.forecast(len(steps), exog=future)
    else:
        forecasts = model.forecast(len(steps))
    values = np.interp(np.array(HORIZONS) / 7, steps, forecasts) - price[-1]
    if not np.isfinite(values).all():
        raise ValueError(f"Non-finite forecast from {candidate.key}")
    return dict(zip(HORIZONS, values)), (trained - start) * 1000, (perf_counter() - trained) * 1000, ok
