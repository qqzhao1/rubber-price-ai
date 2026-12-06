"""Reproduce the signed NR LightGBM endpoint and audit feature-block increment."""

import argparse
import json
from pathlib import Path
from shutil import copy2

from lightgbm import LGBMRegressor, __version__ as lightgbm_version
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from backend.backtesting.business_run import load_run
from backend.backtesting.experiment import available_fx, checksum
from backend.backtesting.multifactor import factor_groups, market_features, term_structure, targets
from backend.backtesting.rolling import MIN_TRAIN, features, settlement_index
from backend.backtesting.visuals import save, style


HORIZONS = (7, 14, 30, 60, 90)
PARAMETERS = {"num_leaves": 3, "n_estimators": 35, "n_jobs": 1, "verbosity": -1,
              "learning_rate": .05, "min_child_samples": 12, "random_state": 42}
QUANTILES = (.1, .3, .5, .7, .9)
FEATURE_LABELS = {
    "nr_ret_1": "NR 1 交易日收益",
    "nr_ret_5": "NR 5 交易日收益",
    "nr_ret_20": "NR 20 交易日收益",
    "nr_ret_60": "NR 60 交易日收益",
    "nr_vol_20": "NR 20 日波动率",
    "ru_ret_5": "RU 5 交易日收益",
    "ru_ret_20": "RU 20 交易日收益",
    "ru_vol_20": "RU 20 日波动率",
    "fx_ret_5": "美元兑人民币 5 交易日变化",
    "fx_ret_20": "美元兑人民币 20 交易日变化",
    "nr_curve": "NR 近端期限结构",
    "ru_curve": "RU 近端期限结构",
    "spread_pct": "NR/RU 所选合约价格比（对数）",
}
GROUP_NAMES = {"nr": "NR 历史价格", "ru": "RU 市场", "fx": "美元兑人民币", "curve_spread": "期限结构与跨品种价差"}


def fit_model(training, columns):
    return LGBMRegressor(**PARAMETERS).fit(training[columns], 100 * training["return"].to_numpy())


def known_features(tape, nr, ru, fx_path):
    """Use the exchange observation date and the existing conservative ECB schedule."""
    quotes = pd.read_csv(fx_path, parse_dates=["observation_date", "available_date"])
    exchange, _ = available_fx(quotes, nr.index)
    frame = features(nr, ru)
    for lag in (5, 20):
        frame[f"fx_ret_{lag}"] = np.log(exchange).diff(lag)
    for product in ("nr", "ru"):
        frame[f"{product}_curve"] = term_structure(tape.loc[tape["product"].eq(product)])
    frame["spread_pct"] = np.log(nr["settle"] / ru["settle"])
    return frame


def training_at(samples, origin):
    return samples.loc[samples["due"].le(origin) &
                       (samples.index >= origin - pd.DateOffset(years=3))]


def contributions(model, features_at_origin, anchor_cny_t):
    """Return additive raw-score contributions and an exact allocation of the money change."""
    raw = model.predict(features_at_origin, raw_score=True, validate_features=True)[0]
    values = model.predict(features_at_origin, pred_contrib=True, validate_features=True)[0]
    if not np.isclose(values.sum(), raw, atol=1e-11, rtol=0):
        raise ValueError("TreeSHAP values do not reconstruct the forecast")
    base_log_pct, effects = float(values[-1]), values[:-1]
    base_cny_t = anchor_cny_t * np.exp(base_log_pct / 100)
    log_change = effects.sum() / 100
    link_scale = 1. if log_change == 0 else np.expm1(log_change) / log_change
    monetary = base_cny_t * link_scale * effects / 100
    if not np.isclose(base_cny_t + monetary.sum(), anchor_cny_t * np.exp(raw / 100), atol=1e-8, rtol=0):
        raise ValueError("Feature allocations do not reconstruct the price mapping")
    return float(raw), base_log_pct, float(base_cny_t), effects, monetary


def block_variants(columns):
    own, other, fx, market = columns[:5], columns[5:8], columns[8:10], columns[10:]
    return {"nr_only": own, "nr_plus_ru": own + other, "nr_plus_fx": own + fx,
            "nr_plus_curve_spread": own + market, "without_curve_spread": own + other + fx,
            "without_fx": own + other + market, "without_ru": own + fx + market[:1], "core": columns}


