"""Assemble comparable NR forecasts and audit evidence for the procurement workbench."""

import json
from pathlib import Path

import numpy as np
import pandas as pd

from backend.backtesting.rolling import HORIZONS


QUANTILES = (10, 30, 50, 70, 90)
ROLE_LABELS = {"robust": "稳健推荐", "naive": "Naive 基准", "ai": "多因素 AI 候选", "fusion": "多模型融合"}
LEGACY_NAMES = {"naive": "Naive 持平", "drift": "漂移", "moving_average": "移动均值",
                "arima": "ARIMA", "sarima": "SARIMA", "sarimax": "SARIMAX（汇率）",
                "ets": "ETS", "elasticnet": "ElasticNet", "random_forest": "Random Forest", "lightgbm": "LightGBM（仅 NR）",
                "xgboost": "XGBoost", "catboost": "CatBoost", "ridge_nr": "Ridge（NR）", "ridge_nr_ru": "Ridge（NR＋RU）",
                "ridge_nr_fx": "Ridge（NR＋汇率）", "ridge_nr_ru_fx": "Ridge（NR＋RU＋汇率）"}
MULTI_NAMES = {"own": "Ridge（仅 NR）", "core": "Ridge（核心多因素）", "peer_fx": "Ridge（NR＋RU＋汇率）",
               "lightgbm_core": "直接 LightGBM（核心多因素）",
               "own_linear_return": "Ridge（简单收益目标）", "own_direct_level": "Ridge（直接指数目标）",
               "ensemble_naive_ridge": "Naive 与核心 Ridge 等权",
               "lightgbm-core:3": "直接 LightGBM（3 叶）",
               "equal_naive_ridgefx_lightgbm": "Naive、汇率 Ridge 与 LightGBM 等权"}
CAL_POLICY = "用起点前到期的同配置滚动残差，经验分位数，前瞻校准待验"


def read_csv(path):
    if path is None or not path.is_file():
        return pd.DataFrame()
    return pd.read_csv(path)


def json_file(path):
    return json.loads(path.read_bytes()) if path is not None and path.is_file() else None


def optional_number(value):
    return float(value) if value is not None and pd.notna(value) and np.isfinite(value) else None


def calibrated_quantiles(history, current, prediction):
    if history.empty:
        return None
    sample = history.loc[(history["due"] <= current) & (history["origin"] < current)].sort_values("origin").tail(52)
    if len(sample) < 26 or not sample[["actual_index", "prediction"]].gt(0).all().all():
        return None
    scenarios = prediction * sample["actual_index"] / sample["prediction"]
    return {f"p{k}": v for k, v in zip(QUANTILES, np.quantile(scenarios, np.array(QUANTILES) / 100))}


def legacy_history(raw):
    history = raw.copy()
    history["origin_year"] = history["origin"].str[:4].astype(int)
    return history


def nested_history(raw):
    return raw.loc[raw["series"].eq("nr") & raw["target_type"].eq("index_endpoint")].rename(
        columns={"actual": "actual_index", "origin_value": "origin_index", "outer_year": "origin_year"})


def by_horizon(frame, model):
    return {h: frame.loc[frame["horizon_days"].eq(h) & frame["model"].eq(m)] for h, m in model.items()}


def aligned_metrics(frame, benchmark):
    results = []
    if frame.empty:
        return results
    for year, rows in frame.groupby("origin_year"):
        compare = benchmark.loc[benchmark["origin_year"].eq(year)]
        keys = ["origin", "due", "target"]
        joined = rows.merge(compare[keys + ["prediction", "actual_index"]], on=keys, suffixes=("", "_base"),
                             validate="one_to_one")
        if len(joined) != len(compare) or len(joined) != len(rows):
            continue
        if not np.allclose(joined["actual_index"], joined["actual_index_base"], rtol=1e-10):
            raise ValueError("Outcome mismatch on a shared NR evaluation origin")
        actual = joined["actual_index"]
        error = joined["prediction"] - actual
        base_mae = (joined["prediction_base"] - actual).abs().mean()
        direction = lambda x: np.select((x > .01, x < -.01), (1, -1), default=0)
        results.append({"year": int(year), "n": len(joined), "mae": error.abs().mean(),
                        "rmse": np.sqrt((error ** 2).mean()), "mape_pct": (error.abs() / actual).mean() * 100,
                        "direction_pct": float((direction(actual / joined["origin_index"] - 1) ==
                                                direction(joined["prediction"] / joined["origin_index"] - 1)).mean()) * 100,
                        "mae_gain_pct": float(100 * (1 - error.abs().mean() / base_mae)) if base_mae > 0 else None})
    return results


