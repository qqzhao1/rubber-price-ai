"""Evaluate incremental market drivers with explicit conservative availability assumptions."""

from argparse import ArgumentParser
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from backend.backtesting.business_run import load_run
from backend.backtesting.multifactor import evaluate, factor_groups, score, term_structure


BLOCKS = {
    "inventory": {"nr_weekly_stock": (4, True), "ru_weekly_stock": (4, True),
                  "nr_weekly_warrant": (4, True), "ru_weekly_warrant": (4, True)},
    "oil": {"wti": (20, False), "brent": (20, False)},
    "thb": {"usd_thb": (20, True)},
    "pink": {"tsr20": (3, True)},
}


def lag_only_asof(observations, series, dates, lag, logarithmic):
    """As-of features from current-vintage history. Forecast ingestion time stays untouched."""
    part = observations.loc[observations["series_id"].eq(series), [
        "observation_time", "sensitivity_available_at", "value",
    ]].sort_values("observation_time").copy()
    if part.empty or part["observation_time"].duplicated().any() or part["value"].isna().any():
        raise ValueError(f"invalid sensitivity series: {series}")
    # Candidate cutoffs have no intraday precision. Same-day assumptions are usable only at midnight.
    part["known"] = (pd.to_datetime(part["sensitivity_available_at"], utc=True)
                     .dt.tz_convert("Asia/Shanghai").dt.tz_localize(None))
    if not part["known"].is_monotonic_increasing or part["known"].duplicated().any():
        raise ValueError(f"invalid availability order: {series}")
    if not part["known"].gt(pd.to_datetime(part["observation_time"])).all():
        raise ValueError(f"availability must follow observation: {series}")
    values = np.log1p(part["value"]) if logarithmic else part["value"]
    part[series] = values.diff(lag)
    merged = pd.merge_asof(pd.DataFrame({"session": dates}), part[["known", series]],
                           left_on="session", right_on="known", direction="backward")
    return pd.Series(merged[series].to_numpy(), index=dates, name=series)


def render(metrics, path):
    names = {"naive": "持平", "core": "市场基线", "core_inventory": "基线＋库存仓单",
             "core_oil": "基线＋原油", "core_thb": "基线＋泰铢", "core_pink": "基线＋月度胶价",
             "core_all": "基线＋全部", "all_without_inventory": "全部去库存仓单",
             "all_without_oil": "全部去原油", "all_without_thb": "全部去泰铢",
             "all_without_pink": "全部去月度胶价"}
    plt.rcParams.update({"font.family": ["Microsoft YaHei", "SimHei", "DejaVu Sans"],
                         "axes.unicode_minus": False, "svg.fonttype": "path"})
    values = metrics.pivot(index="family", columns=["outer_year", "horizon_days"],
                           values="mae_skill_pct").reindex(names)
    fig, ax = plt.subplots(figsize=(10, 6.3), layout="constrained")
    grid = values.to_numpy()
    norm = max(1., np.abs(grid).max())
    image = ax.imshow(grid, cmap="RdBu", vmin=-norm, vmax=norm, aspect="auto")
    ax.set_xticks(range(len(values.columns)), [f"{year} · {horizon}天" for year, horizon in values.columns])
    ax.set_yticks(range(len(values.index)), [names[n] for n in values.index])
    for i, row in enumerate(grid):
        for j, cell in enumerate(row):
            ax.text(j, i, f"{cell:+.1f}%", ha="center", va="center",
                    color="white" if abs(cell) / norm > .53 else "#112635")
    ax.set_title("NR 中期因素增量与消融｜相对持平 MAE 改善\n保守发布滞后敏感性，需前瞻验证", loc="left")
    fig.colorbar(image, ax=ax, label="MAE 改善百分点")
    fig.savefig(path.with_suffix(".png"), dpi=300)
    fig.savefig(path.with_suffix(".svg"))
    plt.close(fig)


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("run", "input", "fx", "observations", "out"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    args = parser.parse_args()
    _, tape, nr, ru, _, frame = load_run(args.run, args.input, args.fx)
    for product in ("nr", "ru"):
        product_tape = tape.loc[tape["product"].eq(product)]
        frame[f"{product}_curve"] = term_structure(product_tape)
    frame["spread_pct"] = np.log(nr["settle"] / ru["settle"])
    base = factor_groups("nr")["core"]
    observations = pd.read_csv(args.observations)
    names = {block: list(series) for block, series in BLOCKS.items()}
    for group in BLOCKS.values():
        for series, (lag, logarithmic) in group.items():
            frame[series] = lag_only_asof(observations, series, frame.index, lag, logarithmic)
    experiments = {"core": base}
    experiments.update({f"core_{name}": base + columns for name, columns in names.items()})
    full = base + [name for group in names.values() for name in group]
    experiments["core_all"] = full
    experiments.update({f"all_without_{name}": [n for n in full if n not in columns]
                        for name, columns in names.items()})
    pieces = []
    with threadpool_limits(limits=1):
        for horizon in (30, 60, 90):
            result = evaluate(nr["index"], frame[full], experiments, horizon, False, tree=False)
            result = result.loc[result["family"].isin(("naive", *experiments))]
            pieces.append(result.assign(series="nr", target_type="index_endpoint", horizon_days=horizon,
                                        data_status="lag_sensitivity_only"))
            print(f"{horizon} days: {len(result)} forecasts", flush=True)
    predictions = pd.concat(pieces, ignore_index=True)
    columns = ["horizon_days", "outer_year"]
    for _, group in predictions.groupby(columns):
        if group.groupby("family")["origin"].apply(lambda x: tuple(sorted(x))).nunique() != 1:
            raise RuntimeError("not comparable on the same forecast origin")
    metrics = score(predictions)
    base_error = metrics.loc[metrics["family"].eq("core"), [*columns, "mae"]].rename(columns={"mae": "core_mae"})
    metrics = metrics.merge(base_error, on=columns, validate="many_to_one")
    metrics["mae_vs_core_pct"] = 100 * (1 - metrics["mae"] / metrics["core_mae"])
    metrics["data_status"] = "lag_sensitivity_only"
    args.out.mkdir(parents=True, exist_ok=False)
    predictions.to_csv(args.out / "predictions.csv", index=False)
    metrics.to_csv(args.out / "metrics.csv", index=False)
    render(metrics, args.out / "nr_external_factor_ablation")
    print(f"{len(predictions)} frozen-configuration forecasts", flush=True)


if __name__ == "__main__":
    main()
