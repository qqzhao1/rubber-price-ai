"""Matched NR replay for market, industrial, weather, comprehensive and combined models."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from backend.backtesting.business_run import load_run
from backend.backtesting.candidates import Candidate, regressor, weekly_history
from backend.backtesting.experiment import checksum
from backend.backtesting.fundamental_features import (driver_blocks, driver_spec, normalized, release_panel,
                                                      seasonal_index, timeline)
from backend.backtesting.fundamental_metrics import distributions, score
from backend.backtesting.lightgbm_explain import known_features, training_at
from backend.backtesting.multifactor import factor_groups, targets
from backend.backtesting.rolling import MIN_TRAIN, settlement_index


HORIZONS = (30, 60, 90)
MEMBERS = ("Naive", "A_market", "B_industry", "C_climate_season", "E15_all")
EXPERIMENTS = {
    "E05": "oil", "E06": "inventory", "E07": "supply", "E08": "demand", "E09": "vehicle_tire",
    "E10": "climate", "E11": "season", "E12": "trade", "E13": "macro", "E14": "news",
}
RANGE = {"train_years": 3, "min_train": MIN_TRAIN, "warmup": "2023-01-01"}


@dataclass(frozen=True)
class Model:
    fields: tuple
    estimator: str = "ridge"
    sampling: str = "weekly"


def make_model(key):
    if key in ("ridge", "distributed_lag"):
        return make_pipeline(StandardScaler(), Ridge(alpha=30))
    if key == "elasticnet":
        return regressor(Candidate(key, .15))
    if key == "random_forest":
        return regressor(Candidate(key, 2))
    if key == "lightgbm":
        return regressor(Candidate(key, 3))
    raise ValueError(f"Unknown estimator {key}")


def model_specs(groups, scope):
    base = factor_groups("nr")
    own = base["own"]
    ru = base["peer_fx"][5:8]
    curve = base["core"][10:]
    # The legacy ECB observations come from a latest-vintage download. Preserve
    # that benchmark in sensitivity only until day-by-day vintage evidence exists.
    quote_features = base["core"] if scope == "sensitivity" else own + ru + curve
    market = quote_features + ["volume_nr_20", "open_interest_nr_20", "volume_ru_20", "open_interest_ru_20"]
    industry = sum((groups.get(g, []) for g in ("supply", "demand", "inventory", "vehicle_tire", "trade")), [])
    climate = groups.get("climate", []) + groups["season"]
    all_drivers = sum(groups.values(), [])
    profiles = {
        "E01": own, "E02": own + ru, "E03": own + ru + curve,
        "A_market": market, "C_climate_season": climate, "E15_all": market + all_drivers,
        "E18_market_climate": market + climate,
    }
    if industry:
        profiles["B_industry"] = industry
        profiles["E18_industry_climate"] = industry + climate
    blocked = {}
    if scope == "sensitivity":
        profiles["E04"] = quote_features
    else:
        blocked["E04"] = "ECB historical first vintages unverified; archived close schedule alone is insufficient"
    for experiment, group in EXPERIMENTS.items():
        fields = groups.get(group)
        if not fields:
            blocked[experiment] = f"no eligible {group} series for this evidence scope and coverage"
            continue
        profiles[experiment + "_" + group] = market + fields
    for group, fields in groups.items():
        profiles["E16_without_" + group] = market + [x for x in all_drivers if x not in fields]
        profiles["E17_" + group] = fields
    output = {name: Model(tuple(cols)) for name, cols in profiles.items()}
    for label in ("A_market", "B_industry", "C_climate_season", "E15_all"):
        if label in output:
            output[label + "_lightgbm"] = Model(output[label].fields, "lightgbm")
    output["E15_elasticnet"] = Model(output["E15_all"].fields, "elasticnet")
    output["E15_random_forest"] = Model(output["E15_all"].fields, "random_forest")
    output["A_rf_weekly"] = Model(tuple(quote_features), "random_forest")
    output["A_rf_daily"] = Model(tuple(quote_features), "random_forest", "daily")
    # Fixed low-frequency distributed lag: 60% last-month change and 40%
    # average of the last three monthly changes, all from the same available vintage.
    monthly = [field[:-3] for field in all_drivers if field.endswith("_m1") and field[:-3] + "_m3" in all_drivers]
    if monthly:
        non_monthly = [c for c in all_drivers if not c.endswith(("_m1", "_m3"))]
        output["E15_distributed_lag"] = Model(tuple(market + non_monthly + [c + "_dl" for c in monthly]), "distributed_lag")
    return output, blocked


def market_inputs(options):
    _, tape, _, _, _, _ = load_run(options.run, options.archived_tape, options.fx)
    latest = pd.read_csv(options.tape, parse_dates=["date"])
    prefix = latest.loc[latest["date"].le(tape["date"].max())].reset_index(drop=True)
    pd.testing.assert_frame_equal(tape, prefix)
    nr, ru = (settlement_index(latest.loc[latest["product"].eq(name)]) for name in ("nr", "ru"))
    frame = known_features(latest, nr, ru, options.fx)
    for series in ("nr", "ru"):
        aggregated = latest.loc[latest["product"].eq(series)].groupby("date")[["volume", "open_interest"]].sum()
        for column in aggregated:
            frame[f"{column}_{series}_20"] = np.log1p(aggregated[column]).diff(20)
    return nr, frame


def scope_inputs(data, dates, scope):
    subset = timeline(data, scope)
    spec = driver_spec(subset["series_id"].unique())
    panel, release = release_panel(subset, dates, spec)
    reference = panel.loc["2021-01-01":"2024-12-31"]
    density = reference.notna().mean()
    # Gate on coverage observed before either historical evaluation fold.
    supported = density[density >= .65].index
    panel = panel.loc[:, supported]
    mapped = driver_blocks(panel, spec)
    for field in panel.columns:
        if field.endswith("_m1") and field[:-3] + "_m3" in supported:
            panel[field[:-3] + "_dl"] = .6 * panel[field] + (.4 / 3) * panel[field[:-3] + "_m3"]
    season = seasonal_index(dates)
    mapped["season"] = list(season)
    return panel.join(season), release, mapped, density


def daily_targets(series, horizon):
    idx = series.index
    due = idx + pd.Timedelta(days=horizon)
    latest = idx.searchsorted(due, side="right") - 1
    safe = (due <= idx[-1]) & (latest > np.arange(len(idx)))
    index, actual = series.loc[idx[safe]].to_numpy(), series.iloc[latest[safe]].to_numpy()
    return pd.DataFrame({"due": due[safe], "target": idx[latest[safe]],
                         "origin_value": index, "actual": actual, "return": np.log(actual / index)}, index=idx[safe])


def mase_scale(nr, origin):
    history, _ = weekly_history(nr, nr["index"], origin, RANGE["train_years"])
    return np.abs(np.diff(np.exp(history))).mean()


def predict_set(matrix, models, weekly, daily, nr, h, origin, scope, missing_policy):
    train = {"weekly": training_at(weekly, origin), "daily": training_at(daily, origin)}
    if len(train["weekly"]) < MIN_TRAIN or origin not in matrix.index:
        return []
    spot = nr.at[origin, "index"]
    records = []
    tags = {"scope": scope, "horizon_days": h, "origin": origin, "due": origin + pd.Timedelta(days=h),
            "origin_index": spot, "mase_scale": mase_scale(nr, origin)}
    for name, model in {"Naive": Model(()), **models}.items():
        sample = train[model.sampling]
        fields = list(model.fields)
        start = perf_counter()
        if fields:
            estimator = make_model(model.estimator)
            if missing_policy == "training_median":
                imputer = SimpleImputer(strategy="median", add_indicator=True,
                                        keep_empty_features=True).set_output(transform="pandas")
                estimator = make_pipeline(imputer, estimator)
            estimator.fit(sample[fields], 100 * sample["return"])
            trained = perf_counter()
            forecast = spot * np.exp(estimator.predict(matrix.loc[[origin], fields])[0] / 100)
        else:
            forecast = spot
            trained = perf_counter()
        records.append({**tags, "model": name, "prediction": forecast, "n_train": len(sample),
                        "last_train_due": sample["due"].max(), "training_first": sample.index.min(),
                        "training_last": sample.index.max(), "fit_ms": 1000 * (trained - start),
                        "predict_ms": 1000 * (perf_counter() - trained)})
    if not all(r["last_train_due"] <= origin and np.isfinite(r["prediction"]) and r["prediction"] > 0 for r in records):
        raise ValueError("Future information or nonpositive price in model fit")
    return records


def combine(records, matured):
    by_name = {r["model"]: r for r in records}
    members = [k for k in MEMBERS if k in by_name]
    history = pd.DataFrame(r for r in matured if r["model"] in members and r["due"] <= records[0]["origin"])
    avg = np.ones(len(members)) / len(members)
    weight = avg
    used = 0
    origin = records[0]["origin"]
    if not history.empty:
        known = history.sort_values("origin")
        losses = known.assign(loss=(known["actual"] - known["prediction"]).abs())
        pivot = losses.pivot(index="origin", columns="model", values="loss").reindex(columns=members).dropna().tail(26)
        used = len(pivot)
        if used >= 12:
            inv = 1 / np.maximum(pivot.mean().to_numpy(), 1e-6)
            weight = inv / inv.sum()
    values = [by_name[c]["prediction"] for c in members]
    return [dict(records[0], model=name, prediction=float(coefficients @ values), weight_n=used,
                 weights=json.dumps(dict(zip(members, coefficients))))
            for name, coefficients in (("E19_equal", avg), ("E19_error_weighted", weight))]


def evaluate(options, nr, market, observations, scope):
    factors, availability, groups, coverage = scope_inputs(observations, market.index, scope)
    models, blocked = model_specs(groups, scope)
    if options.only_linear:
        models = {name: model for name, model in models.items() if model.estimator in ("ridge", "distributed_lag")}
    fields = list(dict.fromkeys(c for profile in models.values() for c in profile.fields))
    mask = market.join(factors)[fields]
    required = [f for f in fields if f in market] if options.missing_policy == "training_median" else fields
    common = mask.dropna(subset=required)
    archive = pd.read_csv(options.archive, parse_dates=["origin", "due", "target"])
    archive = archive.loc[archive["family"].eq("naive") & archive["series"].eq("nr") &
                          archive["target_type"].eq("index_endpoint")]
    records, futures = [], []
    for h in HORIZONS:
        weekly = targets(nr["index"], h).join(common, how="inner")
        daily = daily_targets(nr["index"], h).join(common, how="inner")
        selected = archive.loc[archive["horizon_days"].eq(h)].set_index("origin", verify_integrity=True)
        history = []
        for origin, row in weekly.loc[RANGE["warmup"]:].iterrows():
            if origin.year >= 2025:
                if origin not in selected.index:
                    continue
                ref = selected.loc[origin]
                if row["due"] != ref["due"] or row["target"] != ref["target"] or not np.isclose(row["actual"], ref["actual"], rtol=1e-10):
                    raise ValueError(f"Archive outcome mismatch at {origin}, {h}")
            current = predict_set(common, models, weekly, daily, nr, h, origin, scope, options.missing_policy)
            if not current:
                continue
            current += combine(current, history)
            history.extend(dict(r, actual=row["actual"], target=row["target"]) for r in current)
        latest = nr.index[-1]
        forecast = predict_set(common, models, weekly, daily, nr, h, latest, scope, options.missing_policy)
        if forecast:
            forecast += combine(forecast, history)
            futures.extend(forecast)
        records.extend(history)
        print(f"{scope} {h} days: {len(history)} rows including calibration warm-up", flush=True)
    if not records:
        raise ValueError(f"No forecasts in {scope}; check coverage of complete-case matrix")
    outcomes = distributions(pd.DataFrame(records + futures))
    current = outcomes.loc[outcomes["actual"].isna()].assign(settlement_cny_t=nr["settle"].iat[-1],
                                                            issue_status="research_snapshot")
    current["reference_cny_t"] = current["settlement_cny_t"] * current["prediction"] / current["origin_index"]
    for key in ("p10", "p30", "p50", "p70", "p90"):
        if key in current:
            current[key + "_cny_t"] = current["settlement_cny_t"] * current[key] / current["origin_index"]
    observed = outcomes.dropna(subset=["actual"])
    observed.to_csv(options.out / f"{scope}_predictions.csv", index=False)
    current.to_csv(options.out / f"{scope}_future.csv", index=False)
    score(observed).to_csv(options.out / f"{scope}_metrics.csv", index=False)
    pd.DataFrame({"eligible_feature": availability.columns,
                  "pre2025_coverage": coverage.reindex(availability.columns).values,
                  "used": availability.columns.isin(fields)}).to_csv(options.out / f"{scope}_coverage.csv", index=False)
    availability.to_csv(options.out / f"{scope}_availability.csv")
    mask.to_csv(options.out / f"{scope}_features.csv")
    metadata = {name: vars(model) for name, model in models.items()}
    return {"groups": groups, "models": metadata, "blocked": blocked, "eligible_dates": len(common),
            "raw_dates": len(mask), "train_policy": RANGE, "benchmark": "NR index endpoint after H calendar days",
            "missing_policy": options.missing_policy,
            "historical_start": str(observed["origin"].min().date()), "future_nodes": len(current)}


def matched_scopes(output):
    names = ("strict", "sensitivity")
    predictions = [pd.read_csv(output / f"{name}_predictions.csv", parse_dates=["origin", "due", "target"])
                   for name in names]
    keys = ["horizon_days", "origin", "due", "target"]
    baselines = [p.loc[p["model"].eq("Naive"), keys + ["actual"]] for p in predictions]
    pairs = baselines[0].merge(baselines[1], on=keys, suffixes=("", "_sensitivity"), validate="one_to_one")
    if pairs.empty or not np.allclose(pairs["actual"], pairs["actual_sensitivity"], rtol=1e-10):
        raise ValueError("Inconsistent or absent overlapping outcomes between scopes")
    comparable = pd.concat([p.merge(pairs[keys], on=keys, how="inner", validate="many_to_one") for p in predictions])
    score(comparable).to_csv(output / "scope_common_origins_metrics.csv", index=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name, default in {
        "run": "data/backtests/nr_20261203", "archived-tape": "data/clean/exchange_contracts_20261203.csv",
        "tape": "data/clean/exchange_contracts_20261204.csv", "fx": "data/clean/factors_20261203/usd_cny.csv",
        "archive": "data/backtests/nr_ru_nested_20261205/predictions.csv",
    }.items():
        parser.add_argument(f"--{name}", type=Path, default=Path(default))
    parser.add_argument("--observations", type=Path, action="append", required=True)
    parser.add_argument("--scope", choices=("strict", "sensitivity"), action="append", required=True)
    parser.add_argument("--missing-policy", choices=("complete_case", "training_median"), default="complete_case")
    parser.add_argument("--only-linear", action="store_true", help="Fit linear variants and their fusion only")
    parser.add_argument("--out", type=Path, required=True)
    options = parser.parse_args()
    nr, market = market_inputs(options)
    observations = pd.concat([normalized(p) for p in options.observations], ignore_index=True)
    options.out.mkdir(parents=True, exist_ok=False)
    with threadpool_limits(limits=1):
        runs = {scope: evaluate(options, nr, market, observations, scope) for scope in options.scope}
    if set(options.scope) == {"strict", "sensitivity"}:
        matched_scopes(options.out)
    manifest = {"scope": runs, "market": {"from": str(nr.index[0].date()), "through": str(nr.index[-1].date()),
                "sessions": len(nr), "latest_contract": nr["contract"].iat[-1]},
                "sha256": {str(path): checksum(path) for path in [options.tape, options.fx, options.archive, *options.observations]},
                "settings": {"ridge_alpha": 30, "random_forest_size": 35, "random_forest_depth": 2,
                             "random_forest_min_leaf": 8, "lightgbm_leaves": 3, "lightgbm_trees": 35,
                             "lightgbm_learning_rate": .05, "elasticnet_alpha": .15, "seed": 42}}
    (options.out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    from backend.backtesting.fundamental_plots import render

    render(options.out, runs, nr)


if __name__ == "__main__":
    main()
