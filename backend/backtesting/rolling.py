"""Run point-in-time weekly backtests for the NR settlement return index."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits


HORIZONS = (7, 14, 30, 60, 90)
NR_LAGS = ["nr_ret_1", "nr_ret_5", "nr_ret_20"]
NR_FEATURES = NR_LAGS + ["nr_ret_60", "nr_vol_20"]
RU_FEATURES = ["ru_ret_5", "ru_ret_20", "ru_vol_20"]
MIN_TRAIN = 60
MIN_CALIBRATION = 26


def settlement_index(tape):
    """Apply returns on a contract selected using the previous settlement."""
    days = list(tape.sort_values(["date", "contract"]).groupby("date", sort=True))
    if not days:
        raise ValueError("Cannot build an index without contract data")
    level, previous, last_contract = 100.0, None, None
    rows = []
    for date, current in days:
        current = current.set_index("contract", verify_integrity=True)
        available = current if previous is None else previous
        eligible = available[
            (available.index.str[-4:] > date.strftime("%y%m"))
            & (available["open_interest"] > 0)
        ]
        if last_contract is not None:
            eligible = eligible[eligible.index >= last_contract]
        if eligible.empty:
            raise ValueError(f"No eligible contract at {date.date()}")
        contract = eligible.sort_values(
            ["open_interest", "volume"], ascending=False, kind="stable"
        ).index[0]
        if contract not in current.index:
            raise ValueError(f"Previously selected contract {contract} is missing on {date.date()}")
        settlement = current.at[contract, "settle"]
        log_return = 0.0
        if previous is not None:
            log_return = np.log(settlement / previous.at[contract, "settle"])
            level *= np.exp(log_return)
        rows.append((date, contract, settlement, level, log_return))
        previous = current
        last_contract = contract
    return pd.DataFrame(
        rows, columns=["date", "contract", "settle", "index", "log_return"]
    ).set_index("date")


def features(nr, ru):
    frame = pd.DataFrame(index=nr.index)
    for name, series in (("nr", nr), ("ru", ru)):
        log_level = np.log(series["index"])
        for lag in (1, 5, 20, 60):
            frame[f"{name}_ret_{lag}"] = log_level.diff(lag)
        frame[f"{name}_vol_20"] = series["log_return"].rolling(20).std()
    return frame


def weekly_samples(nr, feature_frame, horizon):
    dates = nr.index
    week_ends = pd.Series(dates, index=dates).groupby(dates.to_period("W-FRI")).last()
    origins = pd.DatetimeIndex(week_ends)
    due = origins + pd.Timedelta(days=horizon)
    targets = dates[dates.searchsorted(due, side="right") - 1]
    sample = feature_frame.loc[origins].copy()
    sample["due"] = due
    sample["target"] = targets
    sample["origin_index"] = nr.loc[origins, "index"].to_numpy()
    sample["actual_index"] = nr.loc[targets, "index"].to_numpy()
    sample["return"] = np.log(sample["actual_index"] / sample["origin_index"])
    return sample.loc[(due <= dates[-1]) & (targets > origins)].dropna()


def mature_training(samples, origin, window_years):
    train = samples.loc[samples["due"].le(origin)]
    if window_years:
        train = train.loc[train.index >= origin - pd.DateOffset(years=window_years)]
    return train


def model_definitions():
    def boosting():
        return HistGradientBoostingRegressor(
            max_iter=40, max_leaf_nodes=7, min_samples_leaf=15,
            learning_rate=0.05, l2_regularization=1, random_state=42,
        )

    return {
        "lag_ols": (NR_LAGS, LinearRegression),
        "ridge_nr": (NR_FEATURES, lambda: make_pipeline(StandardScaler(), Ridge(alpha=10))),
        "ridge_nr_ru": (
            NR_FEATURES + RU_FEATURES, lambda: make_pipeline(StandardScaler(), Ridge(alpha=10))
        ),
        "boost_nr": (NR_FEATURES, boosting),
        "boost_nr_ru": (NR_FEATURES + RU_FEATURES, boosting),
    }


def empirical_calibration(history, origin, prediction, level):
    residuals = [residual for due, residual in history if due <= origin][-52:]
    if len(residuals) < MIN_CALIBRATION:
        return np.nan, np.nan, np.nan, np.nan, len(residuals)
    simulated_returns = prediction + np.asarray(residuals)
    bounds = level * np.exp(np.quantile(simulated_returns, [0.10, 0.50, 0.90]))
    p_up = np.mean(simulated_returns > 0)
    return *bounds, p_up, len(residuals)


def run_horizon(samples, horizon, test_since, window_years):
    definitions = model_definitions()
    history = {name: [] for name in ["naive", *definitions]}
    records = []
    for origin, row in samples.iterrows():
        training = mature_training(samples, origin, window_years)
        if len(training) < MIN_TRAIN:
            continue
        predictions = {"naive": 0.0}
        for name, (columns, create) in definitions.items():
            model = create()
            model.fit(training[columns], training["return"])
            predictions[name] = float(model.predict(samples.loc[[origin], columns])[0])
        for name, prediction in predictions.items():
            if origin >= test_since:
                p10, p50, p90, p_up, n = empirical_calibration(
                    history[name], origin, prediction, row["origin_index"]
                )
                records.append({
                    "horizon_days": horizon, "model": name, "origin": origin,
                    "due": row["due"], "target": row["target"], "n_train": len(training),
                    "last_train_due": training["due"].max(),
                    "origin_index": row["origin_index"], "actual_index": row["actual_index"],
                    "prediction": row["origin_index"] * np.exp(prediction),
                    "p10": p10, "p50": p50, "p90": p90, "p_up": p_up, "n_calibration": n,
                })
            history[name].append((row["due"], row["return"] - prediction))
    return records


def score(predictions):
    rows = []
    for (horizon, model), group in predictions.groupby(["horizon_days", "model"]):
        error = group["prediction"] - group["actual_index"]
        actual_return = group["actual_index"] / group["origin_index"] - 1
        predicted_return = group["prediction"] / group["origin_index"] - 1
        direction = np.sign(actual_return.round(10)).eq(np.sign(predicted_return.round(10)))
        calibrated = group.dropna(subset=["p10", "p90", "p_up"])
        covered = calibrated["actual_index"].between(calibrated["p10"], calibrated["p90"])
        event = calibrated["actual_index"] > calibrated["origin_index"]
        rows.append({
            "horizon_days": horizon, "model": model, "n": len(group),
            "first_origin": group["origin"].min().date(), "last_origin": group["origin"].max().date(),
            "mae_index": error.abs().mean(), "rmse_index": np.sqrt((error ** 2).mean()),
            "mape_pct": 100 * (error.abs() / group["actual_index"]).mean(),
            "bias_index": error.mean(), "direction_pct": 100 * direction.mean(),
            "interval_n": len(calibrated), "interval_coverage_pct": 100 * covered.mean(),
            "interval_width_pct": 100 * (
                (calibrated["p90"] - calibrated["p10"]) / calibrated["origin_index"]
            ).mean(),
            "brier_up": ((calibrated["p_up"] - event.astype(float)) ** 2).mean(),
        })
    metrics = pd.DataFrame(rows)
    baseline = metrics[metrics["model"].eq("naive")].set_index("horizon_days")["mae_index"]
    metrics["mae_skill_pct"] = 100 * (1 - metrics["mae_index"] / metrics["horizon_days"].map(baseline))
    return metrics.sort_values(["horizon_days", "mae_index"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path("data/clean/exchange_contracts.csv"))
    parser.add_argument("--out", type=Path, default=Path("data/backtests/nr"))
    parser.add_argument("--test-since", type=pd.Timestamp, default=pd.Timestamp("2024-01-01"))
    parser.add_argument("--window-years", type=int, choices=(0, 3, 5), default=3)
    args = parser.parse_args()
    tape = pd.read_csv(args.input, parse_dates=["date"])
    if tape.duplicated(["date", "contract"]).any() or not tape["settle"].gt(0).all():
        raise ValueError("Invalid contract settlements or duplicate trade keys")
    nr = settlement_index(tape.loc[tape["product"].eq("nr")])
    ru = settlement_index(tape.loc[tape["product"].eq("ru")])
    if not nr.index.equals(ru.index):
        raise ValueError(f"Different exchange calendars: NR only={len(nr.index.difference(ru.index))}, "
                         f"RU only={len(ru.index.difference(nr.index))}")
    feature_frame = features(nr, ru)
    with threadpool_limits(limits=1):
        predictions = pd.DataFrame.from_records([
            record for horizon in HORIZONS
            for record in run_horizon(
                weekly_samples(nr, feature_frame, horizon), horizon, args.test_since, args.window_years
            )
        ])
    if predictions.empty:
        raise ValueError("No eligible forecast origins with mature outcomes")
    if not predictions["last_train_due"].le(predictions["origin"]).all():
        raise RuntimeError("Unmatured label in the backtest")
    if predictions.duplicated(["origin", "horizon_days", "model"]).any():
        raise RuntimeError("Duplicate forecast")
    metrics = score(predictions)
    args.out.mkdir(parents=True, exist_ok=True)
    nr.to_csv(args.out / "nr_index.csv")
    ru.to_csv(args.out / "ru_index.csv")
    predictions.to_csv(args.out / "predictions.csv", index=False)
    metrics.to_csv(args.out / "metrics.csv", index=False)
    by_year = [score(group).assign(year=year)
               for year, group in predictions.groupby(predictions["origin"].dt.year)]
    pd.concat(by_year).to_csv(args.out / "metrics_by_year.csv", index=False)
    quality = {
        "contract_rows": {str(k): int(v) for k, v in tape["product"].value_counts().items()},
        "trade_days": len(nr), "first_trade": str(nr.index[0].date()),
        "last_trade": str(nr.index[-1].date()), "calendar_gaps_gt_7_days": int(
            (nr.index.to_series().diff().dt.days > 7).sum()
        ),
        "nr_rolls": int(nr["contract"].ne(nr["contract"].shift()).sum()) - 1,
        "ru_rolls": int(ru["contract"].ne(ru["contract"].shift()).sum()) - 1,
        "test_since": str(args.test_since.date()), "window_years": args.window_years,
        "forecast_rows": len(predictions),
    }
    (args.out / "quality.json").write_text(json.dumps(quality, indent=2), encoding="utf-8")
    print(metrics[
        ["horizon_days", "model", "n", "mape_pct", "mae_skill_pct", "interval_coverage_pct", "brier_up"]
    ].round(3).to_string(index=False))


if __name__ == "__main__":
    main()
