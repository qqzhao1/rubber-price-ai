"""Create source coverage, lag association, ablation and per-model result figures."""

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from backend.backtesting.visuals import save


def render(out, runs, nr):
    plot_dir = out / "plots"
    plot_dir.mkdir(exist_ok=True)
    plt.rcParams.update({"svg.fonttype": "path", "axes.spines.top": False, "axes.spines.right": False})
    for scope, metadata in runs.items():
        dest = plot_dir / scope
        dest.mkdir(exist_ok=True)
        predictions = pd.read_csv(out / f"{scope}_predictions.csv", parse_dates=["origin", "due"])
        predictions = predictions.loc[predictions["origin"].dt.year.ge(2025)]
        future = pd.read_csv(out / f"{scope}_future.csv", parse_dates=["origin", "due"])
        metrics = pd.read_csv(out / f"{scope}_metrics.csv")
        values = pd.read_csv(out / f"{scope}_features.csv", index_col=0, parse_dates=True)
        history_figures(dest, scope, predictions, future, nr)
        driver_figures(dest, scope, out, metrics, values, metadata)


def history_figures(out, scope, data, future, nr):
    for (model, h), values in data.groupby(["model", "horizon_days"], sort=True):
        g = values.sort_values("due").copy()
        fig, (axis, error) = plt.subplots(2, 1, sharex=True, figsize=(8.4, 4.2), layout="constrained",
                                         gridspec_kw={"height_ratios": [3, 1]})
        axis.plot(g["due"], g["actual"], label="Actual", color="#273a51", linewidth=1.5)
        axis.plot(g["due"], g["prediction"], "--", label="Rolling forecast", color="#087f71", linewidth=1.2)
        if {"p10", "p90"}.issubset(g):
            axis.fill_between(g["due"], g["p10"], g["p90"], color="#6fadad", alpha=.22,
                              label="Past-error P10-P90")
        axis.set(title=f"NR | {model} | {h} calendar days | {scope}", ylabel="Index points")
        axis.legend(loc="upper left", ncol=3, fontsize=8)
        error.bar(g["due"], g["prediction"] - g["actual"], color="#8a7447", width=2)
        error.axhline(0, linewidth=.7, color="#374457")
        error.set(ylabel="Error", xlabel="Due date")
        save(fig, out / f"{model}_h{h}_replay")
        plt.close(fig)

    for model, nodes in future.groupby("model", sort=True):
        nodes = nodes.sort_values("due")
        anchor = nodes["origin"].iloc[-1]
        fig, axis = plt.subplots(figsize=(8.4, 3.8), layout="constrained")
        recent = nr.loc[:anchor, "settle"].tail(55)
        axis.plot(recent.index, recent, color="#273a51", label="Published reference contract settlement")
        axis.plot(nodes["due"], nodes["reference_cny_t"], "o--", color="#087f71", label="Endpoint forecasts")
        if {"p10_cny_t", "p90_cny_t"}.issubset(nodes):
            axis.vlines(nodes["due"], nodes["p10_cny_t"], nodes["p90_cny_t"], color="#087f71", alpha=.35,
                        label="Past-error P10-P90")
        axis.axvline(anchor, linestyle=":", linewidth=.8)
        axis.set(title=f"NR | {model} | {scope} research nodes", ylabel="CNY / metric ton", xlabel="Due date")
        axis.legend(fontsize=8)
        save(fig, out / f"{model}_future")
        plt.close(fig)


