"""Replay NR/RU targets, isolating known-close factors and latest-vintage sensitivity."""

import argparse
from pathlib import Path

from lightgbm import LGBMRegressor
import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from backend.backtesting.business_run import load_run
from backend.backtesting.experiment import available_fx
from backend.backtesting.rolling import HORIZONS, features


def term_structure(tape):
    active = tape.loc[tape["open_interest"].gt(0)].copy()
    date = active["date"].dt.strftime("%y%m")
    active["delivery"] = active["contract"].str[-4:]
    active = active[active["delivery"].gt(date)].sort_values(["date", "delivery"])
    active["rank"] = active.groupby("date").cumcount()
    active["month"] = active["delivery"].str[:2].astype(int) * 12 + active["delivery"].str[2:].astype(int)
    chosen = active[active["rank"].isin([0, 2])]
    month = chosen.pivot(index="date", columns="rank", values="month")
    price = chosen.pivot(index="date", columns="rank", values="settle")
    return (np.log(price[2] / price[0]) / (month[2] - month[0])).rename("curve")


def lagged_vintage(path, dates, days, monthly=False):
    source = pd.read_csv(path, parse_dates=["observation_date"]).dropna(subset=["value"])
    month_end = pd.offsets.MonthEnd(0) if monthly else pd.Timedelta(0)
    source["assumed_available"] = source["observation_date"] + month_end + pd.Timedelta(days=days)
    merged = pd.merge_asof(pd.DataFrame({"date": dates}), source.sort_values("assumed_available"),
                           left_on="date", right_on="assumed_available", direction="backward")
    return pd.Series(merged["value"].to_numpy(), index=dates)


def targets(series, horizon, average=False):
    dates = series.index
    origins = pd.DatetimeIndex(pd.Series(dates).groupby(dates.to_period("W-FRI")).last())
    start = dates.get_indexer(origins)
    due = origins + pd.Timedelta(days=horizon)
    end = dates.searchsorted(due, side="right") - 1
    keep = (due <= dates[-1]) & (end > start)
    start, end, due = start[keep], end[keep], due[keep]
    values = series.to_numpy()
    if average:
        cumulative = np.r_[0, np.cumsum(values)]
        actual = (cumulative[end + 1] - cumulative[start + 1]) / (end - start)
    else:
        actual = values[end]
    return pd.DataFrame({"due": due, "target": dates[end], "origin_value": values[start],
                         "actual": actual, "return": np.log(actual / values[start])}, index=dates[start])


def score(rows):
    def one(group):
        error = group["prediction"] - group["actual"]
        return pd.Series({"n": len(group), "mae": error.abs().mean(), "rmse": np.sqrt((error ** 2).mean()),
                          "mape_pct": 100 * (error.abs() / group["actual"]).mean(),
                          "direction_pct": 100 * np.sign((group["prediction"] - group["origin_value"]).round(8)).eq(
                              np.sign((group["actual"] - group["origin_value"]).round(8))).mean()})
    levels = ["series", "target_type", "horizon_days", "outer_year"]
    stats = rows.groupby([*levels, "family"]).apply(one, include_groups=False).reset_index()
    baseline = stats[stats["family"].eq("naive")][[*levels, "mae"]].rename(columns={"mae": "naive_mae"})
    stats = stats.merge(baseline, on=levels)
    stats["mae_skill_pct"] = 100 * (1 - stats["mae"] / stats["naive_mae"])
    return stats


def nested_select(candidates):
    outputs = []
    for year in (2025, 2026):
        boundary = pd.Timestamp(year, 1, 1)
        inner = candidates[candidates["due"].lt(boundary) &
                           candidates["origin"].ge(boundary - pd.DateOffset(years=2))]
        rank = inner.assign(mae=(inner["actual"] - inner["prediction"]).abs()).groupby(
            ["family", "config"], as_index=False)["mae"].mean()
        choice = rank.sort_values(["mae", "config"]).drop_duplicates("family")
        outer = candidates[candidates["origin"].dt.year.eq(year)].merge(choice, on=["family", "config"])
        outer["outer_year"] = year
        outer["inner_end"] = boundary - pd.Timedelta(days=1)
        outputs.append(outer)
    return pd.concat(outputs, ignore_index=True)


def predict_at(frame, origin, train, meta, inputs, tree):
    rows = []
    rows.append(dict(meta, family="naive", config="none", prediction=meta["origin_value"]))
    for family, cols in inputs.items():
        x = train[cols]
        target = train["return"].to_numpy() * 100
        current = frame.loc[[origin], cols]
        for alpha in (3, 30):
            model = make_pipeline(StandardScaler(), Ridge(alpha=alpha)).fit(x, target)
            prediction = meta["origin_value"] * np.exp(model.predict(current)[0] / 100)
            rows.append(dict(meta, family=family, config=str(alpha), prediction=prediction))
            if family == "core" and alpha == 30:
                rows.append(dict(meta, family="ensemble_naive_ridge", config="equal",
                                 prediction=(prediction + meta["origin_value"]) / 2))
            if family == "own" and alpha == 30:
                model = make_pipeline(StandardScaler(), Ridge(alpha=alpha)).fit(
                    x, 100 * (train["actual"] / train["origin_value"] - 1))
                level = meta["origin_value"] * (1 + model.predict(current)[0] / 100)
                rows.append(dict(meta, family="own_linear_return", config="30", prediction=level))
                levels = make_pipeline(StandardScaler(), Ridge(alpha=alpha)).fit(x, train["actual"])
                rows.append(dict(meta, family="own_direct_level", config="30",
                                 prediction=float(levels.predict(current)[0])))
        if tree and family == "core":
            for leaves in (3, 7):
                model = LGBMRegressor(num_leaves=leaves, n_estimators=35, n_jobs=1, verbosity=-1,
                                      learning_rate=.05, min_child_samples=12, random_state=42)
                model.fit(x, target)
                prediction = meta["origin_value"] * np.exp(model.predict(current)[0] / 100)
                rows.append(dict(meta, family="lightgbm_core", config=str(leaves), prediction=prediction))
    return rows


