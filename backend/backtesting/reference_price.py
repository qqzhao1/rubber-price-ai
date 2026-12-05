"""Convert continuous-index forecasts to explicitly anchored market reference prices."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd

from backend.backtesting import ledger


INDEX_TARGETS = {"index_endpoint", "index_mean"}
PRODUCT_NAMES = {"nr": "NR 上期能源 20 号胶", "ru": "RU 上期所天然橡胶"}
PROBABILITIES = ["p_up", "p_down", "p_flat"]
INTERVALS = ["p10", "p50", "p90", "risk_lo", "risk_hi"]


def attach_market(frame, market, date, prefix):
    long = pd.concat([market.rename(columns={f"{p}_{k}": f"{prefix}_{k}"
                    for k in ("index", "settle", "contract")})[
                        ["date", f"{prefix}_index", f"{prefix}_settle", f"{prefix}_contract"]
                    ].assign(series=p) for p in PRODUCT_NAMES], ignore_index=True)
    out = frame.merge(long.rename(columns={"date": date}), on=["series", date],
                      how="left", validate="many_to_one")
    if out[f"{prefix}_settle"].isna().any():
        raise ValueError(f"Missing official price on {date}")
    return out


def convert(frame, market):
    if not frame["target_type"].isin([*INDEX_TARGETS, "selected_settlement_cny_t"]).all():
        raise ValueError("Unknown forecast target")
    out = attach_market(frame, market, "origin", "anchor")
    index_based = out["target_type"].isin(INDEX_TARGETS)
    quoted_origin = out["anchor_index"].where(index_based, out["anchor_settle"])
    if (not np.isfinite(out["prediction"]).all() or not out["prediction"].gt(0).all()
            or not np.isfinite(quoted_origin).all() or not quoted_origin.gt(0).all()
            or not out["anchor_settle"].gt(0).all()
            or not np.allclose(out["origin_value"], quoted_origin, rtol=1e-9, atol=0)):
        raise ValueError("Forecast is invalid or its origin disagrees with the official anchor")
    multiplier = out["anchor_settle"] / out["anchor_index"]
    out["change_pct"] = 100 * (out["prediction"] / quoted_origin - 1)
    out["reference_cny_t"] = (out["prediction"] * multiplier).where(index_based)
    out["direct_selected_settle_cny_t"] = out["prediction"].where(~index_based)
    for key in INTERVALS:
        out[f"{key}_reference_cny_t"] = (out[key] * multiplier).where(index_based)
    filled = out[PROBABILITIES].notna().sum(axis=1)
    given = out.loc[filled.eq(3), PROBABILITIES]
    if (filled.isin([1, 2]).any() or not given.ge(0).all().all() or not given.le(1).all().all()
            or not np.allclose(given.sum(axis=1), 1, rtol=0, atol=1e-10)):
        raise ValueError("Invalid direction probabilities")
    bounds = out.dropna(subset=["p10", "p50", "p90"])
    if not (bounds["p10"].le(bounds["p50"]) & bounds["p50"].le(bounds["p90"])).all():
        raise ValueError("Invalid quantile order")
    return out


def paired_price_replay(predictions, market):
    keys = ["series", "family", "horizon_days", "outer_year", "origin", "due", "target"]
    endpoint = predictions.loc[predictions["target_type"].eq("index_endpoint"), keys + ["prediction"]].rename(
        columns={"prediction": "index_prediction"})
    direct = predictions.loc[predictions["target_type"].eq("selected_settlement_cny_t"),
                             keys + ["prediction", "actual"]].rename(
        columns={"prediction": "direct_cny_t", "actual": "actual_cny_t"})
    joined = endpoint.merge(direct, on=keys, validate="one_to_one")
    joined = attach_market(attach_market(joined, market, "origin", "anchor"), market, "target", "target")
    if not np.allclose(joined["actual_cny_t"], joined["target_settle"], rtol=1e-9, atol=0):
        raise ValueError("Evaluated settlement differs from the official selected contract")
    joined["mapped_cny_t"] = joined["anchor_settle"] * joined["index_prediction"] / joined["anchor_index"]
    joined["roll_between_dates"] = joined["anchor_contract"].ne(joined["target_contract"])
    group_keys = ["series", "family", "horizon_days", "outer_year"]
    frames = []
    for name, col in {"mapped": "mapped_cny_t", "direct": "direct_cny_t",
                      "naive": "anchor_settle"}.items():
        err = joined[col] - joined["actual_cny_t"]
        g = joined.assign(abs_error=err.abs(), sq_error=err ** 2,
                          ape=100 * err.abs() / joined["actual_cny_t"]).groupby(group_keys)
        stats = g.agg(n=("abs_error", "size"), mae_cny_t=("abs_error", "mean"),
                      rmse_cny_t=("sq_error", "mean"), mape_pct=("ape", "mean"),
                      roll_cases=("roll_between_dates", "sum")).reset_index()
        stats["rmse_cny_t"] = np.sqrt(stats["rmse_cny_t"])
        frames.append(stats.assign(method=name))
    scores = pd.concat(frames, ignore_index=True)
    base = scores.loc[scores["method"].eq("naive"), group_keys + ["mae_cny_t"]]
    scores = scores.merge(base.rename(columns={"mae_cny_t": "naive_mae_cny_t"}),
                          on=group_keys, validate="many_to_one")
    scores["mae_skill_pct"] = 100 * (1 - scores["mae_cny_t"] / scores["naive_mae_cny_t"].replace(0, np.nan))
    return joined, scores


def enroll_candidate(database, history, frozen_rows, digest, now):
    """Enroll the genuine current 90-day LightGBM core change in a separate version."""
    future = frozen_rows.loc[frozen_rows["series"].eq("nr") & frozen_rows["family"].eq("lightgbm_core") &
                             frozen_rows["target_type"].eq("index_endpoint") & frozen_rows["horizon_days"].eq(90)]
    if len(future) != 1:
        raise ValueError("Expected one current 90-day LightGBM core node")
    row = future.iloc[0]
    past = history.loc[history["series"].eq("nr") & history["family"].eq("lightgbm_core") &
                       history["target_type"].eq("index_endpoint") & history["horizon_days"].eq(90) &
                       history["config"].eq(row["config"]) & history["due"].le(row["origin"])].sort_values("origin").tail(52)
    if len(past) < 26:
        raise ValueError("Fewer than 26 mature same-configuration errors")
    simulations = row["prediction"] * past["actual"] / past["prediction"]
    p10, p50, p90 = np.quantile(simulations, [.1, .5, .9])
    change = simulations / row["origin_value"] - 1
    data = pd.DataFrame([{"origin": row["origin"], "due": row["due"], "horizon_days": 90,
                          "model": f"lightgbm-core:{row['config']}", "converged": True, "adopted": False,
                          "origin_index": row["origin_value"], "prediction": row["prediction"],
                          "p10": p10, "p50": p50, "p90": p90, "risk_lo": p10, "risk_hi": p90,
                          "p_up": change.gt(.01).mean(), "p_down": change.lt(-.01).mean(),
                          "p_flat": change.abs().le(.01).mean()}])
    with sqlite3.connect(database, timeout=15) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(ledger.SCHEMA)
        count = ledger.record(db, data, "nr-lightgbm-core-v1", digest, now)
        return count, ledger.preview(db)


def load_date_csv(path, dates):
    return pd.read_csv(path, dtype={key: str for key in dates})


def run(out, business, delivery, nested, db=None, export=None):
    if out.exists():
        raise FileExistsError(f"Use a new result location: {out}")
    now = datetime.now(timezone.utc)
    market = load_date_csv(business / "market_series.csv", ["date"])
    live_quality = json.loads((business / "quality.json").read_bytes())
    provenance = json.loads((delivery / "validation_manifest.json").read_bytes())
    digest = sha256(json.dumps(provenance["sha256"], sort_keys=True).encode()).hexdigest()
    old = load_date_csv(business / "future_nodes.csv", ["origin", "due"])
    old = old.rename(columns={"origin_index": "origin_value"}).assign(series="nr", target_type="index_endpoint",
                model_version="nr-v1-adaptive", status="adopted_observation",
                data_version=f"{live_quality['forecast_tape_sha256']}:{live_quality.get('forecast_fx_sha256', live_quality['fx_sha256'])}")
    old.loc[~old["adopted"], "status"] = "existing_candidate"
    frozen = load_date_csv(delivery / "future_nodes.csv", ["origin", "due"])
    forecast = frozen.assign(model=frozen["family"] + ":" + frozen["config"].astype(str),
                             model_version="nr-ru-nested-v1", data_version=digest, adopted=False,
                             status="analytical_candidate")
    history = load_date_csv(nested / "predictions.csv", ["origin", "due", "target"])
    joined, scores = paired_price_replay(history, market)
    combined = convert(pd.concat([old, forecast], ignore_index=True), market)
    combined["reference_created_at"] = now.isoformat()
    combined["forecast_issued_at"] = pd.NA
    out.mkdir(parents=True)
    if db is not None:
        count, records = enroll_candidate(db, history, frozen, digest, now)
        if export:
            records.to_csv(export, index=False)
        issued = records.loc[records["version"].eq("nr-v1-adaptive"), ["model", "origin", "due", "issued_at"]]
        original = combined["model_version"].eq("nr-v1-adaptive")
        combined.loc[original, "forecast_issued_at"] = combined.loc[original, ["model", "origin", "due"]].merge(
            issued, on=["model", "origin", "due"], how="left", validate="one_to_one")["issued_at"].to_numpy()
        candidate = records.loc[records["version"].eq("nr-lightgbm-core-v1")].tail(1)
        if not candidate.empty:
            fresh = candidate.rename(columns={"origin_index": "origin_value", "version": "model_version",
                                              "issued_at": "forecast_issued_at"}).assign(series="nr",
                                              target_type="index_endpoint", status="prospective_candidate",
                                              reference_created_at=now.isoformat())
            fresh = convert(fresh, market)
            combined = pd.concat([combined, fresh], ignore_index=True)
        records.to_csv(out / "forward_snapshot.csv", index=False)
        print(f"Forward ledger: {count} added, {len(records)} total", flush=True)
    combined.to_csv(out / "market_reference.csv", index=False)
    joined.to_csv(out / "paired_settlement_predictions.csv", index=False)
    scores.to_csv(out / "paired_settlement_metrics.csv", index=False)
    latest = market.iloc[-1]
    snapshot = {"observation_date": latest["date"], "generated_at": now.isoformat(),
                "index_base_date": market["date"].iat[0],
                "products": [{"id": p, "name": name, "settlement": latest[f"{p}_settle"],
                              "contract": latest[f"{p}_contract"], "index": latest[f"{p}_index"],
                              "index_base": market[f"{p}_index"].iat[0],
                              "change_5_sessions_pct": 100 * (latest[f"{p}_index"] / market[f"{p}_index"].iat[-6] - 1)}
                             for p, name in PRODUCT_NAMES.items()],
                "reference_rows": len(combined), "paired_rows": len(joined), "data_sha256": digest}
    (out / "market_snapshot.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(snapshot, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for argument in ("out", "business", "delivery", "nested"):
        p.add_argument(f"--{argument}", type=Path, required=True)
    p.add_argument("--ledger-db", type=Path)
    p.add_argument("--ledger-export", type=Path)
    args = p.parse_args()
    run(args.out, args.business, args.delivery, args.nested, args.ledger_db, args.ledger_export)
