"""Replay a frozen multifactor selector and equal-weight index forecast portfolio."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from backend.backtesting.rolling import HORIZONS


POOL = ("peer_fx", "core", "lightgbm_core")
MEMBERS = ("naive", "peer_fx", "lightgbm_core")
CUTOFF = "2025-12-31"
VERSION = "nr-home-portfolio-v1"
KEYS = ["origin_year", "origin", "due", "target", "origin_index", "actual_index"]
QUANTILES = (10, 30, 50, 70, 90)


def shape(raw):
    active = raw.loc[raw["series"].eq("nr") & raw["target_type"].eq("index_endpoint")]
    return active.rename(columns={"actual": "actual_index", "origin_value": "origin_index", "outer_year": "origin_year"})


def matched(historical):
    rows = historical.loc[historical["family"].isin(set(POOL) | set(MEMBERS))]
    if rows.duplicated(KEYS + ["family"]).any():
        raise ValueError("Repeated historical forecast keys")
    pivot = rows.pivot(index=KEYS, columns="family", values="prediction").reset_index()
    if not pivot[sorted(set(POOL) | set(MEMBERS))].notna().all().all():
        raise ValueError("Forecasts lack identical origins or actual outcomes")
    return pivot


def select(history):
    val = history.loc[history["due"].le(CUTOFF) & history["origin_year"].eq(2025)]
    if len(val) < 20:
        raise ValueError("Insufficient common validation outcomes by the cutoff")
    error = {m: (val[m] - val["actual_index"]).abs().mean() for m in POOL}
    return min(POOL, key=lambda m: (error[m], m)), error


def distribution(values, now, prediction, anchor):
    mature = values.loc[values["due"].le(now) & values["origin"].lt(now)].sort_values("origin").tail(52)
    if len(mature) < 26:
        return {"calibration_n": len(mature)}
    draws = prediction * mature["actual_index"] / mature["prediction"]
    change = draws / anchor - 1
    return {**dict(zip([f"p{k}" for k in QUANTILES], np.quantile(draws, np.array(QUANTILES) / 100))),
            "p_up": change.gt(.01).mean(), "p_down": change.lt(-.01).mean(),
            "p_flat": change.abs().le(.01).mean(), "calibration_n": len(mature)}


def evaluate(history, current):
    forecasts, replay, judgments, metrics = [], [], {}, []
    for h in HORIZONS:
        historical = history.loc[history["horizon_days"].eq(h)]
        contemporaneous = current.loc[current["horizon_days"].eq(h) & current["family"].isin(set(MEMBERS) | set(POOL))]
        aligned = matched(historical)
        top, validation_errors = select(aligned)
        judgments[h] = {"selected": top, "validation_cutoff_inclusive": CUTOFF, "mae_before_cutoff": validation_errors}
        quotes = contemporaneous.set_index("family", verify_integrity=True)
        if quotes[["origin","due","origin_index"]].drop_duplicates().shape[0] != 1:
            raise ValueError("Different forecast vintages or currency anchors")
        now = quotes["origin"].iat[0]
        anchor = quotes["origin_index"].iat[0]
        series = {"ai": (top, aligned[top], quotes.at[top, "prediction"]),
                  "fusion": ("equal_naive_ridgefx_lightgbm", aligned[list(MEMBERS)].mean(axis=1),
                             quotes.loc[list(MEMBERS), "prediction"].mean())}
        for role, (model, prior, estimate) in series.items():
            chosen = aligned[KEYS].assign(model=model, role=role, horizon_days=h, prediction=prior)
            replay.append(chosen)
            group = chosen
            if role == "ai":
                latest_config = quotes.at[top, "config"]
                known = historical.loc[historical["family"].eq(top) & historical["config"].eq(latest_config), KEYS]
                group = group.merge(known, on=KEYS, validate="one_to_one")
            forecasts.append({"role":role, "model":model, "model_version":VERSION, "horizon_days":h,
                              "origin":now, "due":quotes["due"].iat[0], "prediction":estimate, "origin_index":anchor,
                              "source_config":quotes.at[top, "config"] if role == "ai" else "equal 1/3 weights",
                              **distribution(group, now, estimate, anchor)})
            for year, fold in chosen.groupby("origin_year"):
                base = aligned.loc[aligned["origin_year"].eq(year)]
                error = fold["prediction"] - fold["actual_index"]
                base_mae = (base["naive"] - base["actual_index"]).abs().mean()
                metrics.append({"year":year,"horizon_days":h,"role":role,"model":model,
                                "n":len(fold),"mae":error.abs().mean(),"rmse":np.sqrt((error ** 2).mean()),
                                "mape_pct":100 * (error.abs() / fold["actual_index"]).mean(),
                                "mae_gain_pct":100 * (1 - error.abs().mean() / base_mae)})
    return pd.DataFrame(forecasts), pd.concat(replay, ignore_index=True), pd.DataFrame(metrics), judgments


def render(archive, nodes, directory):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": ["Microsoft YaHei", "DejaVu Sans"], "svg.fonttype": "path"})
    directory.mkdir(parents=True, exist_ok=True)
    names = {"ai": "多因素选择", "fusion": "等权融合"}
    def save(fig, name):
        fig.savefig(directory / (name + ".png"), dpi=240)
        fig.savefig(directory / (name + ".svg"))
        plt.close(fig)
    for role, family in archive.loc[archive["origin_year"].eq(2026)].groupby("role"):
        for horizon, frame in family.groupby("horizon_days"):
            frame = frame.sort_values("due")
            dates = pd.to_datetime(frame["due"])
            fig, (ax, e) = plt.subplots(2, sharex=True, figsize=(9.8, 5.), layout="constrained",
                                         gridspec_kw={"height_ratios": [2, 1]})
            ax.plot(dates, frame["actual_index"], color="#253e52", label="实际 NR 到期指数")
            ax.plot(dates, frame["prediction"], "--", color="#168670", label="历史回放预测")
            ax.set(title=f"{names[role]} / {horizon} 天 / 2026 历史回放", ylabel="指数点")
            ax.legend()
            e.bar(dates, frame["prediction"] - frame["actual_index"], width=2.2, color="#33718f")
            e.axhline(0, color="#627381", linewidth=.7)
            e.set(xlabel="自然日到期", ylabel="误差（点）")
            for panel in (ax, e):
                panel.grid(axis="y", alpha=.25)
            save(fig, f"{role}_h{horizon}")
        trial = nodes.loc[nodes["role"].eq(role)].sort_values("horizon_days")
        dates = pd.to_datetime(trial["due"])
        fig, ax = plt.subplots(figsize=(9.8, 4.1), layout="constrained")
        ax.axhline(trial["origin_index"].iat[0], color="#74838e", linestyle=":", label="起点指数")
        ax.plot(dates, trial["prediction"], "o--", color="#168670", label="期末预测节点")
        if {"p10", "p90"}.issubset(trial):
            ax.fill_between(dates, trial["p10"].astype(float), trial["p90"].astype(float),
                            color="#168670", alpha=.15, label="P10–P90")
        ax.set(title=f"{names[role]} / 最新到期节点 / 虚线连接期限估算", ylabel="指数点", xlabel="自然日到期")
        ax.grid(axis="y", alpha=.25)
        ax.legend()
        save(fig, f"{role}_future")


def issue(nested, delivery, out, *, charts=True):
    history = shape(pd.read_csv(nested / "predictions.csv"))
    current = shape(pd.read_csv(delivery / "future_nodes.csv"))
    future, replay, metrics, judgments = evaluate(history, current)
    out.mkdir(parents=True, exist_ok=False)
    future.to_csv(out / "future_nodes.csv", index=False)
    replay.to_csv(out / "replay_predictions.csv", index=False)
    metrics.to_csv(out / "metrics.csv", index=False)
    (out / "selection.json").write_text(json.dumps({"choices": judgments, "fusion_members": MEMBERS,
        "scope": "NR endpoint retrospective replay from real archived fitted models", "signed": False},
        ensure_ascii=False, indent=2), encoding="utf-8")
    if charts:
        render(replay, future, out / "plots")
    print(f"{len(replay)} predictions and {len(future)} future nodes\n")
    print(metrics.round(3).to_string(index=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nested", type=Path, required=True)
    parser.add_argument("--delivery", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--plots-only", action="store_true")
    options = parser.parse_args()
    if options.plots_only:
        render(pd.read_csv(options.out / "replay_predictions.csv"), pd.read_csv(options.out / "future_nodes.csv"),
               options.out / "plots")
        return
    issue(options.nested, options.delivery, options.out)


if __name__ == "__main__":
    main()