def evaluate(series, frame, inputs, horizon, average, tree):
    samples = targets(series, horizon, average).join(frame).dropna()
    rows = []
    for origin, row in samples.loc["2023-01-01":].iterrows():
        train = samples.loc[samples["due"].le(origin) &
                            (samples.index >= origin - pd.DateOffset(years=3))]
        if len(train) < 60:
            continue
        meta = {"origin": origin, "due": row["due"], "target": row["target"],
                "actual": row["actual"], "origin_value": row["origin_value"],
                "last_train_due": train["due"].max()}
        rows.extend(predict_at(frame, origin, train, meta, inputs, tree))
    return nested_select(pd.DataFrame(rows))


def market_features(tape, nr, ru, fx_path, wti_path, tsr20_path):
    quotes = pd.read_csv(fx_path, parse_dates=["observation_date", "available_date"])
    fx, age = available_fx(quotes, nr.index)
    frame = features(nr, ru)
    for lag in (5, 20):
        frame[f"fx_ret_{lag}"] = np.log(fx).diff(lag)
    nr_curve = term_structure(tape[tape["product"].eq("nr")])
    ru_curve = term_structure(tape[tape["product"].eq("ru")])
    frame["nr_curve"], frame["ru_curve"] = nr_curve, ru_curve
    frame["spread_pct"] = np.log(nr["settle"] / ru["settle"])
    wti = lagged_vintage(wti_path, nr.index, 14)
    tsr20 = lagged_vintage(tsr20_path, nr.index, 45, monthly=True)
    frame["wti_delta_20"] = wti.diff(20)
    frame["tsr20_delta_60"] = tsr20.diff(60)
    return frame


def factor_groups(label):
    own = [f"{label}_{k}" for k in ("ret_1", "ret_5", "ret_20", "ret_60", "vol_20")]
    other = "ru" if label == "nr" else "nr"
    peer = [f"{other}_ret_5", f"{other}_ret_20", f"{other}_vol_20"]
    paired = own + peer + ["fx_ret_5", "fx_ret_20"]
    core = paired + ["nr_curve", "ru_curve", "spread_pct"]
    groups = {"own": own, "peer_fx": paired, "core": core,
              "oil_latest_vintage": core + ["wti_delta_20"],
              "oil_pink_latest_vintage": core + ["wti_delta_20", "tsr20_delta_60"]}
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("run", "input", "fx", "wti", "tsr20", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    a = parser.parse_args()
    _, tape, nr, ru, _, _ = load_run(a.run, a.input, a.fx)
    cross = pd.DataFrame({"nr": nr["log_return"], "ru": ru["log_return"]})
    cross["settlement_spread_cny_t"] = nr["settle"] - ru["settle"]
    frame = market_features(tape, nr, ru, a.fx, a.wti, a.tsr20)
    records = []
    with threadpool_limits(limits=1):
        for label, series in (("nr", nr), ("ru", ru)):
            groups = factor_groups(label)
            for target_name, prices, average in (
                ("index_endpoint", series["index"], False),
                ("index_mean", series["index"], True),
                ("selected_settlement_cny_t", series["settle"], False),
            ):
                for horizon in HORIZONS:
                    idx_target = target_name == "index_endpoint"
                    inputs = groups if idx_target else {k: groups[k] for k in ("own", "core")}
                    used = list(dict.fromkeys(col for cols in inputs.values() for col in cols))
                    result = evaluate(prices, frame[used], inputs, horizon, average, tree=idx_target)
                    records.append(result.assign(series=label, target_type=target_name, horizon_days=horizon))
                print(f"Finished {label} {target_name}", flush=True)
    combined = pd.concat(records, ignore_index=True)
    if (not combined["last_train_due"].le(combined["origin"]).all()
            or not combined["inner_end"].lt(combined["origin"]).all()):
        raise RuntimeError("Training labels overlap the outer origin")
    for _, group in combined.groupby(["series", "target_type", "horizon_days", "outer_year"]):
        if group.groupby("family")["origin"].apply(lambda x: tuple(sorted(x))).nunique() != 1:
            raise RuntimeError("Unequal origins among model families")
    a.out.mkdir(parents=True, exist_ok=False)
    combined.to_csv(a.out / "predictions.csv", index=False)
    score(combined).to_csv(a.out / "metrics.csv", index=False)
    frame[["nr_curve", "ru_curve", "spread_pct", "wti_delta_20", "tsr20_delta_60"]].to_csv(a.out / "factor_features.csv")
    cross.to_csv(a.out / "cross_market.csv")
    pd.DataFrame([{"lag_of_ru_sessions": lag,
                   "pearson": cross["nr"].corr(cross["ru"].shift(lag)),
                   "spearman": cross["nr"].corr(cross["ru"].shift(lag), method="spearman")}
                  for lag in range(-5, 6)]).to_csv(a.out / "lead_lag.csv", index=False)
    print(f"{len(combined)} nested out-of-fold predictions", flush=True)


if __name__ == "__main__":
    main()
