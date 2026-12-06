"""Refresh official data and publish one coherent, versioned workbench snapshot."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from backend.backtesting import ledger, market_delivery, portfolio_replay, reference_price
from backend.backtesting.business_run import run_suite
from scripts.decision_cycle import cost_scenarios, render_report
from scripts.nr_publications import source_dates
from scripts.workbench_sources import (
    DOSM, HOLIDAYS, collect_dosm, collect_events, collect_inventory, collect_numeric, fetch_exchange,
)


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
BACKTESTS = DATA / "backtests"
SEED = DATA / "clean/exchange_contracts_20261204.csv"
HISTORICAL = DATA / "clean/exchange_contracts_20261203.csv"
RUN = BACKTESTS / "nr_20261203"
NESTED = BACKTESTS / "nr_ru_nested_20261205"
FX = DATA / "clean/factors_20261203/usd_cny.csv"
WTI = DATA / "clean/factors_20261203/wti.csv"
TSR20 = DATA / "clean/pink_20261204/tsr20.csv"
LIVE = DATA / "workbench_live"
SHANGHAI = ZoneInfo("Asia/Shanghai")
TASK_NAME = "RubberPriceWorkbench-Refresh"
CADENCE = {"ecb": 12, "eia": 12, "pink": 120, "dosm": 72, "anrpc": 12, "gdacs": 8}
NAMES = {"ecb": "ECB 汇率", "eia": "EIA 原油", "pink": "世界银行月度胶价",
         "dosm": "马来西亚统计局橡胶月报", "anrpc": "ANRPC 产业公告", "gdacs": "GDACS 产区灾害",
         "inventory": "国内交易所库存与仓单",
         "exchange": "上期所 / 上期能源结算", "forecast": "冻结模型更新", "forward": "前瞻到期回填"}
SOURCE_URLS = {
    "exchange": HOLIDAYS,
    "ecb": "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/",
    "eia": "https://www.eia.gov/dnav/pet/hist/RWTCd.htm",
    "pink": "https://www.worldbank.org/en/research/commodity-markets",
    "dosm": DOSM,
    "inventory": "https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/",
    "anrpc": "https://www.anrpc.org/media/news-from-secretariat",
    "gdacs": "https://www.gdacs.org/xml/rss.xml",
}
CATCHABLE = (requests.RequestException, ValueError, RuntimeError, OSError, KeyError,
             AssertionError, TypeError, sqlite3.DatabaseError)


def read_state(root):
    path = root / "state.json"
    return json.loads(path.read_bytes()) if path.is_file() else {}


def atomic_text(path, content):
    pending = path.with_name(path.name + ".tmp")
    pending.write_text(content, encoding="utf-8")
    pending.replace(path)


def market_through(cutoff, now):
    local = now.astimezone(SHANGHAI)
    if cutoff == local.date() and local.time() < time(16):
        return cutoff - timedelta(days=1)
    return cutoff


def collect_stage(key, previous, cutoff, now, run, force):
    success = previous.get("success_at")
    if not force and success and now - datetime.fromisoformat(success) < timedelta(hours=CADENCE[key]):
        return previous
    attempt = dict(previous, attempt_at=now.isoformat())
    started = datetime.now(timezone.utc)
    try:
        target = run / key
        if key in {"ecb", "eia", "pink"}:
            result = {"series": collect_numeric(key, cutoff, target)}
        elif key == "dosm":
            result = {"series": collect_dosm(cutoff, target)}
        else:
            events, meta = collect_events(key, cutoff, now, target)
            result = {"events": events, "artifact": meta}
        return dict(attempt, success_at=started.isoformat(), status="ok", error=None, **result)
    except CATCHABLE as error:
        return dict(attempt, status="failed", error=f"{type(error).__name__}: {error}")


def fit_bundle(work, tape, live_fx, wti, tsr20):
    work.mkdir(parents=True, exist_ok=True)
    paths = {name: work / name for name in ("business", "reference", "delivery", "home_candidates")}
    run_suite(RUN, HISTORICAL, FX, paths["business"], tape, live_fx, charts=False)
    market_delivery.forecast(SimpleNamespace(run=RUN, input=HISTORICAL, live_input=tape,
        fx=FX, live_fx=live_fx, wti=wti, tsr20=tsr20, nested=NESTED, out=paths["delivery"]), charts=False)
    portfolio_replay.issue(NESTED, paths["delivery"], paths["home_candidates"], charts=False)
    reference_price.run(paths["reference"], paths["business"], paths["delivery"], NESTED)
    cost_scenarios(paths["reference"], 100., 3.).to_csv(paths["reference"] / "cost_scenarios.csv", index=False)
    metadata = json.loads((paths["reference"] / "market_snapshot.json").read_bytes())
    matches = {pd.read_csv(paths[name] / "future_nodes.csv")["origin"].unique().item()
               for name in ("business", "delivery", "home_candidates")}
    if matches != {metadata["observation_date"]}:
        raise ValueError("预测批次的行情锚不一致")
    return {**{name: str(path) for name, path in paths.items()}, "date": metadata["observation_date"]}


def advance_ledger(tape, active, new_bundle, now, root, rehearsal):
    from backend.backtesting.rolling import settlement_index
    tape_frame = pd.read_csv(tape, parse_dates=["date"])
    nr = settlement_index(tape_frame.loc[tape_frame["product"].eq("nr")])
    published = {pd.Timestamp(day): pd.Timestamp(at) for day, at in source_dates(
        json.loads(tape.with_suffix(".sources.json").read_bytes())).items()}
    db = root / "rehearsal.sqlite3" if rehearsal else DATA / "forward/nr.sqlite3"
    with sqlite3.connect(db, timeout=20) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript(ledger.SCHEMA)
        issued = 0
        if new_bundle is not None:
            path = Path(new_bundle["business"])
            forecast = pd.read_csv(path / "future_nodes.csv")
            quote = json.loads((path / "quality.json").read_bytes())
            selected = forecast.loc[forecast["adopted"] & forecast["converged"]]
            data_version = f"{quote['forecast_tape_sha256']}:{quote['forecast_fx_sha256']}"
            due_today = now.astimezone(SHANGHAI).date()
            origin = date.fromisoformat(new_bundle["date"])
            if 0 <= (due_today - origin).days <= 5 and len(selected) == 5:
                issued = ledger.record(connection, selected, "nr-v1-adaptive", data_version, now)
        settled = ledger.settle(connection, nr["index"], published, now)
        records = ledger.preview(connection)
    export = root / "prediction_ledger.csv"
    if not records.empty:
        atomic_text(export, records.to_csv(index=False))
    atomic_text(root / "rolling_metrics.csv", ledger.monitor(records).to_csv(index=False))
    if not records.empty:
        reference = Path(active["reference"]) if active else BACKTESTS / "market_reference_20261205"
        atomic_text(root / "enterprise_report.md", render_report(reference, records))
    return {"status": "ok", "issued": issued, "settled": settled, "total": len(records),
            "ledger": str(export) if not records.empty else None}


def refresh(root, cutoff, *, force=False, rehearsal=False, seed=SEED, rebuild=False):
    now = datetime.now(timezone.utc)
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(root / "refresh_lock.sqlite3", timeout=0) as connection:
        # SQLite releases the writer lock after a process crash.
        connection.execute("BEGIN IMMEDIATE")
        state = read_state(root)
        stages = state.get("stages", {})
        work = root / "runs" / now.strftime("%Y%m%dT%H%M%S%fZ")
        work.mkdir(parents=True)
        with ThreadPoolExecutor(max_workers=len(CADENCE)) as executor:
            submitted = {key: executor.submit(collect_stage, key, stages.get(key, {}), cutoff, now, work, force)
                         for key in CADENCE}
            tape = Path(state.get("tape", str(seed.resolve())))
            last = state.get("market_date")
            new_bundle = None
            market_status = "unchanged"
            try:
                tape, releases, gaps, calendar = fetch_exchange(
                    tape, market_through(cutoff, now), now, work / "exchange")
                last = pd.read_csv(tape, usecols=["date"])["date"].max()
                market_status = "partial" if gaps and releases else "failed" if gaps else "ok" if releases else "unchanged"
                stages["exchange"] = {"status": market_status, "attempt_at": now.isoformat(), "last": last,
                                      "count": len(releases), "failure": gaps, "calendar": calendar}
                if not gaps:
                    stages["exchange"]["success_at"] = now.isoformat()
            except CATCHABLE as error:
                stages["exchange"] = dict(stages.get("exchange", {}), status="failed",
                    attempt_at=now.isoformat(), error=f"{type(error).__name__}: {error}")
                market_status = "failed"
            for key, task in submitted.items():
                stages[key] = task.result()
        if last is None and tape.is_file():
            last = pd.read_csv(tape, usecols=["date"])["date"].max()
        prior_inventory = stages.get("inventory", {})
        if force or prior_inventory.get("last") != last or prior_inventory.get("status") in {"failed", "partial"}:
            try:
                inventory, errors = collect_inventory(tape, cutoff, work / "inventory")
                stages["inventory"] = {"last": last, "attempt_at": now.isoformat(),
                    "success_at": now.isoformat() if inventory else prior_inventory.get("success_at"),
                    "status": "partial" if errors else "ok",
                    "series": inventory or prior_inventory.get("series", []), "error": "; ".join(errors) or None}
            except CATCHABLE as error:
                stages["inventory"] = dict(prior_inventory, last=last, status="failed", attempt_at=now.isoformat(),
                                           error=f"{type(error).__name__}: {error}")
        active = state.get("bundle")
        if market_status in {"ok", "unchanged"} and (rebuild or last != (active or {"date": "2026-12-04"})["date"]):
            paths = {row["id"]: Path(row["cleaned"]) for stage in stages.values() for row in stage.get("series", [])}
            try:
                new_bundle = fit_bundle(work / "models", tape, paths.get("usd_cny", FX),
                                        paths.get("wti", WTI), paths.get("tsr20", TSR20))
                active = new_bundle
                stages["forecast"] = {"status": "ok", "attempt_at": now.isoformat(), "last": last}
            except CATCHABLE as error:
                stages["forecast"] = {"status": "failed", "attempt_at": now.isoformat(),
                                      "error": f"{type(error).__name__}: {error}"}
        elif market_status == "unchanged":
            stages["forecast"] = {"status": "unchanged", "attempt_at": now.isoformat(), "last": last}
        try:
            written_at = datetime.now(timezone.utc)
            forward = advance_ledger(tape, active, new_bundle, written_at, root, rehearsal)
            stages["forward"] = dict(forward, attempt_at=now.isoformat())
        except CATCHABLE as error:
            stages["forward"] = dict(stages.get("forward", {}), status="failed",
                                     attempt_at=now.isoformat(), error=f"{type(error).__name__}: {error}")
        report = {"updated_at": now.isoformat(), "cutoff": cutoff.isoformat(), "market_date": last,
                  "tape": str(tape), "bundle": active, "stages": stages, "rehearsal": rehearsal}
        serialized = json.dumps(report, indent=2, ensure_ascii=False)
        atomic_text(work / "result.json", serialized)
        atomic_text(root / "state.json", serialized)
        print(json.dumps({"market_date": last, "bundle": active and active["date"],
                          "stages": {k: v["status"] for k, v in stages.items()}}, ensure_ascii=False), flush=True)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=date.fromisoformat)
    parser.add_argument("--state-dir", type=Path, default=LIVE)
    parser.add_argument("--seed", type=Path, default=SEED)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--rehearsal", action="store_true")
    parser.add_argument("--rebuild", action="store_true", help="Reproduce a frozen batch in rehearsal")
    args = parser.parse_args()
    today = datetime.now(SHANGHAI).date()
    if (args.as_of and args.as_of != today and not args.rehearsal or args.as_of and args.as_of > today
            or args.rebuild and not args.rehearsal
            or args.state_dir.resolve() == LIVE and args.rehearsal):
        parser.error("Use a valid cutoff and a separate state directory for rehearsal")
    try:
        result = refresh(args.state_dir, args.as_of or today, force=args.force, rehearsal=args.rehearsal,
                         seed=args.seed, rebuild=args.rebuild)
    except sqlite3.OperationalError as error:
        if "locked" not in str(error):
            raise
        print("Refresh is already running.", flush=True)
        return
    if any(item["status"] in {"failed", "partial"} for item in result["stages"].values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