def driver_figures(out, scope, root, metrics, features, metadata):
    labels = ["Naive", "E01", "A_market", "B_industry", "C_climate_season", "E15_all", "E19_equal", "E19_error_weighted"]
    important = metrics.loc[metrics["model"].isin(labels)]
    pivot = important.pivot(index="model", columns=["horizon_days", "year"], values="skill_naive_pct").reindex(
        [name for name in labels if name in important["model"].values])
    heat(out / "model_comparison", pivot, f"NR model comparison | {scope} | lower MAE than Naive (%)")
    effects = metrics.loc[metrics["model"].str.match("^E(0[5-9]|1[0-4]|16_)")].copy()
    base = metrics.loc[metrics["model"].eq("A_market"), ["horizon_days", "year", "mae"]].rename(columns={"mae": "market_mae"})
    full = metrics.loc[metrics["model"].eq("E15_all"), ["horizon_days", "year", "mae"]].rename(columns={"mae": "full_mae"})
    effects = effects.merge(base, on=["horizon_days", "year"]).merge(full, on=["horizon_days", "year"])
    effects["reference"] = np.where(effects["model"].str.startswith("E16_"), "E15_all", "A_market")
    ref = effects["market_mae"].where(effects["reference"].eq("A_market"), effects["full_mae"])
    effects["relative_to_reference_pct"] = 100 * (1 - effects["mae"] / ref)
    effects.to_csv(root / f"{scope}_factor_increment.csv", index=False)
    for reference, rows in effects.groupby("reference"):
        heat(out / f"factor_effects_vs_{reference}", rows.pivot(index="model", columns=["horizon_days", "year"],
             values="relative_to_reference_pct"), f"Factor effects | {scope} | MAE improvement vs {reference} (%)")

    columns = list(dict.fromkeys(c for b in metadata["groups"].values() for c in b if c in features))
    if not columns:
        return
    multiyear = features[columns].notna().groupby(features.index.year).mean().T * 100
    multiyear.to_csv(root / f"{scope}_factor_coverage_by_year.csv")
    heat(out / "factor_coverage", multiyear, f"{scope} factor availability (% of NR sessions)", diverging=False)
    fig, axis = plt.subplots(figsize=(9, 4.5), layout="constrained")
    for group, names in metadata["groups"].items():
        field = names[0]
        series = features[field].dropna()
        if series.std() > 0:
            axis.plot(series.index, (series - series.mean()) / series.std(), label=f"{group}: {field}", alpha=.7)
    axis.legend(fontsize=7, ncol=2)
    axis.set(title=f"{scope} archived factor trends (display-only standardization)", ylabel="standardized value")
    save(fig, out / "factor_trends")
    plt.close(fig)

    naives = pd.read_csv(root / f"{scope}_predictions.csv", parse_dates=["origin"])
    naives = naives.loc[naives["model"].eq("Naive") & naives["origin"].dt.year.ge(2025)]
    lagged = []
    for h, frame in naives.groupby("horizon_days"):
        target = frame.set_index("origin").pipe(lambda f: np.log(f["actual"] / f["origin_index"]))
        for lag in (0, 7, 14, 30, 60, 90):
            dates = target.index - pd.Timedelta(days=lag)
            inputs = features[columns].reindex(dates, method="ffill").set_axis(target.index)
            lagged.extend({"horizon_days": h, "factor": col, "lag_calendar_days": lag,
                           "n": int(inputs[col].notna().sum()), "correlation": inputs[col].corr(target)}
                          for col in columns if inputs[col].nunique() > 1)
    lagged = pd.DataFrame(lagged)
    lagged.to_csv(root / f"{scope}_factor_lag_association.csv", index=False)
    if not lagged.empty:
        values = lagged.loc[lagged["horizon_days"].eq(90)]
        heat(out / "lag_association_90", values.pivot(index="factor", columns="lag_calendar_days", values="correlation"),
             f"90-calendar-day outcome vs earlier indicators | {scope} | descriptive only")


def heat(path, values, title, diverging=True):
    if values.empty:
        return
    fig, axis = plt.subplots(figsize=(10, min(17, 2.2 + .35 * len(values))), layout="constrained")
    bound = max(np.nanmax(np.abs(values.to_numpy())), .001) if diverging else 100
    colors = axis.imshow(values, aspect="auto", cmap="RdBu" if diverging else "YlGn",
                         vmin=-bound if diverging else 0, vmax=bound)
    axis.set_xticks(range(len(values.columns)), [str(v) for v in values.columns], rotation=25, ha="right")
    axis.set_yticks(range(len(values.index)), values.index, fontsize=7)
    axis.set_title(title)
    fig.colorbar(colors, ax=axis, shrink=.75)
    save(fig, path)
    plt.close(fig)