def run_ablation(history, frame, nr, variants):
    columns = variants["core"]
    records = []
    for h in HORIZONS:
        samples = targets(nr["index"], h).join(frame[columns]).dropna()
        origins = history.loc[history["horizon_days"].eq(h) & history["family"].eq("naive"),
                              ["origin", "due", "target", "actual", "origin_value", "outer_year"]]
        for row in origins.itertuples(index=False):
            target = samples.loc[row.origin]
            train = training_at(samples, row.origin)
            if (len(train) < MIN_TRAIN or target["due"] != row.due or target["target"] != row.target
                    or not np.isclose(target["actual"], row.actual, atol=1e-10, rtol=0)):
                raise ValueError(f"Archived evaluation disagrees at {row.origin}, {h} days")
            predicted = {"naive": row.origin_value}
            for name, fields in variants.items():
                model = fit_model(train, fields)
                estimate = model.predict(frame.loc[[row.origin], fields], validate_features=True)[0]
                predicted[name] = row.origin_value * np.exp(estimate / 100)
            for name, value in predicted.items():
                records.append({"horizon_days": h, "origin_year": row.outer_year, "origin": row.origin,
                                "due": row.due, "target": row.target, "variant": name, "prediction": value,
                                "actual": row.actual, "origin_value": row.origin_value, "training_rows": len(train),
                                "last_train_due": train["due"].max()})
    raw = pd.DataFrame(records)
    if not raw["last_train_due"].le(raw["origin"]).all():
        raise ValueError("A training label matured after the prediction origin")
    comparison = raw.assign(abs_error=(raw["prediction"] - raw["actual"]).abs(),
                            squared_error=(raw["prediction"] - raw["actual"]) ** 2)
    keys = ["horizon_days", "origin_year"]
    metrics = comparison.groupby([*keys, "variant"]).agg(
        n=("actual", "size"), mae=("abs_error", "mean"), rmse=("squared_error", "mean")).reset_index()
    metrics["rmse"] = np.sqrt(metrics["rmse"])
    baseline = metrics.loc[metrics["variant"].eq("naive"), keys + ["mae"]].rename(columns={"mae": "naive_mae"})
    own = metrics.loc[metrics["variant"].eq("nr_only"), keys + ["mae"]].rename(columns={"mae": "nr_only_mae"})
    metrics = metrics.merge(baseline, on=keys, validate="many_to_one").merge(own, on=keys, validate="many_to_one")
    metrics["mae_gain_pct"] = 100 * (1 - metrics["mae"] / metrics["naive_mae"])
    metrics["mae_vs_nr_only_pct"] = 100 * (1 - metrics["mae"] / metrics["nr_only_mae"])
    return raw, metrics.sort_values(keys + ["variant"])


def distribution(past, origin, current_prediction, anchor_index):
    known = past.loc[past["due"].le(origin)].sort_values("origin").tail(52)
    if len(known) < 26:
        return None
    simulations = current_prediction * known["actual"] / known["prediction"]
    change = simulations / anchor_index - 1
    quantiles = np.quantile(simulations, QUANTILES)
    return dict(zip(("p10", "p30", "p50", "p70", "p90"), map(float, quantiles)),
                p_up=float(change.gt(.01).mean()), p_down=float(change.lt(-.01).mean()),
                p_flat=float(change.abs().le(.01).mean()), n=len(known),
                first_known_origin=known["origin"].iloc[0].date().isoformat(),
                last_known_due=known["due"].max().date().isoformat())


def calibration_history(history):
    outputs = []
    for row in history.itertuples(index=False):
        candidate = distribution(history, row.origin, row.prediction, row.origin_value)
        if not candidate:
            continue
        covered = candidate["p10"] <= row.actual <= candidate["p90"]
        up = row.actual / row.origin_value - 1 > .01
        outputs.append({"origin": row.origin, "outer_year": row.outer_year, "covered": covered,
                        "width_index": candidate["p90"] - candidate["p10"], "up_brier": (candidate["p_up"] - up) ** 2})
    if not outputs:
        return []
    return (pd.DataFrame(outputs).groupby("outer_year").agg(
        n=("covered", "size"), coverage=("covered", "mean"),
        avg_width_index=("width_index", "mean"), up_brier=("up_brier", "mean")).reset_index().to_dict("records"))


