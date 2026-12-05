"""Compare causal interval guards and direction probability shrinkage on archived forecasts."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd


MIDTERM = (30, 60, 90)
METHODS = ("recent_normalized", "tail_guard", "block_guard")
PROBS = ("p_up", "p_down", "p_flat")


def event(change):
    return np.select([change > .01, change < -.01], [0, 1], default=2)


def bounds(scores, horizon):
    tail = np.abs(scores[-104:])
    block = (horizon + 6) // 7
    groups = len(tail) // block
    maxima = tail[-groups * block:].reshape(groups, block).max(axis=1)
    rank = min(groups - 1, int(np.ceil(.8 * (groups + 1))) - 1)
    radius = np.partition(maxima, rank)[rank]
    recent = np.quantile(scores[-64:], [.1, .9])
    heavy = np.quantile(tail, .90, method="higher")
    return {METHODS[0]: recent, METHODS[1]: (-heavy, heavy), METHODS[2]: (-radius, radius)}


def exercise(history, volatility, chosen):
    records = []
    for h, model in chosen.items():
        rows = history.loc[history["horizon_days"].eq(h) & history["model"].eq(model)].sort_values("origin")
        rows = rows.assign(vol=rows["origin"].map(volatility).clip(lower=.005))
        log_residual = np.log(rows["actual_index"] / rows["prediction"])
        rows = rows.assign(rescale=log_residual / rows["vol"], residual=log_residual,
                           event=event(rows["actual_index"] / rows["origin_index"] - 1))
        if rows["vol"].isna().any():
            raise ValueError(f"Missing prediction-origin volatility for {model}")
        for row in rows.loc[rows["origin"].ge("2025-01-01")].itertuples():
            prior = rows.loc[rows["due"].le(row.origin)].tail(104)
            if len(prior) < 26:
                continue
            draws = row.prediction * np.exp(prior["residual"].tail(52))
            empirical = np.bincount(event(draws / row.origin_index - 1), minlength=3) / len(draws)
            empirical_past = (np.bincount(prior["event"], minlength=3) + 1) / (len(prior) + 3)
            shrunk = .75 * empirical + .25 * empirical_past
            base = dict(horizon_days=h, model=model, origin=row.origin, due=row.due,
                        actual=row.actual_index, anchor=row.origin_index, event=row.event,
                        known=len(prior), last_known_due=prior["due"].max())
            variants = bounds(prior["rescale"].to_numpy(), h)
            for method, (a, b) in variants.items():
                lo, hi = row.prediction * np.exp(row.vol * np.array([a, b]))
                records.append(dict(base, method=method, low=lo, high=hi,
                                    **dict(zip(PROBS, empirical)), **dict(zip(("cal_" + k for k in PROBS), shrunk))))
            if row.origin.year >= 2026 and pd.notna(row.risk_lo):
                records.append(dict(base, method="previous_adaptive", low=row.risk_lo, high=row.risk_hi,
                                    **{key: getattr(row, key) for key in PROBS}))
    result = pd.DataFrame(records)
    if result.empty or not result["last_known_due"].le(result["origin"]).all():
        raise RuntimeError("Forecast replay used an unavailable label")
    if not result["high"].ge(result["low"]).all():
        raise RuntimeError("Invalid interval orientation")
    return result


def scores(rows):
    target = rows["actual"]
    width = rows["high"] - rows["low"]
    score = width + 10 * ((rows["low"] - target).clip(lower=0) + (target - rows["high"]).clip(lower=0))
    stats = rows.assign(year=rows["origin"].dt.year,
                       coverage=100 * target.between(rows["low"], rows["high"]),
                       width=100 * width / rows["anchor"], score=score)
    return stats.groupby(["year", "horizon_days", "method"]).agg(
        n=("actual", "size"), coverage_pct=("coverage", "mean"), width_pct=("width", "mean"),
        interval_score=("score", "mean")).reset_index()


def direction_scores(rows):
    sample = rows.loc[rows["method"].eq(METHODS[0])].copy()
    truth = np.eye(3)[sample["event"].to_numpy()]
    for title, fields in (("empirical", PROBS), ("shrunk", ["cal_" + c for c in PROBS])):
        probabilities = sample[list(fields)].to_numpy()
        if not np.allclose(probabilities.sum(axis=1), 1, atol=1e-10):
            raise RuntimeError("Class probabilities do not sum to one")
        sample[title + "_brier"] = ((probabilities - truth) ** 2).sum(axis=1) / 3
        sample[title + "_up_brier"] = (probabilities[:, 0] - truth[:, 0]) ** 2
    columns = [name for name in sample if name.endswith("_brier")]
    return sample.assign(year=sample["origin"].dt.year).groupby(["year", "horizon_days"])[columns].mean().reset_index()


def draw(comparison, out):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": ["Microsoft YaHei", "DejaVu Sans"], "svg.fonttype": "path"})
    chart = comparison.loc[comparison["year"].eq(2026)]
    labels = {"previous_adaptive": "上一轮自适应", "recent_normalized": "近期波动标准化",
              "tail_guard": "尾部保护", "block_guard": "分块保护"}
    fig, axes = plt.subplots(1, 2, figsize=(10.1, 4.1), layout="constrained")
    for ax, key, title in zip(axes, ("coverage_pct", "interval_score"),
                              ("回放覆盖率（%）", "区间分数（越低越好）")):
        for name, series in chart.groupby("method"):
            ax.plot(series["horizon_days"], series[key], "o-", label=labels[name])
        ax.grid(alpha=.25)
        ax.set(xlabel="期限（自然日）", ylabel=title, xticks=MIDTERM)
    axes[0].axhline(80, color="#526478", linestyle=":")
    axes[1].legend(fontsize=9)
    fig.suptitle("NR 预测区间保护 · 2026 已观察历史回放")
    fig.savefig(out / "interval_trial.png", dpi=300)
    fig.savefig(out / "interval_trial.svg")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validation", type=Path, required=True)
    parser.add_argument("--business", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    dates = ["origin", "due"]
    early = pd.read_csv(args.validation, parse_dates=dates)
    late = pd.read_csv(args.business / "replay_predictions.csv", parse_dates=dates)
    market = pd.read_csv(args.business / "market_series.csv", parse_dates=["date"]).set_index("date")
    vol = np.log(market["nr_index"]).diff().rolling(20).std()
    selected = pd.read_csv(args.business / "future_nodes.csv").loc[lambda x: x["adopted"] & x["horizon_days"].isin(MIDTERM)]
    chosen = selected.set_index("horizon_days")["model"].to_dict()
    if set(chosen) != set(MIDTERM):
        raise ValueError("Missing archived adopted middle-horizon models")
    joined = pd.concat([early, late], ignore_index=True)
    if joined.duplicated(["origin", "horizon_days", "model"]).any():
        raise ValueError("Archive origins overlap across validation and replay")
    trial = exercise(joined, vol, chosen)
    comparison, directions = scores(trial), direction_scores(trial)
    inner = comparison.loc[comparison["year"].eq(2025)].assign(meets=lambda x: x["coverage_pct"].ge(80),
                                                              gap=lambda x: (x["coverage_pct"] - 80).abs())
    inner["selection_score"] = np.where(inner["meets"], inner["interval_score"], inner["gap"])
    pick = inner.sort_values(["horizon_days", "meets", "selection_score"], ascending=[True, False, True])
    pick = pick.drop_duplicates("horizon_days").set_index("horizon_days")["method"].to_dict()
    args.out.mkdir(parents=True, exist_ok=False)
    trial.to_csv(args.out / "predictions.csv", index=False)
    comparison.to_csv(args.out / "interval_metrics.csv", index=False)
    directions.to_csv(args.out / "direction_metrics.csv", index=False)
    (args.out / "historical_selection.json").write_text(json.dumps({"selection_year": 2025, "selected": pick,
        "status": "historical_diagnostic_only", "production_changed": False}, indent=2), encoding="utf-8")
    draw(comparison, args.out)
    print(comparison.round(3).to_string(index=False))
    print(directions.round(4).to_string(index=False))
    print(pick)


if __name__ == "__main__":
    main()
