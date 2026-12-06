"""Write charts and newly fitted forecast nodes for the exploratory NR/RU suite."""

import argparse
import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from backend.backtesting.business_run import load_run
from backend.backtesting.experiment import checksum
from backend.backtesting.multifactor import factor_groups, market_features, predict_at, targets
from backend.backtesting.rolling import HORIZONS, settlement_index
from backend.backtesting.visuals import BLUE, INK, key, save, style


UNITS = {"index_endpoint": "指数点", "index_mean": "指数点", "selected_settlement_cny_t": "元/吨"}
TARGET_ZH = {"index_endpoint": "到期收益指数", "index_mean": "周期平均收益指数",
             "selected_settlement_cny_t": "到期所选合约结算价"}


def render(history, scores, future, price_map, out):
    plt.rcParams.update({"font.family": ["Microsoft YaHei", "SimHei", "DejaVu Sans"],
                         "axes.unicode_minus": False, "svg.fonttype": "path"})
    keys = ["series", "target_type", "family"]
    plot_root = out / "plots"
    for (series, kind, family), latest in future.groupby(keys):
        groups = history.loc[history["series"].eq(series) & history["target_type"].eq(kind) &
                             history["family"].eq(family)]
        folder = plot_root / series / kind / key(family)
        folder.mkdir(parents=True)
        unit = UNITS[kind]
        for h, group in groups.groupby("horizon_days"):
            group = group.sort_values("target")
            fig, (ax, residual) = plt.subplots(2, sharex=True, figsize=(9.2, 4.8), layout="constrained",
                                              gridspec_kw={"height_ratios": [2.3, 1]})
            ax.plot(group["target"], group["actual"], color=INK, label="实际")
            ax.plot(group["target"], group["prediction"], "--", color=BLUE, label="回放预测")
            ax.legend(loc="upper left")
            recent = scores[(scores["series"].eq(series)) & (scores["target_type"].eq(kind)) &
                            (scores["family"].eq(family)) & (scores["horizon_days"].eq(h)) &
                            scores["outer_year"].eq(2026)].iloc[0]
            ax.set(ylabel=unit, title=f"{series.upper()} / {TARGET_ZH[kind]} / {h} 天 / {family}")
            residual.bar(group["target"], group["prediction"] - group["actual"], width=3, color=BLUE)
            residual.axhline(0, linewidth=.8, color=INK)
            residual.set(xlabel="实际目标交易日", ylabel=f"误差（{unit}）",
                         title=f"2026 样本 {int(recent.n)} · MAE {recent.mae:.2f} · RMSE {recent.rmse:.2f} · "
                               f"方向 {recent.direction_pct:.1f}% · 较持平 {recent.mae_skill_pct:+.1f}%")
            style(ax)
            style(residual)
            save(fig, folder / f"h{h}_replay")
        latest = latest.sort_values("due")
        origin = latest["origin"].iat[0]
        historical = price_map[series]["settle" if kind == "selected_settlement_cny_t" else "index"]
        historical = historical.loc[origin - pd.Timedelta(days=150):origin]
        fig, ax = plt.subplots(figsize=(8.8, 4.0), layout="constrained")
        ax.plot(historical.index, historical, color=INK,
                label="历史每日实际指数" if kind == "index_mean" else "历史实际")
        ax.axvline(origin, color="#8796a8")
        ax.plot(latest["due"], latest["prediction"], "o--", color=BLUE, label="未来节点（虚线仅连接）")
        ax.set(title=f"{series.upper()} / {TARGET_ZH[kind]} / {family} / 探索性预测",
               ylabel=unit, xlabel="自然日到期日")
        ax.legend()
        style(ax)
        save(fig, folder / "latest")


def forecast(a, *, charts=True):
    _, tape, _, _, _, _ = load_run(a.run, a.input, a.fx)
    live = pd.read_csv(a.live_input, parse_dates=["date"])
    pd.testing.assert_frame_equal(tape, live.loc[live["date"].le(tape["date"].max())].reset_index(drop=True))
    market = {p: settlement_index(live[live["product"].eq(p)]) for p in ("nr", "ru")}
    nr, ru = market["nr"], market["ru"]
    frame = market_features(live, nr, ru, getattr(a, "live_fx", None) or a.fx, a.wti, a.tsr20)
    history = pd.read_csv(a.nested / "predictions.csv", parse_dates=["origin", "due", "target"])
    scores = pd.read_csv(a.nested / "metrics.csv")
    frozen = history[history["outer_year"].eq(2026)]
    chosen = frozen[["series", "target_type", "horizon_days", "family", "config"]].drop_duplicates()
    origin = nr.index[-1]
    output = []
    with threadpool_limits(limits=1):
        for (product, kind), group in chosen.groupby(["series", "target_type"]):
            market_price = market[product]["settle" if kind == "selected_settlement_cny_t" else "index"]
            groups = factor_groups(product)
            tree = kind == "index_endpoint"
            inputs = groups if tree else {k: groups[k] for k in ("own", "core")}
            colnames = list(dict.fromkeys(col for cols in inputs.values() for col in cols))
            for h in HORIZONS:
                sample = targets(market_price, h, kind == "index_mean").join(frame[colnames]).dropna()
                train = sample.loc[sample["due"].le(origin) &
                                   (sample.index >= origin - pd.DateOffset(years=3))]
                pending = {"origin": origin, "due": origin + pd.Timedelta(days=h),
                           "origin_value": market_price.at[origin], "last_train_due": train["due"].max()}
                nodes = pd.DataFrame(predict_at(frame, origin, train, pending, inputs, tree))
                locked = group.loc[group["horizon_days"].eq(h), ["family", "config"]]
                output.append(nodes.merge(locked, on=["family", "config"], validate="one_to_one").assign(
                    series=product, target_type=kind, horizon_days=h, unit=UNITS[kind],
                    forecast_status="exploratory", cumulative_change_pct=lambda x: 100 *
                    (x["prediction"] / x["origin_value"] - 1)))
    future = pd.concat(output, ignore_index=True)
    if len(future) != len(chosen) or not np.isfinite(future["prediction"]).all():
        raise RuntimeError("Missing or invalid future forecast")
    a.out.mkdir(parents=True, exist_ok=False)
    future.to_csv(a.out / "future_nodes.csv", index=False)
    if charts:
        render(history, scores, future, market, a.out)
    paths = {"exchange": a.input, "fx": a.fx, "wti": a.wti, "tsr20": a.tsr20,
             "live_exchange": a.live_input, "live_fx": getattr(a, "live_fx", None) or a.fx}
    (a.out / "validation_manifest.json").write_text(json.dumps({
        "status": "exploratory_frozen_configuration", "history_rows": len(history), "future_nodes": len(future),
        "sha256": {key: checksum(path) for key, path in paths.items()},
        "latest_vintage_sensitivity": {"wti_days": 14, "tsr20_month_end_days": 45},
    }, indent=2), encoding="utf-8")
    print(f"{len(future)} exploratory future nodes", flush=True)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    for name in ("run", "input", "live-input", "fx", "wti", "tsr20", "nested", "out"):
        args.add_argument(f"--{name}", required=True, type=Path)
    args.add_argument("--live-fx", type=Path)
    forecast(args.parse_args())


if __name__ == "__main__":
    main()