def nodes_forecast(row, history, market, registered, method=CAL_POLICY):
    model, version, horizon = row["model"], row["model_version"], int(row["horizon_days"])
    actual_index, price = market["index"], market["settlement"]
    current = row["origin"]
    value = float(row["prediction"])
    if current != market["date"] or not np.isclose(row["origin_index"], actual_index, rtol=1e-9):
        raise ValueError(f"Forecast origin does not match quote anchor: {model}")
    empirical = {f"p{k}": optional_number(row.get(f"p{k}")) for k in QUANTILES}
    if empirical["p30"] is None or empirical["p70"] is None:
        reconstructed = calibrated_quantiles(history, current, value)
        if reconstructed and all(empirical[k] is None or np.isclose(empirical[k], reconstructed[k], rtol=1e-9)
                                 for k in ("p10", "p50", "p90")):
            for key in ("p30", "p70"):
                empirical[key] = reconstructed[key]
    paired = registered.get((current, row["due"], horizon, model, version))
    if paired and not np.isclose(paired["prediction"], value, rtol=1e-9):
        status = "存档点预测与台账不一致，待核查"
    elif paired and paired["evaluation"] == "settled":
        status = "已按官方数据回填"
    elif paired:
        status = "已登记 · 待到期回填"
    else:
        status = "历史候选 · 尚未登记该版本"
    probabilities = {k: optional_number(row.get(k)) for k in ("p_up", "p_down", "p_flat")}
    if not all(v is not None and 0 <= v <= 1 for v in probabilities.values()) or not np.isclose(sum(
            v or 0 for v in probabilities.values()), 1, atol=1e-10):
        probabilities = dict.fromkeys(probabilities)
    return {"model": model, "version": version, "horizon_days": horizon, "origin": current, "due": row["due"],
            "display_name": MULTI_NAMES.get(model, LEGACY_NAMES.get(str(model).split(":")[0], model)),
            "source_config": str(row["source_config"]) if pd.notna(row.get("source_config")) else None,
            "index": value, "value": price * value / actual_index, "change_pct": 100 * (value / actual_index - 1),
            "quantiles": {k: float(v * price / actual_index) if v is not None else None for k, v in empirical.items()},
            "probabilities": probabilities, "forward": status, "calibration": method if empirical["p50"] is not None else "待校准"}


def chart_rows(by_term):
    return {str(h): rows.loc[rows["origin_year"].eq(2026),
                             ["due", "prediction"]].sort_values("due").values.tolist() for h, rows in by_term.items()}


def comparable_series(key, title, role, future_by_h, paired, market, registered, maturity, baseline):
    forecasts = {}
    for horizon, row in future_by_h.items():
        forecast = nodes_forecast(row, maturity.get(horizon, pd.DataFrame()), market, registered)
        forecast["metrics"] = aligned_metrics(paired[horizon], baseline[horizon])
        forecasts[str(horizon)] = forecast
    return {"id": key, "label": title, "role": role, "forecasts": forecasts, "history": chart_rows(paired)}


