"""Evaluate a separate long-history World Bank TSR20 monthly benchmark."""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from backend.backtesting.fundamental_metrics import greedy_nonoverlap


def render(records, output):
    from backend.backtesting.visuals import plt, save

    for (assumed_lag, h), part in records.groupby(["assumed_lag_days", "horizon_months"]):
        observed = part.loc[part["actual_usd_kg"].notna()]
        fig, (axis, error) = plt.subplots(2, 1, sharex=True, figsize=(9.2, 4.8), layout="constrained",
                                         gridspec_kw={"height_ratios": [3, 1]})
        actual = observed.loc[observed["model"].eq("Naive")].sort_values("due")
        axis.plot(actual["due"], actual["actual_usd_kg"], label="World Bank TSR20", color="#253d53")
        for name, g in observed.sort_values("due").groupby("model"):
            axis.plot(g["due"], g["prediction_usd_kg"], "--", alpha=.72, linewidth=.9, label=name)
            error.plot(g["due"], g["prediction_usd_kg"] - g["actual_usd_kg"], alpha=.66, linewidth=.8)
        error.axhline(0., color="#839099", linewidth=.8)
        axis.set(title=f"TSR20 monthly USD benchmark | {h} month(s), assumed {assumed_lag} day input lag", ylabel="USD/kg")
        error.set(ylabel="error", xlabel="Target month")
        axis.legend(ncol=4, fontsize=8)
        save(fig, output / f"tsr20_{h}m_lag{assumed_lag}")
        plt.close(fig)
    for assumed_lag, history in records.groupby("assumed_lag_days"):
        latest = history.loc[history["origin"].eq(history["origin"].max())].sort_values("due")
        fig, axis = plt.subplots(figsize=(7.5, 3.6), layout="constrained")
        for name, nodes in latest.groupby("model"):
            axis.plot(nodes["due"], nodes["prediction_usd_kg"], "o--", label=name)
        axis.set(title=f"TSR20 research endpoints | assumed {assumed_lag}-day lag | no interval",
                 xlabel="Target month", ylabel="USD/kg")
        axis.legend(ncol=3)
        save(fig, output / f"tsr20_future_lag{assumed_lag}")
        plt.close(fig)


def run(values, through, publication_lag):
    # The Pink Sheet input is a current-vintage series. Use an explicit assumed
    # release delay and keep this run separate from time-verified inputs.
    values = values.resample("ME").last()
    months = pd.Series(values.index, index=values.index)
    known = months + pd.Timedelta(days=publication_lag)
    log = np.log(values.where(values.gt(0)))
    features = pd.DataFrame({f"return_{i}m": log.diff(i) for i in (1, 3, 6, 12)})
    features["volatility_6m"] = log.diff().rolling(6).std()
    flags = pd.DataFrame({"origin": pd.date_range("2000-01-31", through, freq="ME")})
    grid = pd.merge_asof(flags, pd.DataFrame({"known": known, "anchor_month": months}).dropna().sort_values("known"),
                         left_on="origin", right_on="known", direction="backward").set_index("origin")
    grid = grid.join(features, on="anchor_month")
    grid["anchor_value"] = grid["anchor_month"].map(values)
    grid["mase_unit"] = grid["anchor_month"].map(values.diff().abs().rolling(120, min_periods=60).mean())
    grid["drift_12m"] = grid["anchor_month"].map(log.diff(12) / 12)
    fields = list(features)
    all_results = []
    for h in (1, 2, 3):
        frame = grid.assign(due=grid.index + pd.offsets.MonthEnd(h))
        frame["actual"] = frame["due"].map(values)
        frame["actual_available"] = frame["due"] + pd.Timedelta(days=publication_lag)
        frame["return"] = np.log(frame["actual"] / frame["anchor_value"])
        frame = frame.dropna(subset=fields + ["anchor_value", "mase_unit", "drift_12m"])
        for origin, row in frame.loc["2011-01-01":].iterrows():
            train = frame.loc[frame["actual_available"].le(origin) &
                              (frame.index >= origin - pd.DateOffset(years=10))].dropna(subset=["return"])
            if len(train) < 60:
                continue
            model = make_pipeline(StandardScaler(), Ridge(alpha=30)).fit(train[fields], train["return"])
            distance = (row["due"].year - row["anchor_month"].year) * 12 + row["due"].month - row["anchor_month"].month
            outputs = {"Naive": row["anchor_value"],
                       "drift12": row["anchor_value"] * np.exp(distance * row["drift_12m"]),
                       "ridge": row["anchor_value"] * np.exp(model.predict(frame.loc[[origin], fields])[0])}
            for name, estimate in outputs.items():
                all_results.append(dict(origin=origin, horizon_months=h, model=name, due=row["due"],
                    anchor_month=row["anchor_month"], anchor_known=row["known"], prediction_usd_kg=estimate,
                    actual_usd_kg=row["actual"] if row["actual_available"] <= through else np.nan,
                    n_train=len(train), last_train_assumed_release=train["actual_available"].max(),
                    mase_unit=row["mase_unit"], origin_value=row["anchor_value"]))
    return pd.DataFrame(all_results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--through", required=True, type=pd.Timestamp)
    args = parser.parse_args()
    source = pd.read_csv(args.input, parse_dates=["observation_date"]).set_index("observation_date")["value"].dropna()
    if source.index.has_duplicates or not source.sort_index().gt(0).all():
        raise ValueError("Monthly TSR20 input must contain one positive USD/kg value per observation date")
    args.out.mkdir(parents=True, exist_ok=False)
    predictions = []
    for lag in (45, 60):
        predictions.append(run(source, args.through, lag).assign(assumed_lag_days=lag))
    records = pd.concat(predictions, ignore_index=True)
    scores = []
    observed = records.loc[records["actual_usd_kg"].notna()]
    keys = ["assumed_lag_days", "horizon_months", "model"]
    for labels, part in observed.groupby(keys):
        error = part["prediction_usd_kg"] - part["actual_usd_kg"]
        scores.append({**dict(zip(keys, labels)), "n": len(part), "nonoverlap_n": len(greedy_nonoverlap(part)),
                       "mae_usd_kg": error.abs().mean(), "rmse_usd_kg": np.sqrt((error ** 2).mean()),
                       "mase": (error.abs() / part["mase_unit"]).mean()})
    scores = pd.DataFrame(scores)
    base = scores.loc[scores["model"].eq("Naive"), keys[:2] + ["mae_usd_kg"]].rename(columns={"mae_usd_kg": "naive_mae"})
    scores = scores.merge(base, on=keys[:2], validate="many_to_one")
    scores["skill_naive_pct"] = 100 * (1 - scores["mae_usd_kg"] / scores["naive_mae"])
    records.to_csv(args.out / "predictions.csv", index=False)
    scores.to_csv(args.out / "metrics.csv", index=False)
    render(records, args.out)
    print(f"{len(source)} monthly observations, {source.index.min().date()} to {source.index.max().date()}")
    print(scores.round(4).to_string(index=False))


if __name__ == "__main__":
    main()
