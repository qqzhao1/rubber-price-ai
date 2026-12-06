"""Extend a completed NR forecast run without rewriting its archived predictions."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

from backend.backtesting.candidates import registry
from backend.backtesting.experiment import available_fx, calibrate, checksum, fit_origin
from backend.backtesting.risk import adaptive_intervals, risk_scores
from backend.backtesting.rolling import HORIZONS, features, settlement_index, weekly_samples
from backend.backtesting.visuals import draw, point_scores


def load_run(run, tape_path, fx_path):
    conf = json.loads((run / "config.json").read_bytes())
    for path, key in ((tape_path, "tape_sha256"), (fx_path, "fx_sha256")):
        if checksum(path) != conf[key]:
            raise ValueError(f"Input checksum differs from archived run: {path}")
    tape = pd.read_csv(tape_path, parse_dates=["date"])
    nr, ru = (settlement_index(tape[tape["product"].eq(p)]) for p in ("nr", "ru"))
    if not nr.index.equals(ru.index):
        raise ValueError("NR and RU calendars differ")
    quotes = pd.read_csv(fx_path, parse_dates=["observation_date", "available_date"])
    fx, age = available_fx(quotes, nr.index)
    frame = features(nr, ru)
    for lag in (5, 20):
        frame[f"fx_ret_{lag}"] = np.log(fx).diff(lag)
    frame["fx_age_days"] = age
    return conf, tape, nr, ru, fx, frame


def run_suite(run, tape_path, fx_path, out, live_path=None, live_fx_path=None, *, charts=True):
    conf, tape, nr, ru, fx, frame = load_run(run, tape_path, fx_path)
    cols = ["origin", "due", "target"]
    raw_val = pd.read_csv(run / "validation_predictions.csv", parse_dates=cols)
    raw_test = pd.read_csv(run / "test_predictions.csv", parse_dates=cols)
    keys = ["horizon_days", "model", "origin"]
    history = pd.concat([raw_val, raw_test], ignore_index=True)
    if history.duplicated(keys).any() or raw_val["due"].max() >= raw_test["origin"].min():
        raise ValueError("Archived evaluation rows are not temporally isolated")
    slate = json.loads((run / "validation_selection.json").read_bytes())["tested"]
    definitions = registry()
    for name, saved in conf["candidates"].items():
        current = definitions[name]
        if (current.family, current.parameter, list(current.columns)) != (
                saved["family"], saved["parameter"], saved["columns"]):
            raise ValueError(f"Archived candidate configuration changed: {name}")
    live_nr, live_ru = nr, ru
    live_fx, live_frame = fx, frame
    if live_path is not None:
        live = pd.read_csv(live_path, parse_dates=["date"])
        prefix = live.loc[live["date"].le(tape["date"].max())].reset_index(drop=True)
        pd.testing.assert_frame_equal(tape, prefix)
        live_nr, live_ru = (settlement_index(live[live["product"].eq(p)]) for p in ("nr", "ru"))
        if not live_nr.index.equals(live_ru.index):
            raise ValueError("Live NR and RU calendars differ")
        quotes = pd.read_csv(live_fx_path or fx_path, parse_dates=["observation_date", "available_date"])
        live_fx, age = available_fx(quotes, live_nr.index)
        live_frame = features(live_nr, live_ru)
        for lag in (5, 20):
            live_frame[f"fx_ret_{lag}"] = np.log(live_fx).diff(lag)
        live_frame["fx_age_days"] = age
    samples = {h: weekly_samples(live_nr, live_frame, h) for h in HORIZONS}
    with threadpool_limits(limits=1):
        future = fit_origin(live_nr, live_fx, live_frame, samples, live_nr.index[-1],
                            {int(h): names for h, names in slate.items()},
                            conf["window_years"], definitions)
    latest = calibrate(future, history)
    adapted = adaptive_intervals(history, latest, live_frame["nr_vol_20"])
    history_scores = adapted[adapted["split"].eq("test")].sort_values(keys)
    future_scores = adapted[adapted["actual_index"].isna()].drop(columns=["actual_index", "target", "split", "regime"])
    chosen = pd.read_csv(run / "model_selection.csv").set_index("horizon_days")["forecast_model"]
    future_scores["adopted"] = future_scores["model"].eq(future_scores["horizon_days"].map(chosen))
    status = risk_scores(history_scores)
    quality = {
        "settlement_rows": len(tape), "trading_sessions": len(nr),
        "validation_rows": len(raw_val), "replay_rows": len(raw_test),
        "validation_configs": raw_val.model.nunique(), "replay_models": raw_test.family.nunique(),
        "latest_nodes": len(future_scores), "first_session": str(nr.index[0].date()),
        "last_session": str(nr.index[-1].date()), "forecast_session": str(live_nr.index[-1].date()),
        "forecast_tape_sha256": checksum(live_path or tape_path),
        "forecast_fx_sha256": checksum(live_fx_path or fx_path), "duplicate_keys": int(tape.duplicated(["date", "contract"]).sum()),
        "invalid_settlements": int((~tape["settle"].gt(0)).sum()),
        "max_fx_age_days": int(frame["fx_age_days"].max()), "status": "historical_replay",
        "tape_sha256": conf["tape_sha256"], "fx_sha256": conf["fx_sha256"],
    }
    out.mkdir(parents=True, exist_ok=False)
    point = point_scores(raw_test)
    point.to_csv(out / "point_metrics.csv", index=False)
    history_scores.to_csv(out / "replay_predictions.csv", index=False)
    status.to_csv(out / "interval_comparison.csv", index=False)
    future_scores.to_csv(out / "future_nodes.csv", index=False)
    pd.DataFrame({"nr_index": live_nr["index"], "ru_index": live_ru["index"], "nr_settle": live_nr["settle"],
                  "ru_settle": live_ru["settle"], "nr_contract": live_nr["contract"], "ru_contract": live_ru["contract"]}).to_csv(
                      out / "market_series.csv")
    (out / "quality.json").write_text(json.dumps(quality, indent=2), encoding="utf-8")
    (out / "source_run_config.json").write_text(json.dumps(conf, indent=2), encoding="utf-8")
    if charts:
        draw(history_scores, future_scores, live_nr, point, status, out)
    print(json.dumps(quality), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--fx", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--live-input", type=Path, help="Optional append-only exchange tape for issuance.")
    parser.add_argument("--live-fx", type=Path, help="Optional newer verified ECB snapshot for issuance.")
    args = parser.parse_args()
    if args.live_fx and not args.live_input:
        parser.error("--live-fx requires --live-input")
    run_suite(args.run, args.input, args.fx, args.out, args.live_input, args.live_fx)
