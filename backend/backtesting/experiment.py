"""Tune NR index forecasts on validation origins and evaluate a locked slate."""

import argparse
from hashlib import file_digest
from importlib.metadata import version
import json
from pathlib import Path

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from backend.backtesting.candidates import direct_prediction, path_predictions, registry, weekly_history
from backend.backtesting.rolling import HORIZONS, MIN_TRAIN, features, mature_training, settlement_index, weekly_samples


def checksum(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def available_fx(quotes, dates):
    quotes = quotes.dropna(subset=["value"]).sort_values("available_date")
    if (quotes["available_date"].isna().any() or quotes["available_date"].duplicated().any()
            or (quotes["available_date"] <= quotes["observation_date"]).any()
            or not quotes["value"].gt(0).all()):
        raise ValueError("Invalid dated ECB FX observations")
    joined = pd.merge_asof(pd.DataFrame({"origin": dates}), quotes,
                           left_on="origin", right_on="available_date", direction="backward")
    rate = pd.Series(joined["value"].to_numpy(), index=dates)
    age = pd.Series((joined["origin"] - joined["observation_date"]).dt.days.to_numpy(), index=dates)
    if rate.isna().any() or age.gt(10).any():
        raise ValueError("ECB FX unavailable or stale at a market origin")
    return rate, age


def fit_origin(nr, fx, frame, samples, origin, bundles, window_years, definitions):
    log_price, exchange = weekly_history(nr, fx, origin, window_years)
    scale = float(np.abs(np.diff(np.exp(log_price))).mean())
    path_cache = {}
    forecasts = []
    for horizon, keys in bundles.items():
        training = mature_training(samples[horizon], origin, window_years)
        if len(training) < MIN_TRAIN:
            raise ValueError(f"{origin.date()} lacks {MIN_TRAIN} mature labels for {horizon} days")
        for key in keys:
            candidate = definitions[key]
            if candidate.direct:
                result = direct_prediction(candidate, training, frame.loc[[origin]])
                count, last_due = len(training), training["due"].max()
            else:
                if key not in path_cache:
                    path_cache[key] = path_predictions(candidate, log_price, exchange)
                path, fit_ms, inference_ms, converged = path_cache[key]
                result = path[horizon], fit_ms, inference_ms, converged
                count, last_due = len(log_price), origin
            change, fit_ms, inference_ms, converged = result
            prediction = nr.at[origin, "index"] * np.exp(change)
            if not np.isfinite(prediction) or prediction <= 0:
                raise ValueError(f"Invalid forecast for {key} at {origin}")
            forecasts.append({"origin": origin, "due": origin + pd.Timedelta(days=horizon),
                              "horizon_days": horizon, "model": key, "family": candidate.family,
                              "prediction": prediction, "origin_index": nr.at[origin, "index"],
                              "fit_ms": fit_ms, "predict_ms": inference_ms, "converged": converged,
                              "n_train": count, "last_train_available": last_due, "mase_scale": scale})
    return forecasts


def evaluate(nr, fx, frame, samples, phase_dates, slates, window_years, definitions, phase):
    records = []
    for number, origin in enumerate(sorted(set.union(*phase_dates.values())), start=1):
        bundles = {h: slates[h] for h in HORIZONS if origin in phase_dates[h]}
        for row in fit_origin(nr, fx, frame, samples, origin, bundles, window_years, definitions):
            match = samples[row["horizon_days"]].loc[origin]
            volatility = frame.loc[:origin, "nr_vol_20"].tail(252).median()
            regime = "high_vol" if frame.at[origin, "nr_vol_20"] > volatility else "low_vol"
            records.append(dict(row, split=phase, target=match["target"],
                                actual_index=match["actual_index"], regime=regime))
        if number % 20 == 0:
            print(f"{phase}: {number} origins through {origin.date()}", flush=True)
    data = pd.DataFrame(records)
    keys = ["horizon_days", "origin", "model"]
    if (data.empty or data.duplicated(keys).any()
            or not data["last_train_available"].le(data["origin"]).all()
            or not data["target"].le(data["due"]).all()):
        raise RuntimeError(f"Invalid {phase} predictions")
    if not data.groupby(["horizon_days", "model"])["origin"].apply(
        lambda dates: set(dates) == phase_dates[dates.name[0]]
    ).all():
        raise RuntimeError(f"Unequal {phase} forecast origins")
    return data


def metrics(data):
    rows = []
    for (horizon, key), group in data.groupby(["horizon_days", "model"]):
        errors = group["prediction"] - group["actual_index"]
        actual = np.sign((group["actual_index"] / group["origin_index"] - 1).round(10))
        predicted = np.sign((group["prediction"] / group["origin_index"] - 1).round(10))
        correct = actual.eq(predicted)
        rows.append({"horizon_days": horizon, "model": key, "family": group["family"].iat[0],
                     "n": len(group), "mae_index": errors.abs().mean(),
                     "rmse_index": np.sqrt((errors ** 2).mean()),
                     "mape_pct": 100 * (errors.abs() / group["actual_index"]).mean(),
                     "mase": (errors.abs() / group["mase_scale"].replace(0, np.nan)).mean(),
                     "direction_pct": 100 * correct.mean(),
                     "balanced_accuracy_pct": 100 * correct.groupby(actual).mean().mean(),
                     "fit_ms_mean": group["fit_ms"].mean(),
                     "predict_ms_mean": group["predict_ms"].mean(),
                     "convergence_pct": 100 * group["converged"].mean()})
    result = pd.DataFrame(rows)
    naive = result.loc[result["model"].eq("naive")].set_index("horizon_days")["mae_index"]
    result["mae_skill_pct"] = 100 * (1 - result["mae_index"] /
                                     result["horizon_days"].map(naive).replace(0, np.nan))
    return result.sort_values(["horizon_days", "mae_index", "model"])


def selection(validation_metrics):
    ordered = validation_metrics.assign(qualified=validation_metrics["convergence_pct"].ge(95))
    ordered = ordered.sort_values(["horizon_days", "qualified", "mae_index", "model"],
                                  ascending=[True, False, True, True])
    accepted = ordered.loc[ordered["qualified"]]
    families = ordered.drop_duplicates(["horizon_days", "family"])
    champions = accepted.drop_duplicates("horizon_days").set_index("horizon_days")["model"].to_dict()
    slate = families.groupby("horizon_days")["model"].apply(list).to_dict()
    return champions, slate


def calibrate(rows, history):
    history = history.assign(residual=np.log(history["actual_index"] / history["prediction"]))
    by_model = dict(tuple(history.sort_values("origin").groupby(["horizon_days", "model"])))
    results = []
    for row in rows:
        key = row["horizon_days"], row["model"]
        known = by_model[key]
        known = known.loc[known["due"].le(row["origin"]), "residual"].tail(52)
        extra = {"n_calibration": len(known)}
        if len(known) >= 26:
            simulated = row["prediction"] * np.exp(known.to_numpy())
            p10, p50, p90 = np.quantile(simulated, [0.10, 0.50, 0.90])
            returns = simulated / row["origin_index"] - 1
            extra.update(p10=p10, p50=p50, p90=p90, p_up=(returns > 0.01).mean(),
                         p_down=(returns < -0.01).mean(), p_flat=(np.abs(returns) <= 0.01).mean())
        results.append(dict(row, **extra))
    return pd.DataFrame(results)


def nonoverlap(data):
    # Keep the same non-overlapping origins for each model in a horizon.
    selected = {}
    for horizon, group in data.groupby("horizon_days"):
        pairs = group[["origin", "due"]].drop_duplicates().sort_values("origin")
        next_available = pairs["origin"].iat[0]
        origins = []
        for pair in pairs.itertuples(index=False):
            if pair.origin >= next_available:
                origins.append(pair.origin)
                next_available = pair.due
        selected[horizon] = group[group["origin"].isin(origins)]
    return pd.concat(selected.values(), ignore_index=True)


def interval_metrics(test_with_intervals):
    intervals = test_with_intervals.dropna(subset=["p10", "p90"]).copy()
    intervals["covered"] = intervals["actual_index"].between(intervals["p10"], intervals["p90"])
    intervals["width_pct"] = 100 * (intervals["p90"] - intervals["p10"]) / intervals["origin_index"]
    change = intervals["actual_index"] / intervals["origin_index"] - 1
    for column, actual in (("up", change > 0.01), ("down", change < -0.01),
                           ("flat", change.abs() <= 0.01)):
        intervals[f"brier_{column}"] = (intervals[f"p_{column}"] - actual) ** 2
    for name, quantile in (("p10", .1), ("p50", .5), ("p90", .9)):
        error = intervals["actual_index"] - intervals[name]
        intervals[f"pinball_{name}"] = np.maximum(quantile * error, (quantile - 1) * error)
    aggregation = {name: (name, "mean") for name in intervals.columns
                   if name.startswith(("pinball_", "brier_"))}
    return intervals.groupby(["horizon_days", "model"]).agg(
        n=("covered", "size"), coverage=("covered", "mean"), width_pct=("width_pct", "mean"),
        **aggregation)


def locked_results(champions, validation_metrics, test_metrics):
    records = []
    for h, candidate in champions.items():
        valid = validation_metrics.set_index(["horizon_days", "model"]).loc[(h, candidate)]
        held = test_metrics.set_index(["horizon_days", "model"]).loc[(h, candidate)]
        naive = test_metrics.set_index(["horizon_days", "model"]).loc[(h, "naive")]
        chosen = candidate if (held["n"] >= 26 and held["mae_index"] < naive["mae_index"]
                               and held["convergence_pct"] >= 95) else "naive"
        records.append({"horizon_days": h, "validation_candidate": candidate,
                        "validation_mae": valid["mae_index"], "validation_skill_pct": valid["mae_skill_pct"],
                        "test_n": held["n"], "test_mae": held["mae_index"], "naive_test_mae": naive["mae_index"],
                        "test_skill_pct": held["mae_skill_pct"], "candidate_test_mape_pct": held["mape_pct"],
                        "candidate_test_direction_pct": held["direction_pct"], "forecast_model": chosen})
    return pd.DataFrame(records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--fx", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--valid-since", type=pd.Timestamp, default=pd.Timestamp("2024-01-01"))
    parser.add_argument("--test-since", type=pd.Timestamp, default=pd.Timestamp("2026-01-01"))
    parser.add_argument("--window-years", type=int, choices=(0, 3, 5), default=3)
    parser.add_argument("--families", nargs="+", help="Optional reduced experiment registry.")
    args = parser.parse_args()
    if args.test_since <= args.valid_since:
        parser.error("Test must start after validation")
    definitions = registry()
    if args.families:
        requested = {"naive", *args.families}
        if requested - {c.family for c in definitions.values()}:
            parser.error("Unknown candidate family")
        definitions = {k: c for k, c in definitions.items() if c.family in requested}
    tape = pd.read_csv(args.input, parse_dates=["date"])
    if tape.duplicated(["date", "contract"]).any() or not tape["settle"].gt(0).all():
        raise ValueError("Invalid input settlements")
    nr, ru = (settlement_index(tape.loc[tape["product"].eq(p)]) for p in ("nr", "ru"))
    if not nr.index.equals(ru.index):
        raise ValueError("NR and RU trading calendars differ")
    quotes = pd.read_csv(args.fx, parse_dates=["observation_date", "available_date"])
    fx, age = available_fx(quotes, nr.index)
    frame = features(nr, ru)
    frame["fx_ret_5"] = np.log(fx).diff(5)
    frame["fx_ret_20"] = np.log(fx).diff(20)
    frame["fx_age_days"] = age
    samples = {h: weekly_samples(nr, frame, h) for h in HORIZONS}
    valid = {h: set(d.index[(d.index >= args.valid_since) & (d["due"] < args.test_since)])
             for h, d in samples.items()}
    test = {h: set(d.index[d.index >= args.test_since]) for h, d in samples.items()}
    if not all(valid.values()) or not all(test.values()):
        raise ValueError("Validation and test require mature targets at every horizon")
    args.out.mkdir(parents=True, exist_ok=True)
    config = {"input": str(args.input), "tape_sha256": checksum(args.input), "fx": str(args.fx),
              "fx_sha256": checksum(args.fx), "tape_manifest_sha256": checksum(args.input.with_suffix(".sources.json")),
              "fx_manifest_sha256": checksum(args.fx.with_suffix(".source.json")),
              "window_years": args.window_years, "last_settlement": str(nr.index[-1].date()),
              "valid_since": str(args.valid_since.date()), "test_since": str(args.test_since.date()),
              "horizons_days": HORIZONS, "seed": 42,
              "packages": {name: version(name) for name in
                           ("numpy", "pandas", "scikit-learn", "statsmodels", "lightgbm", "xgboost-cpu")},
              "candidates": {key: vars(candidate) for key, candidate in definitions.items()}}
    if any(c.family == "catboost" for c in definitions.values()):
        config["packages"]["catboost"] = version("catboost")
    (args.out / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    with threadpool_limits(limits=1):
        vp = evaluate(nr, fx, frame, samples, valid, dict.fromkeys(HORIZONS, list(definitions)),
                      args.window_years, definitions, "validation")
        vm = metrics(vp)
        champions, slate = selection(vm)
        vp.to_csv(args.out / "validation_predictions.csv", index=False)
        vm.to_csv(args.out / "validation_metrics.csv", index=False)
        (args.out / "validation_selection.json").write_text(
            json.dumps({"champions": champions, "tested": slate}, indent=2), encoding="utf-8")
        tp = evaluate(nr, fx, frame, samples, test, slate, args.window_years, definitions, "test")
        tm = metrics(tp)
        results = locked_results(champions, vm, tm)
        deployed = {row.horizon_days: list(dict.fromkeys([row.forecast_model, "naive"]))
                    for row in results.itertuples()}
        future = fit_origin(nr, fx, frame, samples, nr.index[-1], deployed, args.window_years, definitions)
    history = pd.concat([vp, tp], ignore_index=True)
    test_with_intervals = calibrate(tp.to_dict("records"), history)
    test_with_intervals.to_csv(args.out / "test_predictions.csv", index=False)
    future_with_intervals = calibrate(future, history)
    future_with_intervals.merge(results[["horizon_days", "forecast_model"]], on="horizon_days").assign(
        operational=lambda data: data["model"].eq(data["forecast_model"]),
        series_id="INE_NR_SETTLEMENT_RETURN_INDEX",
    ).to_csv(args.out / "latest_forecasts.csv", index=False)
    tm.to_csv(args.out / "test_metrics.csv", index=False)
    results.to_csv(args.out / "model_selection.csv", index=False)
    pd.concat([metrics(group).assign(regime=regime) for regime, group in tp.groupby("regime")]).to_csv(
        args.out / "test_metrics_by_regime.csv", index=False)
    nr.to_csv(args.out / "nr_index.csv")
    frame.assign(origin_index=nr["index"]).to_csv(args.out / "features.csv", index_label="settlement_date")
    metrics(nonoverlap(tp)).to_csv(args.out / "test_metrics_nonoverlap.csv", index=False)
    interval_metrics(test_with_intervals).to_csv(args.out / "test_intervals.csv")
    print(results.round(4).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
