"""Compare restrained NR forecast blends with weights frozen before 2026."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from backend.backtesting.experiment import checksum, nonoverlap


HORIZONS = (30, 60, 90)
CUTOFF = pd.Timestamp("2025-12-31")
KEYS = ["horizon_days", "origin", "due", "target"]
WEIGHTS = {
    "flat": (1., 0., 0., 0.),
    "ridge": (0., 1., 0., 0.),
    "forest": (0., 0., 1., 0.),
    "lightgbm": (0., 0., 0., 1.),
    "forest_half": (.5, 0., .5, 0.),
    "tree_mix": (0., 0., .5, .5),
    "ensemble_shrunk": (.4, .2, .2, .2),
}


def common_rows(nested, family):
    read = {"parse_dates": ["origin", "due", "target", "last_train_due"]}
    source = pd.read_csv(nested, **read)
    source = source.loc[source["series"].eq("nr") & source["target_type"].eq("index_endpoint")
                        & source["horizon_days"].isin(HORIZONS)
                        & source["family"].isin(["naive", "core", "lightgbm_core"])]
    forest = pd.read_csv(family, **read)
    forest = forest.loc[forest["algorithm"].eq("random_forest") & forest["features"].eq("core_13")
                        & forest["horizon_days"].isin(HORIZONS)]
    if any(not frame["last_train_due"].le(frame["origin"]).all() for frame in (source, forest)):
        raise ValueError("Found a fitted model with an immature training outcome")
    options = source.pivot(index=KEYS + ["origin_value", "actual", "outer_year"],
                           columns="family", values="prediction").reset_index()
    if options[["naive", "core", "lightgbm_core"]].isna().any().any():
        raise ValueError("Existing nested models use different outcomes")
    aligned = options.merge(forest[KEYS + ["prediction", "origin_index", "actual_index", "year"]],
                            on=KEYS, validate="one_to_one")
    if (len(aligned) != len(options) or len(aligned) != len(forest)
            or not np.allclose(aligned["origin_value"], aligned["origin_index"], atol=1e-10, rtol=0)
            or not np.allclose(aligned["actual"], aligned["actual_index"], atol=1e-10, rtol=0)
            or not aligned["outer_year"].eq(aligned["year"]).all()):
        raise ValueError("Forecast origins or official outcomes differ across archives")
    return aligned[KEYS + ["actual", "origin_value", "year", "naive", "core", "prediction", "lightgbm_core"]]


def evaluate(aligned):
    predictions, selected = [], {}
    for horizon, active in aligned.groupby("horizon_days"):
        values = active[["naive", "core", "prediction", "lightgbm_core"]].to_numpy()
        forecasts = {name: values @ np.array(weight) for name, weight in WEIGHTS.items()}
        eligible = active["origin"].dt.year.eq(2025) & active["due"].le(CUTOFF)
        if eligible.sum() < 20 or active.loc[active["year"].eq(2026)].empty:
            raise ValueError("Insufficient outcomes in the frozen validation or diagnostic period")
        error = {name: np.abs(points[eligible] - active.loc[eligible, "actual"]).mean()
                 for name, points in forecasts.items()}
        picked = min(error, key=error.get)
        selected[int(horizon)] = {"candidate": picked, "validation_n": int(eligible.sum()), "validation_mae": error}
        for name, points in forecasts.items():
            predictions.append(active[KEYS + ["actual", "origin_value", "year"]].assign(
                model=name, prediction=points, selected_before_2026=(name == picked)))
    rows = pd.concat(predictions, ignore_index=True)
    return rows, selected


def score(rows):
    group_keys = ["horizon_days", "year", "model"]
    error = rows["prediction"] - rows["actual"]
    data = rows.assign(abs_error=error.abs(), squared_error=error ** 2)
    result = data.groupby(group_keys).agg(n=("abs_error", "size"), mae=("abs_error", "mean"),
                                          rmse=("squared_error", "mean"))
    result = result.reset_index()
    result["rmse"] = np.sqrt(result["rmse"])
    baseline = result.loc[result["model"].eq("flat"), ["horizon_days", "year", "mae"]]
    result = result.merge(baseline.rename(columns={"mae": "flat_mae"}), on=["horizon_days", "year"])
    result["mae_gain_pct"] = 100 * (1 - result["mae"] / result["flat_mae"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nested", type=Path, default=Path("data/backtests/nr_ru_nested_20261205/predictions.csv"))
    parser.add_argument("--family", type=Path, default=Path("data/backtests/nr_multi_family_extended_20261206/predictions.csv"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    rows, selection = evaluate(common_rows(args.nested, args.family))
    holdout = rows.loc[rows["year"].eq(2026)]
    views = {"common": score(rows), "nonoverlap_2026": score(nonoverlap(holdout))}
    args.out.mkdir(parents=True, exist_ok=False)
    rows.to_csv(args.out / "predictions.csv", index=False)
    metrics = pd.concat([frame.assign(view=view) for view, frame in views.items()], ignore_index=True)
    metrics["frozen_candidate"] = [model == selection[int(h)]["candidate"]
                                   for h, model in zip(metrics["horizon_days"], metrics["model"])]
    metrics.to_csv(args.out / "metrics.csv", index=False)
    (args.out / "selection.json").write_text(json.dumps({"method": "frozen_mae_then_reused_historical_diagnostic",
        "cutoff": str(CUTOFF.date()), "keys": KEYS, "weights_order": ["flat", "ridge", "forest", "lightgbm"],
        "weights": WEIGHTS, "selection": selection, "production_changed": False,
        "source_hashes": {path.name + ":" + path.parent.name: checksum(path) for path in (args.nested, args.family)}},
        indent=2), encoding="utf-8")
    print(metrics[metrics["frozen_candidate"]].round(3).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
