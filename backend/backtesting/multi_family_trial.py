"""Compare fixed estimators trained with own-market and core-market NR features."""

import argparse
from importlib.metadata import version
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVR
from threadpoolctl import threadpool_limits

from backend.backtesting.business_run import load_run
from backend.backtesting.candidates import Candidate, regressor
from backend.backtesting.experiment import checksum
from backend.backtesting.lightgbm_explain import known_features, training_at
from backend.backtesting.multifactor import factor_groups, targets
from backend.backtesting.rolling import HORIZONS, MIN_TRAIN


LABELS = {"elasticnet": "ElasticNet", "svr": "支持向量回归 SVR", "random_forest": "随机森林",
          "xgboost": "XGBoost", "catboost": "CatBoost"}


def build_models():
    return {
        "elasticnet": regressor(Candidate("elasticnet", .15)),
        "svr": make_pipeline(StandardScaler(), SVR(kernel="rbf", C=1., epsilon=.15, gamma="scale")),
        "random_forest": regressor(Candidate("random_forest", 2)),
        "xgboost": regressor(Candidate("xgboost", 2)),
        "catboost": regressor(Candidate("catboost", 2)),
    }


def evaluate(tape, nr, ru, fx_path, history):
    matrix = known_features(tape, nr, ru, fx_path)
    groups = factor_groups("nr")
    field_groups = {"nr_only": groups["own"], "core_13": groups["core"]}
    reference = history.loc[history["series"].eq("nr") & history["target_type"].eq("index_endpoint") &
                            history["family"].eq("naive")].sort_values(["horizon_days", "origin"])
    if reference.duplicated(["horizon_days", "origin"]).any() or set(reference["horizon_days"]) != set(HORIZONS):
        raise ValueError("The archived evaluation grid is missing or has duplicate origins")
    records = []
    with threadpool_limits(limits=1):
        for horizon in HORIZONS:
            samples = targets(nr["index"], horizon).join(matrix[groups["core"]]).dropna()
            for row in reference.loc[reference["horizon_days"].eq(horizon)].itertuples():
                target = samples.loc[row.origin]
                if (target["due"] != row.due or target["target"] != row.target
                        or not np.isclose(target["actual"], row.actual, atol=1e-10, rtol=0)
                        or not np.isclose(target["origin_value"], row.origin_value, atol=1e-10, rtol=0)):
                    raise ValueError(f"Historical target disagrees at {row.origin:%Y-%m-%d}, {horizon} days")
                train = training_at(samples, row.origin)
                if len(train) < MIN_TRAIN or train["due"].max() > row.origin:
                    raise ValueError(f"Insufficient mature labels at {row.origin:%Y-%m-%d}, {horizon} days")
                meta = {"horizon_days": horizon, "year": int(row.outer_year), "origin": row.origin,
                        "due": row.due, "target": row.target, "origin_index": row.origin_value,
                        "actual_index": row.actual, "n_train": len(train), "train_first": train.index.min(),
                        "train_last": train.index.max(), "last_train_due": train["due"].max()}
                records.append(dict(meta, algorithm="naive", features="none", prediction=row.origin_value))
                for name, fields in field_groups.items():
                    current = matrix.loc[[row.origin], fields]
                    for algorithm, estimator in build_models().items():
                        estimator.fit(train[fields], 100 * train["return"])
                        estimate = row.origin_value * np.exp(float(estimator.predict(current)[0]) / 100)
                        if not np.isfinite(estimate) or estimate <= 0:
                            raise ValueError(f"Invalid forecast for {algorithm}, {row.origin:%Y-%m-%d}")
                        records.append(dict(meta, algorithm=algorithm, features=name, prediction=estimate))
            print(f"{horizon} days: {int(reference['horizon_days'].eq(horizon).sum())} common origins", flush=True)
    return pd.DataFrame(records), field_groups


def sign_class(ratio):
    return np.select([ratio > 1.01, ratio < 0.99], [1, -1], default=0)


