"""Fit one-day models at rolling origins and recursively project calendar-day NR paths."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from lightgbm import LGBMRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVR
from threadpoolctl import threadpool_limits

HORIZONS = (7, 14, 30, 60, 90)
MODELS = ("naive", "ridge_recursive", "svr_recursive", "lightgbm_recursive")


def feature(known, weekday):
    return [*[known[-lag] * 100 for lag in (1, 2, 3, 5, 7, 14, 30)],
            np.sum(known[-7:]) * 100, np.sum(known[-30:]) * 100,
            np.std(known[-14:]) * 100, float(weekday)]


def recurse(initial, fit_results, future):
    output = {"naive": np.full(len(future), initial[-1])}
    recent = np.diff(np.log(initial)).tolist()
    for name, predict in fit_results.items():
        values, price = recent.copy(), initial[-1]
        intermediate = []
        for day in future:
            change = 0.
            if day.dayofweek < 5:
                change = float(predict(np.array([feature(values, day.dayofweek)]))[0]) / 100
                price *= np.exp(change)
            values.append(change)
            intermediate.append(price)
        output[name] = np.array(intermediate)
    return output


def learn(history, origin, day_features):
    sl = day_features.loc[origin - pd.DateOffset(years=3):origin].dropna()
    sl = sl.loc[sl.index.dayofweek < 5]
    x, y = sl.iloc[:, :-1].to_numpy(), sl.iloc[:, -1].to_numpy()
    if len(y) < 300 or sl.index[-1] > origin:
        raise ValueError("Insufficient causal training examples")
    fitted = {
        "ridge_recursive": make_pipeline(StandardScaler(), Ridge(alpha=30)).fit(x, y).predict,
        "svr_recursive": make_pipeline(StandardScaler(), SVR(C=1., epsilon=.15)).fit(x, y).predict,
        "lightgbm_recursive": LGBMRegressor(num_leaves=5, n_estimators=40, learning_rate=.05,
            min_child_samples=25, verbosity=-1, random_state=42, n_jobs=1).fit(x, y).booster_.predict,
    }
    future = pd.date_range(origin + pd.Timedelta(days=1), periods=max(HORIZONS))
    path = recurse(history.loc[:origin].to_numpy(), fitted, future)
    return future, path, len(y)


def summarize(rows):
    rows = rows.assign(err=rows["forecast_index"] - rows["actual_index"])
    actual = np.select([rows["actual_index"] / rows["origin_index"] - 1 < -.01,
                        rows["actual_index"] / rows["origin_index"] - 1 > .01], [-1, 1], default=0)
    forecast = np.select([rows["forecast_index"] / rows["origin_index"] - 1 < -.01,
                          rows["forecast_index"] / rows["origin_index"] - 1 > .01], [-1, 1], default=0)
    keys = ["origin_year", "horizon_days"]
    scores = rows.assign(abs_error=rows.err.abs(), squared_error=rows.err ** 2,
                         ape=100 * rows.err.abs() / rows["actual_index"],
                         direction_hit=100 * (actual == forecast)).groupby([*keys, "model"]).agg(
        n=("err", "size"), mae=("abs_error", "mean"), rmse=("squared_error", "mean"),
        mape_pct=("ape", "mean"), direction_pct=("direction_hit", "mean")).reset_index()
    scores["rmse"] = np.sqrt(scores["rmse"])
    naive = scores.loc[scores["model"].eq("naive"), keys + ["mae"]].rename(columns={"mae": "naive_mae"})
    scores = scores.merge(naive, on=keys, validate="many_to_one")
    scores["mae_gain_pct"] = 100 * (1 - scores["mae"] / scores["naive_mae"])
    return scores


def charts(history, rows, latest, out):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": ["Microsoft YaHei", "DejaVu Sans"], "svg.fonttype": "path"})
    def save(fig, name):
        fig.savefig(out / (name + ".png"), dpi=260)
        fig.savefig(out / (name + ".svg"))
        plt.close(fig)
    def future_plot(data, name):
        fig, ax = plt.subplots(figsize=(10.5, 5), layout="constrained")
        recent = history.tail(90)
        ax.plot(recent.index, recent, color="#183049", label="历史指数（日历日保留末次结算）")
        for model, path in data.groupby("model"):
            ax.plot(path["forecast_date"], path["forecast_index"], "--", label=model)
        ax.axvline(history.index[-1], color="#8598a4", linestyle=":")
        ax.set(title="NR 未来 90 自然日递归路径 · 历史诊断候选", ylabel="指数点", xlabel="日期")
        ax.grid(alpha=.23); ax.legend(fontsize=9)
        save(fig, name)
    future_plot(latest, "recursive_90day")
    for model, group in latest.groupby("model"):
        future_plot(group, "future_" + model)
    for (model, horizon), group in rows.groupby(["model", "horizon_days"]):
        data = group.sort_values("target_date")
        fig, (ax, residual) = plt.subplots(2, sharex=True, figsize=(10.3, 5.2), layout="constrained",
                                            gridspec_kw={"height_ratios": [2, 1]})
        ax.plot(data["target_date"], data["actual_index"], label="实际指数", color="#183049")
        ax.plot(data["target_date"], data["forecast_index"], "--", label="递归预测", color="#1b8a78")
        ax.set(title=f"NR / {model} / {horizon} 天历史回放", ylabel="指数点")
        ax.legend()
        residual.bar(data["target_date"], data["forecast_index"] - data["actual_index"], width=2.4, color="#366f99")
        residual.axhline(0, color="#657782", linewidth=.9)
        residual.set(xlabel="自然日目标", ylabel="误差（点）")
        for panel in (ax, residual):
            panel.grid(axis="y", alpha=.24)
        save(fig, f"h{horizon}_{model}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    a = parser.parse_args()
    trades = pd.read_csv(a.market, parse_dates=["date"]).set_index("date")["nr_index"]
    if not trades.index.is_monotonic_increasing or trades.index.has_duplicates or not trades.gt(0).all():
        raise ValueError("Use a valid official market series")
    history = trades.asfreq("D").ffill()
    returns = np.diff(np.log(history))
    training = pd.DataFrame([feature(returns[:i-1], d.dayofweek) + [returns[i-1] * 100]
                             for i, d in enumerate(history.index) if i >= 31], index=history.index[31:])
    origins = trades.index.to_series().groupby(trades.index.to_period("W-FRI")).last()
    archive, latest = [], []
    with threadpool_limits(limits=1):
        for origin in origins.loc[origins.ge("2025-01-01") & origins.le(trades.index[-1] - pd.Timedelta(days=7))]:
            dates, paths, n_train = learn(history, origin, training)
            all_models = len(paths)
            if all_models != len(MODELS):
                raise RuntimeError("Unexpected recursive models")
            for h in HORIZONS:
                target = dates[h-1]
                if target <= history.index[-1]:
                    archive.extend({"origin": origin, "origin_year": origin.year, "horizon_days": h,
                                    "target_date": target, "model": m, "origin_index": history.at[origin],
                                    "n_train": n_train, "actual_index": history.at[target],
                                    "forecast_index": p[h-1]} for m, p in paths.items())
        origin = trades.index[-1]
        dates, paths, _ = learn(history, origin, training)
        anchor = pd.read_csv(a.market)["nr_settle"].iat[-1]
        for m, value in paths.items():
            latest.extend({"origin": origin, "forecast_date": d, "day": t, "model": m, "forecast_index": i,
                           "reference_cny_t": anchor * i / history.at[origin]} for t, (d, i) in
                          enumerate(zip(dates, value), start=1))
    rows, future = pd.DataFrame(archive), pd.DataFrame(latest)
    if len(future) != 90 * len(MODELS) or not future["forecast_index"].gt(0).all():
        raise RuntimeError("Incomplete future path")
    a.out.mkdir(parents=True, exist_ok=False)
    rows.to_csv(a.out / "predictions.csv", index=False)
    future.to_csv(a.out / "future_paths.csv", index=False)
    scores = summarize(rows)
    scores.to_csv(a.out / "metrics.csv", index=False)
    (a.out / "config.json").write_text(json.dumps({"forecast_grid": "calendar_day",
        "benchmark": "NR continuous settlement index", "weekends": "carry forward",
        "future_holidays": "weekday paths are modeled, not exchange settlements",
        "calendar_actual": "last published settlement carried forward", "models": MODELS,
        "study_status": "historical_replay", "parameters": {"ridge_alpha": 30, "svr_C": 1, "svr_eps": .15,
            "lgbm_leaves": 5, "lgbm_trees": 40}, "rolling_train_years": 3}, indent=2), encoding="utf-8")
    charts(history, rows, future, a.out)
    print(f"{len(rows)} historical rows; {len(future)} future nodes", flush=True)
    print(scores[scores["horizon_days"].ge(30)].round(3).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