def build_board(options):
    reference = read_csv(options.reference / "market_reference.csv")
    quote = json_file(options.reference / "market_snapshot.json")
    market = dict(next(r for r in quote["products"] if r["id"] == "nr"), date=quote["observation_date"])
    actual_history = read_csv(options.business / "market_series.csv").tail(120)
    reference = reference.loc[reference["series"].eq("nr") & reference["target_type"].eq("index_endpoint") &
                              reference["origin"].eq(market["date"])].rename(columns={"origin_value": "origin_index"})
    legacy = reference.loc[reference["model_version"].eq("nr-v1-adaptive")]
    replay = legacy_history(read_csv(options.business / "replay_predictions.csv"))
    validation = read_csv(options.home_validation)
    legacy_calibration = pd.concat([validation, replay], ignore_index=True).drop_duplicates(["origin", "horizon_days", "model"])
    history = nested_history(read_csv(options.nested / "predictions.csv"))
    ledger = read_csv(options.ledger)
    registered = {(r["origin"], r["due"], r["horizon_days"], r["model"], r["version"]): r
                  for r in ledger.to_dict("records")}
    legacy_base = by_horizon(replay, dict.fromkeys(HORIZONS, "naive"))
    nested_base = {h: history.loc[history["horizon_days"].eq(h) & history["family"].eq("naive")] for h in HORIZONS}
    common_base = {h: pd.concat([nested_base[h].loc[nested_base[h]["origin_year"].eq(2025)], legacy_base[h]],
                                ignore_index=True) for h in HORIZONS}
    collections = []
    for role, group in (("robust", legacy.loc[legacy["status"].eq("adopted_observation")]),
                        ("naive", legacy.loc[legacy["model"].eq("naive")])):
        nodes = {r["horizon_days"]: r for r in group.to_dict("records")}
        keys = {h: r["model"] for h, r in nodes.items()}
        collections.append(comparable_series(role, ROLE_LABELS[role], role, nodes, by_horizon(replay, keys),
                                             market, registered, by_horizon(legacy_calibration, keys), common_base))
    for family, group in legacy.loc[legacy["family"].ne("naive")].groupby("family"):
        nodes = {r["horizon_days"]: r for r in group.to_dict("records")}
        keys = {h: r["model"] for h, r in nodes.items()}
        collections.append(comparable_series("legacy:" + family, LEGACY_NAMES.get(family, family), "algorithm",
                                             nodes, by_horizon(replay, keys), market, registered,
                                             by_horizon(legacy_calibration, keys), common_base))
    root = options.home_candidates
    trials = read_csv(root / "future_nodes.csv" if root else None)
    trial_history = read_csv(root / "replay_predictions.csv" if root else None)
    trial_groups = build_research(trials, trial_history, common_base, market, registered)
    collections.extend(trial_groups)
    delivery = getattr(options, "delivery", None)
    if delivery is not None:
        comparison = read_csv(delivery / "future_nodes.csv")
        if not comparison.empty:
            comparison = comparison.loc[comparison["series"].eq("nr") &
                                        comparison["target_type"].eq("index_endpoint") &
                                        comparison["origin"].eq(market["date"])]
            research_families = set(MULTI_NAMES) - {"lightgbm-core:3", "equal_naive_ridgefx_lightgbm"}
            for family, nodes in comparison.loc[comparison["family"].isin(research_families)].groupby("family"):
                forecast = {r["horizon_days"]: dict(r, model=family, model_version="nr-nested-research",
                                                    origin_index=r["origin_value"], source_config=r["config"])
                            for r in nodes.to_dict("records")}
                curves = {h: history.loc[history["horizon_days"].eq(h) & history["family"].eq(family)]
                          for h in forecast}
                collections.append(comparable_series("nested:" + family, MULTI_NAMES[family], "algorithm",
                                                     forecast, curves, market, registered, {}, common_base))

    # The issued 90-day direct forecast is the independently tracked focus for this snapshot.
    focal = reference.loc[reference["status"].eq("prospective_candidate") & reference["horizon_days"].eq(90)]
    focus = None
    if len(focal) == 1:
        row = focal.iloc[0].to_dict()
        recorded_path = history.loc[history["horizon_days"].eq(90) & history["family"].eq("lightgbm_core")]
        config = row["model"].split(":")[-1]
        matching = recorded_path.loc[recorded_path["config"].astype(str).eq(config)]
        group = comparable_series("lightgbm90", "90 天直接 LightGBM", "focus", {90: row}, {90: recorded_path},
                                  market, registered, {90: matching}, common_base)
        focus = group["forecasts"]["90"]
        if not any(x["id"] == "ai" for x in collections):
            collections.append({"id": "ai", "label": ROLE_LABELS["ai"], "role": "ai", "forecasts": {}, "history": {}})
        ai = next(x for x in collections if x["id"] == "ai")
        ai["forecasts"]["90"] = focus
        ai["history"]["90"] = group["history"]["90"]
        collections.append(group)

    return {"series": collections, "focus": focus, "anchor": market,
            "actual_replay": {str(h): rows.sort_values("due")[["due", "actual_index"]].values.tolist()
                              for h, rows in legacy_base.items()},
            "actual_future_context": actual_history[["date", "nr_settle"]].values.tolist(),
            "explanation": json_file(options.home_explain / "explanation.json" if options.home_explain else None),
            "candidate_artifacts": bool(root and not trials.empty),
            "current_plots": bool(delivery and (delivery / "plots").is_dir()),
            "portfolio_charts": bool(root and (root / "plots/fusion_h90.svg").is_file())}


def build_research(trials, history, baseline, market, registered):
    if trials.empty or history.empty:
        return []
    output = []
    for role, group in trials.groupby("role"):
        if role not in ("ai", "fusion"):
            continue
        nodes = {r["horizon_days"]: r for r in group.to_dict("records")}
        by_term = {h: history.loc[history["horizon_days"].eq(h) & history["model"].eq(r["model"])]
                   for h, r in nodes.items()}
        output.append(comparable_series(role, ROLE_LABELS[role], role, nodes, by_term, market, registered, {}, baseline))
    return output


def dump_board(options, out: Path):
    out.write_text(json.dumps(build_board(options), ensure_ascii=False, allow_nan=False), encoding="utf-8")