def statistics(records):
    error = records["prediction"] - records["actual_index"]
    direction = (sign_class(records["prediction"] / records["origin_index"]) ==
                 sign_class(records["actual_index"] / records["origin_index"]))
    mark = records.assign(abs_error=error.abs(), sq_error=error ** 2,
                          abs_pct=error.abs() / records["actual_index"] * 100, hit=direction * 100)
    keys = ["horizon_days", "year"]
    summary = mark.groupby([*keys, "algorithm", "features"], as_index=False).agg(
        n=("actual_index", "size"), mae=("abs_error", "mean"), rmse=("sq_error", "mean"),
        mape_pct=("abs_pct", "mean"), direction_pct=("hit", "mean"))
    summary["rmse"] = np.sqrt(summary["rmse"])
    baseline = summary.loc[summary["algorithm"].eq("naive"), [*keys, "mae"]].rename(
        columns={"mae": "naive_mae"})
    own = summary.loc[summary["features"].eq("nr_only"), [*keys, "algorithm", "mae"]].rename(
        columns={"mae": "nr_only_mae"})
    summary = summary.merge(baseline, on=keys, validate="many_to_one")
    summary = summary.merge(own, on=[*keys, "algorithm"], how="left", validate="many_to_one")
    summary["mae_gain_pct"] = 100 * (1 - summary["mae"] / summary["naive_mae"])
    summary["mae_vs_nr_only_pct"] = 100 * (1 - summary["mae"] / summary["nr_only_mae"])
    return summary


def draw_curves(records, output):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from backend.backtesting.visuals import save, style

    plt.rcParams.update({"font.family": ["Microsoft YaHei", "SimHei", "DejaVu Sans"],
                        "axes.unicode_minus": False, "svg.fonttype": "path"})
    for horizon, choice in records.groupby("horizon_days"):
        naive = choice.loc[choice["algorithm"].eq("naive")].sort_values("due")
        for algorithm, label in LABELS.items():
            fig, ax = plt.subplots(figsize=(10.2, 4.5), layout="constrained")
            ax.plot(naive["due"], naive["actual_index"], color="#24384f", linewidth=1.9, label="实际指数")
            ax.plot(naive["due"], naive["prediction"], color="#8697a5", linewidth=1, linestyle=":", label="Naive")
            estimates = choice.loc[choice["algorithm"].eq(algorithm)]
            for variant, color, caption in (("nr_only", "#b46d26", "NR 历史 5 列"),
                                            ("core_13", "#177c6e", "核心市场 13 列")):
                line = estimates.loc[estimates["features"].eq(variant)].sort_values("due")
                ax.plot(line["due"], line["prediction"], color=color, linewidth=1.15, linestyle="--", label=caption)
            ax.set(title=f"NR 到期指数｜{label}｜{horizon} 天已观察历史回放",
                   xlabel="自然日到期", ylabel="指数点")
            ax.legend(ncol=4, fontsize=8)
            style(ax)
            save(fig, output / f"{algorithm}_h{horizon}")
            plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = {
        "run": "data/backtests/nr_20261203", "input": "data/clean/exchange_contracts_20261203.csv",
        "fx": "data/clean/factors_20261203/usd_cny.csv",
        "archive": "data/backtests/nr_ru_nested_20261205/predictions.csv",
        "out": "data/backtests/nr_multi_family_extended_20261206",
    }
    for name, default in defaults.items():
        parser.add_argument(f"--{name}", type=Path, default=Path(default))
    args = parser.parse_args()
    if args.out.exists():
        raise FileExistsError(args.out)
    _, tape, nr, ru, _, _ = load_run(args.run, args.input, args.fx)
    archived = pd.read_csv(args.archive, parse_dates=["origin", "due", "target"])
    predictions, groups = evaluate(tape, nr, ru, args.fx, archived)
    metrics = statistics(predictions)
    args.out.mkdir(parents=True, exist_ok=False)
    predictions.to_csv(args.out / "predictions.csv", index=False)
    metrics.to_csv(args.out / "metrics.csv", index=False)
    params = {name: {step: item.get_params() for step, item in estimator.steps}
              if hasattr(estimator, "steps") else estimator.get_params()
              for name, estimator in build_models().items()}
    params["xgboost"]["missing"] = "NaN"
    manifest = {
        "status": "observed_2025_2026_historical_diagnostics", "series": "nr", "target": "index_endpoint",
        "horizons": HORIZONS, "target_transform": "100*log(actual_index/origin_index)", "training_years": 3,
        "minimum_training_rows": MIN_TRAIN, "features": groups,
        "fixed_parameters": params,
        "fx_timing": "ECB available_date; conservative next Beijing calendar day, vintage not point-in-time verified",
        "direction": "up > 1%; down < -1%; otherwise flat; prediction and outcome use same thresholds",
        "sha256": {name: checksum(path) for name, path in {"tape": args.input, "fx": args.fx,
                                                          "archive": args.archive}.items()},
        "packages": {name: version(name) for name in ("scikit-learn", "xgboost-cpu", "catboost")},
    }
    (args.out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, allow_nan=False, indent=2),
                                            encoding="utf-8")
    draw_curves(predictions, args.out)
    print(f"{len(predictions)} predictions, {len(metrics)} metrics, {len(HORIZONS) * len(LABELS)} charts", flush=True)


if __name__ == "__main__":
    main()
