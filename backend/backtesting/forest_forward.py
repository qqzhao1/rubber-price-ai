"""Compare 90-day NR candidates on frozen origins and optionally issue the forest."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from lightgbm import LGBMRegressor
import numpy as np
import pandas as pd
from sklearn.metrics import precision_recall_fscore_support
from threadpoolctl import threadpool_limits

from backend.backtesting import ledger
from backend.backtesting.business_run import load_run
from backend.backtesting.candidates import Candidate, regressor, weekly_history
from backend.backtesting.experiment import checksum, nonoverlap
from backend.backtesting.lightgbm_explain import PARAMETERS, distribution, fit_model, known_features
from backend.backtesting.multifactor import factor_groups, targets
from backend.backtesting.risk import adaptive_intervals
from backend.backtesting.rolling import MIN_TRAIN, settlement_index
from backend.backtesting.visuals import save, style


HORIZON = 90
FOREST = "random-forest-core:2"
BOOSTED = "lightgbm-core:3"
VERSION = "nr-random-forest-core-v1"
QUANTILES = (("p10", .1), ("p50", .5), ("p90", .9))
POINT_MODELS = ("naive", BOOSTED, FOREST, "forest_weekly_5y", "forest_daily_3y")


def fit_forest(train, fields, current):
    estimator = regressor(Candidate("random_forest", 2))
    estimator.fit(train[fields], 100 * train["return"])
    return float(estimator.predict(current)[0])


def daily_targets(series):
    dates = series.index
    due = dates + pd.Timedelta(days=HORIZON)
    eligible = due <= dates[-1]
    target = dates[dates.searchsorted(due[eligible], side="right") - 1]
    origin = dates[eligible]
    initial, final = series.loc[origin].to_numpy(), series.loc[target].to_numpy()
    return pd.DataFrame({"due": due[eligible], "target": target, "origin_value": initial, "actual": final,
                         "return": np.log(final / initial)}, index=origin)


def training(samples, origin, years):
    return samples.loc[samples["due"].le(origin) & samples.index.to_series().ge(origin - pd.DateOffset(years=years))]


def choose_expected(rf_path, nested_path):
    dates = ["origin", "due", "target"]
    rf = pd.read_csv(rf_path, parse_dates=dates + ["last_train_due"])
    nested = pd.read_csv(nested_path, parse_dates=dates + ["last_train_due"], dtype={"config": str})
    rf = rf.loc[rf["horizon_days"].eq(HORIZON) & rf["algorithm"].eq("random_forest") & rf["features"].eq("core_13")]
    fixed = nested.loc[nested["horizon_days"].eq(HORIZON) & nested["series"].eq("nr") &
                       nested["target_type"].eq("index_endpoint") & nested["family"].eq("lightgbm_core")]
    if set(fixed["config"]) != {"3"}:
        raise ValueError("Archived yearly LightGBM did not use three leaves")
    raw = rf.merge(fixed, on=dates, validate="one_to_one", suffixes=("_rf", "_gbm"))
    if len(raw) != len(rf) or len(raw) != len(fixed) or raw.empty:
        raise ValueError("The archived 90-day evaluation horizons disagree")
    if (not np.allclose(raw["actual_index"], raw["actual"], rtol=0, atol=1e-10)
            or not np.allclose(raw["origin_index"], raw["origin_value"], rtol=0, atol=1e-10)):
        raise ValueError("The archived targets do not agree")
    return raw.sort_values("origin")


def history_meta(sample):
    nonoverlapping = nonoverlap(sample.reset_index(names="origin").assign(horizon_days=HORIZON))
    return {"training_n": len(sample), "nonoverlap_training_n": len(nonoverlapping),
            "train_first": sample.index[0], "train_last": sample.index[-1], "last_train_due": sample["due"].max()}


def replay(origin_grid, nr, matrix, fields):
    raw_weekly = targets(nr["index"], HORIZON)
    weekly = raw_weekly.join(matrix[fields]).dropna()
    daily = daily_targets(nr["index"]).join(matrix[fields]).dropna()
    forecast_rows, quantile_rows = [], []
    unused_fx = pd.Series(1., index=nr.index)
    with threadpool_limits(limits=1):
        for row in origin_grid.itertuples(index=False):
            train = training(weekly, row.origin, 3)
            latest = matrix.loc[[row.origin], fields]
            level = row.origin_value
            if len(train) < MIN_TRAIN or train["due"].max() > row.origin:
                raise ValueError("Unusable common training labels")
            if len(train) != row.n_train or train["due"].max() != row.last_train_due_rf:
                raise ValueError(f"Forest training does not reproduce the original archive at {row.origin:%Y-%m-%d}")
            current = weekly.loc[row.origin]
            if current["target"] != row.target or current["due"] != row.due or not np.isclose(current["actual"], row.actual):
                raise ValueError("Point target was not recreated")
            log_price, _ = weekly_history(nr, unused_fx, row.origin, 3)
            scale = np.abs(np.diff(np.exp(log_price))).mean()
            meta = dict(horizon_days=HORIZON, origin=row.origin, due=row.due, target=row.target,
                        actual=row.actual, origin_value=level, year=row.outer_year, mase_scale=scale)
            fit_date = history_meta(train)
            forecast_rows.append(dict(meta, model="naive", prediction=level))
            rf = level * np.exp(fit_forest(train, fields, latest) / 100)
            gbm = level * np.exp(fit_model(train, fields).booster_.predict(latest, num_threads=1)[0] / 100)
            if not np.isclose(rf, row.prediction_rf, rtol=0, atol=1e-10):
                raise ValueError("Forest prediction differs from archived output")
            forecast_rows.extend([dict(meta, model=FOREST, prediction=rf, **fit_date),
                                  dict(meta, model=BOOSTED, prediction=gbm, archive=row.prediction_gbm, **fit_date)])
            for name, sample in (("forest_weekly_5y", training(weekly, row.origin, 5)),
                                 ("forest_daily_3y", training(daily, row.origin, 3))):
                pred = level * np.exp(fit_forest(sample, fields, latest) / 100)
                forecast_rows.append(dict(meta, model=name, prediction=pred, **history_meta(sample)))
            quantile_rows.append(direct_quantiles(meta, train, fields, latest))
    return pd.DataFrame(forecast_rows), pd.DataFrame(quantile_rows), weekly, daily


def direct_quantiles(meta, train, fields, current):
    levels = []
    for _, alpha in QUANTILES:
        model = LGBMRegressor(**PARAMETERS, objective="quantile", alpha=alpha)
        model.fit(train[fields], train["return"] * 100)
        levels.append(meta["origin_value"] * np.exp(model.booster_.predict(current, num_threads=1)[0] / 100))
    return dict(meta, model=BOOSTED, method="direct_quantile", crossings=int(np.any(np.diff(levels) < 0)),
                **dict(zip((name for name, _ in QUANTILES), sorted(levels))))


def classification(ratio):
    return np.select([ratio > 1.01, ratio < .99], [1, -1], default=0)


def point_metrics(replayed, view):
    metrics = []
    for (year, model), group in replayed.groupby(["year", "model"]):
        a = classification(group["actual"] / group["origin_value"])
        p = classification(group["prediction"] / group["origin_value"])
        _, recall, f1, support = precision_recall_fscore_support(a, p, labels=[-1, 0, 1], zero_division=0)
        error = group["prediction"] - group["actual"]
        log_error = 100 * np.log(group["actual"] / group["prediction"])
        train_count = group["training_n"].dropna()
        nonoverlap_count = group["nonoverlap_training_n"].dropna()
        metrics.append({"year": year, "model": model, "view": view, "n": len(group),
                        "mae": error.abs().mean(), "rmse": np.sqrt((error ** 2).mean()),
                        "mape_pct": 100 * (error.abs() / group["actual"]).mean(),
                        "mase": (error.abs() / group["mase_scale"]).mean(),
                        "direction_pct": 100 * (a == p).mean(),
                        "balanced_accuracy_pct": 100 * recall[support > 0].mean(),
                        "macro_f1": f1[support > 0].mean(), "up_actual_n": support[-1],
                        "up_recall_pct": 100 * recall[-1] if support[-1] else None,
                        "up_miss_pct": 100 * (1 - recall[-1]) if support[-1] else None,
                        "bias_index": error.mean(), "median_log_residual_pct": log_error.median(),
                        "log_residual_sd_pct": log_error.std(ddof=0),
                        "median_training_n": train_count.median() if len(train_count) else None,
                        "median_nonoverlap_train_n": nonoverlap_count.median() if len(nonoverlap_count) else None})
    stat = pd.DataFrame(metrics)
    baseline = stat.loc[stat["model"].eq("naive")].set_index("year")["mae"]
    stat["over_naive_pct"] = 100 * (1 - stat["mae"] / stat["year"].map(baseline))
    return stat


def empirical_and_adaptive(points, future, vol):
    columns = ["horizon_days", "model", "origin", "due", "origin_value", "prediction"]
    adaptive = adaptive_intervals(points[columns + ["actual"]].rename(columns={"actual": "actual_index"}),
                                  future[columns], vol)
    rows = []
    for name, raw in pd.concat([points, future], ignore_index=True).groupby("model", sort=False):
        past = raw.dropna(subset=["actual"])
        for row in raw.to_dict("records"):
            residual = distribution(past, row["origin"], row["prediction"], row["origin_value"])
            if not residual:
                continue
            risk = adaptive.loc[adaptive["model"].eq(name) & adaptive["origin"].eq(row["origin"])].iloc[0]
            rows.append(dict(row, method="empirical", **residual, risk_lo=risk["risk_lo"], risk_hi=risk["risk_hi"]))
    return pd.DataFrame(rows)


def probability_metrics(empirical, direct):
    eligible = empirical.dropna(subset=["actual"])
    same = eligible.loc[eligible["model"].eq(BOOSTED), ["origin"]]
    direct = direct.merge(same, on="origin", validate="one_to_one")
    adaptive = eligible.assign(method="adaptive", p10=eligible["risk_lo"], p90=eligible["risk_hi"])
    rows = pd.concat([eligible, direct, adaptive], ignore_index=True).dropna(subset=["p10", "p90"])
    stats = []
    for (year, name, method), group in rows.groupby(["year", "model", "method"]):
        y, lower, upper = group["actual"], group["p10"], group["p90"]
        width = upper - lower
        probs = group[["p_down", "p_flat", "p_up"]].to_numpy(dtype=float)
        truth = np.eye(3)[classification(y / group["origin_value"]) + 1]
        average_brier = np.mean((probs - truth) ** 2) if method != "direct_quantile" else None
        pinball = {}
        for level, alpha in QUANTILES:
            if method == "adaptive" and level == "p50":
                continue
            error = y - group[level]
            pinball[level] = np.maximum(alpha * error, (alpha - 1) * error).mean()
        stats.append(dict(year=year, model=name, method=method, n=len(group),
                          mean_width=width.mean(), coverage_pct=100 * y.between(lower, upper).mean(),
                          interval_score=(width + 10 * ((lower - y).clip(lower=0) + (y - upper).clip(lower=0))).mean(),
                          brier_multiclass=average_brier,
                          brier_up=np.mean((probs[:, -1] - truth[:, -1]) ** 2) if average_brier is not None else None,
                          quantile_crossed_n=group["crossings"].sum() if method == "direct_quantile" else None,
                          **{f"pinball_{k}": v for k, v in pinball.items()}))
    return rows, pd.DataFrame(stats)


def issue(frame, db, export, data_version):
    if not db.is_file() or not export.is_file():
        raise FileNotFoundError("Issue requires the existing local SQLite ledger and CSV")
    now = datetime.now(timezone.utc)
    with sqlite3.connect(db, timeout=15) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        before = ledger.preview(connection)
        written = ledger.record(connection, frame, VERSION, data_version, now)
        after = ledger.preview(connection)
        mask = after["version"].eq(VERSION)
        key = mask & after["origin"].eq(frame["origin"].iat[0].date().isoformat())
        if key.sum() != 1 or not np.isclose(after.loc[key, "prediction"].iat[0], frame["prediction"].iat[0]):
            raise ValueError("New forecast differs from recorded payload")
        original = before.loc[~before["version"].eq(VERSION)].reset_index(drop=True)
        preserved = after.loc[~mask].reset_index(drop=True)
        pd.testing.assert_frame_equal(original, preserved)
        with NamedTemporaryFile("w", encoding="utf-8", newline="", suffix=".tmp",
                                dir=export.parent, delete=False) as temp:
            after.to_csv(temp, index=False)
            temporary = Path(temp.name)
        temporary.replace(export)
        return after.loc[key].iloc[0], written, len(after)


def charts(points, empirical, future, anchor, out):
    import matplotlib.pyplot as plt

    plt.rcParams.update({"font.family": ["Microsoft YaHei", "DejaVu Sans"], "svg.fonttype": "path",
                         "axes.unicode_minus": False})
    palette = {"naive": "#788798", BOOSTED: "#087d77", FOREST: "#936222"}
    focus = points[points["model"].isin(palette)]
    fig, (ax, err) = plt.subplots(2, 1, sharex=True, figsize=(10.5, 6), layout="constrained")
    observed = focus[focus["model"].eq("naive")].sort_values("due")
    ax.plot(observed["due"], observed["actual"], color="#26384b", label="实际指数")
    for model, tracked in focus.groupby("model"):
        tracked = tracked.sort_values("due")
        ax.plot(tracked["due"], tracked["prediction"], "--", color=palette[model], label=model)
        err.plot(tracked["due"], tracked["prediction"] - tracked["actual"], color=palette[model], label=model)
        fig_model, panels = plt.subplots(3, 1, sharex=True, figsize=(10.4, 7.5), layout="constrained")
        panels[0].plot(tracked["due"], tracked["actual"], label="实际指数")
        panels[0].plot(tracked["due"], tracked["prediction"], "--", label="滚动历史回放")
        panels[0].legend()
        panels[1].plot(tracked["due"], tracked["prediction"] - tracked["actual"], color=palette[model])
        panels[1].set_ylabel("误差（指数点）")
        band = empirical.loc[empirical["model"].eq(model)].dropna(subset=["actual"]).sort_values("due")
        if not band.empty:
            panels[2].plot(band["due"], band["actual"], color="#26384b", label="实际指数")
            panels[2].fill_between(band["due"], band["p10"], band["p90"], color=palette[model], alpha=.2,
                                   label="历史经验区间 P10–P90")
            panels[2].legend()
        panels[2].set_xlabel("自然日到期")
        for panel in panels:
            style(panel)
        fig_model.suptitle(f"NR 90 天历史回放 | {model}")
        save(fig_model, out / f"replay_{model.replace(':', '_')}")
    ax.legend(ncol=2)
    ax.set_title("NR 90 天 | 2025 / 2026 同起点历史回放")
    err.axhline(0, color="#7a8b99", linewidth=.6)
    err.set(xlabel="自然日到期", ylabel="误差（指数点）")
    style(ax)
    style(err)
    save(fig, out / "comparison")
    scale = anchor / future["origin_value"].iat[0]
    fig, ax = plt.subplots(figsize=(8.8, 4.6), layout="constrained")
    ax.scatter(future["origin"].iloc[0], anchor, color="#26384b", label="起点 NR 结算")
    for row in future.itertuples():
        point = row.prediction * scale
        ax.scatter(row.due, point, color=palette[row.model], label=row.model)
        ax.vlines(row.due, row.p10 * scale, row.p90 * scale, color=palette[row.model], alpha=.42, linewidth=4)
        fig_single, single = plt.subplots(figsize=(8.8, 4), layout="constrained")
        single.scatter(row.origin, anchor, color="#26384b", label="起点 NR 结算")
        single.scatter(row.due, point, color=palette[row.model], label="90 天点估计")
        single.vlines(row.due, row.p10 * scale, row.p90 * scale, color=palette[row.model], alpha=.42,
                      linewidth=5, label="P10–P90")
        single.set(xlabel="日期", ylabel="元/吨", title=f"NR 90 天 | {row.model} | 单一到期节点")
        single.legend()
        style(single)
        save(fig_single, out / f"future_{row.model.replace(':', '_')}")
    ax.set(xlabel="日期", ylabel="元/吨", title="NR 90 天 | 起点与到期节点")
    ax.legend()
    style(ax)
    save(fig, out / "future")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = {"run": "data/backtests/nr_20261203", "input": "data/clean/exchange_contracts_20261203.csv",
                "live": "data/clean/exchange_contracts_20261204.csv", "fx": "data/clean/factors_20261203/usd_cny.csv",
                "forest": "data/backtests/nr_multi_family_extended_20261206/predictions.csv",
                "nested": "data/backtests/nr_ru_nested_20261205/predictions.csv",
                "signed": "data/backtests/nr_lightgbm_90_explain_20261205/explanation.json",
                "delivery": "data/backtests/nr_ru_delivery_20261205/validation_manifest.json",
                "db": "data/forward/nr.sqlite3", "export": "data/forward/prediction_ledger.csv",
                "out": "data/backtests/nr_forest_forward_20261206"}
    for name, path in defaults.items():
        parser.add_argument(f"--{name}", type=Path, default=Path(path))
    parser.add_argument("--issue", action="store_true", help="Append an unadopted forward candidate with the actual clock.")
    a = parser.parse_args()
    if a.out.exists():
        raise FileExistsError(a.out)
    archive = json.loads(a.delivery.read_bytes())
    digests = {name: checksum(getattr(a, name)) for name in ("input", "live", "fx", "forest", "nested", "signed")}
    for path_key, manifest_key in (("input", "exchange"), ("live", "live_exchange"), ("fx", "fx")):
        if digests[path_key] != archive["sha256"][manifest_key]:
            raise ValueError(f"Input checksum differs from the frozen market archive: {path_key}")
    _, original, _, _, _, _ = load_run(a.run, a.input, a.fx)
    tape = pd.read_csv(a.live, parse_dates=["date"])
    pd.testing.assert_frame_equal(tape.loc[tape["date"].le(original["date"].max())].reset_index(drop=True), original)
    nr, ru = (settlement_index(tape[tape["product"].eq(p)]) for p in ("nr", "ru"))
    fields = factor_groups("nr")["core"]
    features = known_features(tape, nr, ru, a.fx)
    origins = choose_expected(a.forest, a.nested)
    points, direct, weekly, daily = replay(origins, nr, features, fields)
    compare_gbm = points[points["model"].eq(BOOSTED)]
    archive_delta = float((compare_gbm["archive"] - compare_gbm["prediction"]).abs().max())
    if archive_delta > 1e-10:
        raise ValueError("The common feature mask changed the historical LightGBM point series")
    metric = point_metrics(points, "paired")
    non = pd.concat([nonoverlap(annual) for _, annual in points.groupby("year")], ignore_index=True)
    scores = pd.concat([metric, point_metrics(non, "nonoverlap")], ignore_index=True)
    stage = features["nr_vol_20"].gt(features["nr_vol_20"].rolling(252, min_periods=100).median())
    segmented = pd.concat([point_metrics(group, state) for state, group in points.groupby(
        points["origin"].map(stage).map({False: "normal_volatility", True: "high_volatility"}))])
    origin = nr.index[-1]
    due = origin + pd.Timedelta(days=HORIZON)
    signed = json.loads(a.signed.read_bytes())
    level, anchor = nr.loc[origin, ["index", "settle"]]
    if signed["origin"] != str(origin.date()) or not np.isclose(level, signed["anchor_index"], rtol=0, atol=1e-10):
        raise ValueError("Signed 90-day anchor is not the live market anchor")
    train = training(weekly, origin, 3)
    if len(train) < MIN_TRAIN:
        raise ValueError("Insufficient mature labels for the latest origin")
    current = features.loc[[origin], fields]
    with threadpool_limits(limits=1):
        prediction = level * np.exp(fit_forest(train, fields, current) / 100)
        estimate = level * np.exp(fit_model(train, fields).booster_.predict(current, num_threads=1)[0] / 100)
        native = direct_quantiles(dict(origin_value=level), train, fields, current)
    if not np.isclose(estimate, signed["predicted_index"], rtol=0, atol=1e-10):
        raise ValueError("The paired latest LightGBM does not reproduce the signed index")
    rows = [{"model": model, "origin": origin, "due": due, "year": origin.year,
             "horizon_days": HORIZON, "prediction": pred, "origin_value": level}
            for model, pred in (("naive", level), (BOOSTED, estimate), (FOREST, prediction))]
    eligible = points.loc[points["model"].isin(("naive", BOOSTED, FOREST))].copy()
    distributions = empirical_and_adaptive(eligible, pd.DataFrame(rows), features["nr_vol_20"])
    calibrated = distributions.loc[distributions["origin"].eq(origin)].copy()
    calibrated["reference_cny_t"] = calibrated["prediction"] * anchor / level
    calibrated["change_pct"] = 100 * (calibrated["prediction"] / level - 1)
    for column in ("p10", "p30", "p50", "p70", "p90", "risk_lo", "risk_hi"):
        calibrated[column + "_cny_t"] = calibrated[column] * anchor / level
    risks, probability = probability_metrics(distributions, direct)
    a.out.mkdir(parents=True, exist_ok=False)
    charts(points, distributions, calibrated, anchor, a.out)
    for file, dataset in {"replay_predictions": points, "nonoverlap_predictions": non, "point_metrics": scores,
                          "volatility_metrics": segmented, "probability_predictions": risks,
                          "probability_metrics": probability, "future_nodes": calibrated}.items():
        dataset.to_csv(a.out / f"{file}.csv", index=False)
    market = {"status": "observed_historical_replay", "input_hashes": digests, "fields": fields,
              "forest_parameters": regressor(Candidate("random_forest", 2)).get_params(),
              "lightgbm_parameters": PARAMETERS, "origin": origin.date().isoformat(), "due": due.date().isoformat(),
              "anchor_cny_t": anchor, "anchor_index": level, "anchor_contract": nr.at[origin, "contract"],
              "training_first": train.index[0].date().isoformat(), "training_last": train.index[-1].date().isoformat(),
              "last_train_due": train["due"].max().date().isoformat(), "forecast_training_rows": len(train),
              "daily_market_rows": len(nr), "unfiltered_weekly_target_rows": len(targets(nr["index"], HORIZON)),
              "weekly_available_feature_target_rows": len(weekly), "daily_feature_target_rows": len(daily),
              "archive_max_gbm_difference": archive_delta,
              "native_lightgbm_quantile_cny_t": {key: native[key] * anchor / level for key, _ in QUANTILES}}
    (a.out / "manifest.json").write_text(json.dumps(market, indent=2, allow_nan=False), encoding="utf-8")
    if a.issue:
        qualifies = metric.loc[metric["model"].eq(FOREST), "over_naive_pct"]
        if len(qualifies) != 2 or not qualifies.gt(0).all():
            raise ValueError("The RF candidate did not beat Naive on both paired historical folds")
        forecast = calibrated.loc[calibrated["model"].eq(FOREST)].assign(origin_index=level, adopted=False,
                                                                          converged=True)
        data_version = ":".join(digests[key] for key in ("live", "fx"))
        recorded, count, total = issue(forecast, a.db, a.export, data_version)
        record = {"written": count, "total": total, "issued_at": recorded["issued_at"],
                  "version": recorded["version"], "model": recorded["model"], "status": recorded["evaluation"]}
        (a.out / "issuance.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        print(record, flush=True)
    print(scores[["year", "model", "view", "n", "mae", "over_naive_pct"]].round(3).to_string(index=False), flush=True)
    print(calibrated[["model", "reference_cny_t", "change_pct"]].round(4).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
