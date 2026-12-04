"""Render test-set forecast, algorithm error and horizon comparison charts."""

import argparse
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import TwoSlopeNorm
import pandas as pd


def render(root):
    test = pd.read_csv(root / "test_predictions.csv", parse_dates=["target"])
    selected = pd.read_csv(root / "model_selection.csv")
    metrics = pd.read_csv(root / "test_metrics.csv")
    horizons = selected["horizon_days"].tolist()
    figure, axes = plt.subplots(len(horizons), 1, figsize=(11, 10), constrained_layout=True)
    for ax, row in zip(axes, selected.itertuples()):
        group = test[test["horizon_days"].eq(row.horizon_days)]
        candidate = group[group["model"].eq(row.validation_candidate)].sort_values("target")
        baseline = group[group["model"].eq("naive")].sort_values("target")
        ax.plot(candidate["target"], candidate["actual_index"], label="Actual", color="#182d43")
        ax.plot(baseline["target"], baseline["prediction"], label="Naive", color="#858b93", linestyle=":")
        if row.validation_candidate != "naive":
            ax.plot(candidate["target"], candidate["prediction"], label=row.validation_candidate, color="#bb502d")
        ax.set(ylabel=f"{row.horizon_days}d • index")
        ax.legend(loc="upper left", fontsize=8, ncols=3)
        ax.grid(axis="y", alpha=0.25)
    figure.suptitle("NR settlement index • validation candidates on the 2026 test")
    figure.savefig(root / "actual_vs_forecast.png", dpi=170)
    plt.close(figure)

    matrix = metrics.pivot(index="family", columns="horizon_days", values="mae_skill_pct")
    span = max(1, abs(matrix.to_numpy()).max())
    figure, ax = plt.subplots(figsize=(8, 6.6), constrained_layout=True)
    pixels = ax.imshow(matrix, cmap="RdBu", aspect="auto", norm=TwoSlopeNorm(vmin=-span, vcenter=0, vmax=span))
    ax.set(xticks=range(len(matrix.columns)), xticklabels=[f"{h}d" for h in matrix.columns],
           yticks=range(len(matrix.index)), yticklabels=matrix.index,
           title="2026 test MAE improvement vs Naive (%)")
    for index, row in enumerate(matrix.to_numpy()):
        for column, value in enumerate(row):
            ax.text(column, index, f"{value:+.1f}", va="center", ha="center",
                    color="white" if abs(value) > span * .55 else "#1c2b35", fontsize=8)
    figure.colorbar(pixels, ax=ax, shrink=0.7, label="Positive is lower error")
    figure.savefig(root / "horizon_skill_heatmap.png", dpi=170)
    plt.close(figure)

    h = 30
    sample = metrics[metrics["horizon_days"].eq(h)].sort_values("mae_index", ascending=False)
    figure, ax = plt.subplots(figsize=(8.5, 6), constrained_layout=True)
    ax.barh(sample["family"], sample["mae_index"],
            color=["#6a7684" if family == "naive" else "#297789" for family in sample["family"]])
    ax.set(title=f"{h}-day test error by algorithm", xlabel="MAE (NR index points)")
    ax.grid(axis="x", alpha=0.25)
    figure.savefig(root / "algorithm_mae_30d.png", dpi=170)
    plt.close(figure)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    render(parser.parse_args().run)