def feature_group(name):
    if name in {"nr_curve", "ru_curve", "spread_pct"}:
        return GROUP_NAMES["curve_spread"]
    return GROUP_NAMES[name.split("_")[0]]


def bar_chart(rows, out):
    values = pd.DataFrame(rows).sort_values("contribution_log_return_pct")
    plt.rcParams.update({"font.family": ["Microsoft YaHei", "SimHei", "DejaVu Sans"],
                         "axes.unicode_minus": False, "svg.fonttype": "path"})
    fig, ax = plt.subplots(figsize=(9, 5.4), layout="constrained")
    contributions = values["contribution_log_return_pct"]
    ax.barh(values["label"], contributions, color=np.where(contributions.ge(0), "#1874a0", "#b14d32"))
    ax.axvline(0, color="#677d8d", linewidth=.8)
    ax.set(title="NR 90天直接 LightGBM｜2026-12-04 预测贡献",
           xlabel="加性对数收益贡献（百分点）")
    style(ax)
    save(fig, out)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = {
        "run": "data/backtests/nr_20261203", "input": "data/clean/exchange_contracts_20261203.csv",
        "live": "data/clean/exchange_contracts_20261204.csv", "fx": "data/clean/factors_20261203/usd_cny.csv",
        "wti": "data/clean/factors_20261203/wti.csv", "tsr20": "data/clean/pink_20261204/tsr20.csv",
        "delivery": "data/backtests/nr_ru_delivery_20261205", "nested": "data/backtests/nr_ru_nested_20261205",
        "ledger": "data/forward/prediction_ledger.csv", "out": "data/backtests/nr_lightgbm_90_explain_20261205",
    }
    for name, default in defaults.items():
        parser.add_argument(f"--{name}", type=Path, default=Path(default))
    a = parser.parse_args()
    manifest = json.loads((a.delivery / "validation_manifest.json").read_bytes())
    for field, source in {"exchange": a.input, "fx": a.fx, "wti": a.wti,
                          "tsr20": a.tsr20, "live_exchange": a.live}.items():
        if checksum(source) != manifest["sha256"][field]:
            raise ValueError(f"Input snapshot differs from signed archive: {field}")
    _, tape, nr, ru, _, _ = load_run(a.run, a.input, a.fx)
    live_tape = pd.read_csv(a.live, parse_dates=["date"])
    pd.testing.assert_frame_equal(tape, live_tape.loc[live_tape["date"].le(tape["date"].max())].reset_index(drop=True))
    live_nr, live_ru = (settlement_index(live_tape[live_tape["product"].eq(p)]) for p in ("nr", "ru"))
    origin = live_nr.index[-1]
    anchor_index = float(live_nr.at[origin, "index"])
    anchor_cny_t = float(live_nr.at[origin, "settle"])
    fields = factor_groups("nr")
    columns = fields["core"]
    # Reproduce the original common-row mask. WTI and TSR20 are never passed to fit or predict.
    live = market_features(live_tape, live_nr, live_ru, a.fx, a.wti, a.tsr20)
    samples = targets(live_nr["index"], 90).join(live[fields["oil_pink_latest_vintage"]]).dropna()
    training = training_at(samples, origin)
    with threadpool_limits(limits=1):
        learner = fit_model(training, columns)
        feature_row = live.loc[[origin], columns]
        raw, base, base_cny, effects, currency = contributions(learner, feature_row, anchor_cny_t)
        history = pd.read_csv(a.nested / "predictions.csv",
                              parse_dates=["origin", "due", "target"], dtype={"config": str})
        history = history.loc[history["series"].eq("nr") & history["target_type"].eq("index_endpoint")]
        variants = block_variants(columns)
        draws, scores = run_ablation(history, known_features(tape, nr, ru, a.fx), nr, variants)
    forecast = anchor_index * np.exp(raw / 100)
    cny = anchor_cny_t * np.exp(raw / 100)
    signed = pd.read_csv(a.ledger).loc[lambda df: df["version"].eq("nr-lightgbm-core-v1") &
                                     df["model"].eq("lightgbm-core:3")]
    exact = signed.loc[signed["origin"].eq(origin.date().isoformat()) & signed["horizon_days"].eq(90)]
    if len(exact) != 1 or not np.isclose(forecast, exact["prediction"].iloc[0], atol=1e-10, rtol=0):
        raise ValueError("Recreated model disagrees with the signed forecast")
    ledger = exact.iloc[0]
    history_90 = history.loc[history["family"].eq("lightgbm_core") &
                             history["horizon_days"].eq(90) & history["config"].eq("3")]
    probabilities = distribution(history_90, origin, forecast, anchor_index)
    for name in ("p10", "p50", "p90", "p_up", "p_down", "p_flat"):
        if not np.isclose(probabilities[name], ledger[name], atol=1e-10, rtol=0):
            raise ValueError(f"Residual method disagrees with the signed {name}")
    quantile_prices = {name + "_reference_cny_t": probabilities[name] * anchor_cny_t / anchor_index
                       for name in ("p10", "p30", "p50", "p70", "p90")}
    rows = [{"feature": name, "label": FEATURE_LABELS[name], "group": feature_group(name),
             "value": float(feature_row[name].iloc[0]), "contribution_log_return_pct": float(effect),
             "cny_t_from_base_allocation": float(amount)} for name, effect, amount in zip(columns, effects, currency)]
    year_stats = pd.read_csv(a.nested / "metrics.csv").loc[lambda df: df["family"].eq("lightgbm_core") &
        df["series"].eq("nr") & df["target_type"].eq("index_endpoint") & df["horizon_days"].eq(90)]
    result = {
        "origin": origin.date().isoformat(), "due": ledger["due"], "model": "lightgbm-core:3",
        "model_version": ledger["version"], "issued_at": ledger["issued_at"],
        "forward_state": ledger["evaluation"], "anchor_contract": live_nr.at[origin, "contract"],
        "market_reference_cny_t": float(cny), "anchor_cny_t": anchor_cny_t,
        "predicted_index": float(forecast), "anchor_index": anchor_index, "change_pct": float(100 * np.expm1(raw / 100)),
        "predicted_log_return_pct": raw, "base_log_return_pct": base, "base_reference_cny_t": base_cny,
        "training_rows": len(training), "training_first_origin": training.index.min().date().isoformat(),
        "training_last_origin": training.index.max().date().isoformat(),
        "last_train_due": training["due"].max().date().isoformat(), "feature_columns": columns,
        "feature_attributions": rows, "parameters": PARAMETERS, "effective_tree_count": learner.booster_.num_trees(),
        "lightgbm_version": lightgbm_version, "historical_replay_metrics": year_stats.to_dict("records"),
        "ablation_metrics": scores.to_dict("records"), "ablation_variants": variants,
        "probability": {**probabilities, **quantile_prices,
                        "method": "rolling_mature_residuals_same_configuration",
                        "historical_calibration": calibration_history(history_90),
                        "status": "empirical_pending_forward_validation"},
        "limitations": [
            "TreeSHAP 解释该起点的模型输出，因子影响的因果方向和样本外增量需分别检验。",
            "交易所记录按结算后可得处理。ECB 按下一北京时间自然日保守对齐，历史首次发行版本未逐期核验。",
            "原油和月度胶价仅在复现旧样本完整性筛选时读取。13 列模型矩阵未接收上述数据。",
            "新消融全部使用交易所与按发布日对齐的汇率，不读取原油、库单、天气及月度胶价。",
            "2025、2026 已观察年度用于历史诊断。前瞻台账等待实际到期标签。参考价沿用当前合约元/吨锚点。",
        ],
        "charts": {"historical": "h90_replay.svg", "future": "latest.svg", "contributions": "feature_contribution.svg"},
    }
    a.out.mkdir(parents=True, exist_ok=False)
    pd.DataFrame(rows).to_csv(a.out / "feature_attributions.csv", index=False)
    draws.to_csv(a.out / "ablation_predictions.csv", index=False)
    scores.to_csv(a.out / "ablation_metrics.csv", index=False)
    for name in ("h90_replay", "latest"):
        for extension in (".png", ".svg"):
            filename = name + extension
            copy2(a.delivery / "plots/nr/index_endpoint/lightgbm_core" / filename, a.out / filename)
    bar_chart(rows, a.out / "feature_contribution")
    (a.out / "explanation.json").write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2),
                                           encoding="utf-8")
    print(f"Reproduced forecast: {cny:,.4f} CNY/t with {len(columns)} features and {len(training)} mature rows.")
    print(f"Ablation: {len(draws)} matched origin forecasts across {len(scores)} metric groups.")


if __name__ == "__main__":
    main()
