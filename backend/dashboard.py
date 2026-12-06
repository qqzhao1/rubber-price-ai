"""Serve the local procurement dashboard and selected, verified result files."""

import argparse
from copy import copy
from datetime import date, datetime
from zoneinfo import ZoneInfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from mimetypes import guess_type
from pathlib import Path
import os
import subprocess
import sys
from threading import Lock
from urllib.parse import unquote, urlsplit

import pandas as pd

from backend.home_board import build_board
from scripts.refresh_workbench import CADENCE, LIVE, NAMES, SOURCE_URLS, read_state


ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "frontend" / "decision"
HORIZONS = (7, 14, 30, 60, 90)
ARTIFACT_EXTENSIONS = {".csv", ".html", ".json", ".png", ".svg", ".md"}


def optional_csv(path):
    if path is None or not path.is_file() or path.stat().st_size == 0:
        return []
    return json.loads(pd.read_csv(path).to_json(orient="records", force_ascii=False))


def overview(options):
    result = options.reference
    market = pd.read_csv(options.business / "market_series.csv").tail(150)
    columns = ["series", "model", "model_version", "target_type", "status", "horizon_days", "origin", "due",
               "forecast_issued_at", "prediction", "change_pct", "reference_cny_t", "direct_selected_settle_cny_t",
               "p10_reference_cny_t", "p50_reference_cny_t", "p90_reference_cny_t", "risk_lo_reference_cny_t",
               "risk_hi_reference_cny_t", "p_up", "p_down", "p_flat"]
    reference = pd.read_csv(result / "market_reference.csv", usecols=columns)
    forward = pd.read_csv(options.ledger)
    observed = forward["evaluation"].eq("settled")
    snapshot = json.loads((result / "market_snapshot.json").read_bytes())
    market_age = (datetime.now(ZoneInfo("Asia/Shanghai")).date() - date.fromisoformat(snapshot["observation_date"])).days
    industry = getattr(options, "fundamentals", None)
    research = industry / "manifest.json" if industry else None
    research_data = json.loads(research.read_bytes()) if research and research.is_file() else {}
    releases = industry / "strict_availability.csv" if industry else None
    release_rows = pd.read_csv(releases).tail(1) if releases and releases.is_file() and research_data else pd.DataFrame()
    latest_releases = json.loads(release_rows.to_json(orient="records")) if not release_rows.empty else []
    forest = getattr(options, "forest_forward", None)
    return {"market": snapshot, "market_age_days": market_age,
            "market_history": json.loads(market.to_json(orient="records")),
            "reference": json.loads(reference.to_json(orient="records", force_ascii=False)),
            "price_metrics": optional_csv(result / "paired_settlement_metrics.csv"),
            "interval_metrics": optional_csv(options.business / "interval_comparison.csv"),
            "nested_metrics": optional_csv(options.nested / "metrics.csv"),
            "blend_metrics": optional_csv(getattr(options, "blend_lab", None) / "metrics.csv"
                                          if getattr(options, "blend_lab", None) else None),
            "midterm_metrics": optional_csv(options.midterm_metrics),
            "midterm_path": optional_csv(options.midterm_path),
            "midterm_path_file": options.midterm_path.name if options.midterm_path else None,
            "recursive_chart": bool(options.midterm_path and (options.midterm_path.parent / "recursive_90day.svg").is_file()),
            "simulation_chart": bool(options.simulation and (options.simulation.parent / "policy_comparison.svg").is_file()),
            "external_factors": optional_csv(options.factor_metrics),
            "fundamental_evidence": {"scope": research_data.get("scope"), "market": research_data.get("market"),
                                     "available": latest_releases[0] if latest_releases else {},
                                     "forest": bool(forest and (forest / "issuance.json").is_file())},
            "factor_replay": optional_csv(options.factor_replay),
            "calibration": optional_csv(options.calibration / "interval_metrics.csv" if options.calibration else None),
            "simulation": optional_csv(options.simulation),
            "forward": {"records": len(forward), "settled": int(observed.sum()), "pending": int((~observed).sum()),
                        "latest": json.loads(forward[["origin", "due", "model", "version", "evaluation",
                                                      "actual_index", "issued_at"]].to_json(orient="records"))},
            "capabilities": {"quote_template": options.quote_template is not None and options.quote_template.is_file(),
                             "delivery": options.delivery is not None and options.delivery.is_dir(),
                             "current_delivery_plots": bool(options.delivery and (options.delivery / "plots").is_dir())}}


def safe_artifact(root, tail):
    if root is None:
        return None
    root = root.resolve()
    target = (root / tail).resolve()
    if target.is_relative_to(root) and target.suffix.lower() in ARTIFACT_EXTENSIONS and target.is_file():
        return target
    return None


def active_options(options, state):
    resolved = copy(options)
    if state.get("bundle"):
        for name in ("business", "reference", "delivery", "home_candidates"):
            setattr(resolved, name, Path(state["bundle"][name]))
    exported = state.get("stages", {}).get("forward", {}).get("ledger")
    if exported and Path(exported).is_file():
        resolved.ledger = Path(exported)
    return resolved


def collection_summary(root, running=False):
    state = read_state(root)
    stages = state.get("stages", {})
    now = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    cards, events, jobs = [], [], []
    for key, name in NAMES.items():
        stage = stages.get(key, {})
        jobs.append({"id": key, "name": name, "status": "running" if running else stage.get("status", "pending"),
                     **{field: stage.get(field) for field in ("attempt_at", "success_at", "last", "count", "issued",
                                                              "settled", "total")},
                     "cadence_hours": CADENCE.get(key),
                     "source": SOURCE_URLS.get(key), "error": stage.get("error") or
                     "; ".join(f"{problem['session']} {', '.join(problem['feeds'])}"
                              for problem in stage.get("failure", []))})
        for row in stage.get("series", []):
            entry = {k: v for k, v in row.items() if k not in ("raw", "cleaned")}
            entry["stage"] = key
            entry["stale"] = (now - date.fromisoformat(row["period_end"])).days > row["stale_after_days"]
            cards.append(entry)
        events.extend(stage.get("events", []))
    schedule = root / "schedule.json"
    return {"updated_at": state.get("updated_at"), "market_date": state.get("market_date"),
            "bundle_date": (state.get("bundle") or {}).get("date"),
            "running": running, "jobs": jobs, "series": cards,
            "events": sorted(events, key=lambda row: row["published_at"], reverse=True),
            "schedule": json.loads(schedule.read_bytes()) if schedule.is_file() else None}


def collection_download(root, ident, kind):
    for key, stage in read_state(root).get("stages", {}).items():
        rows = stage.get("series", []) + ([dict(stage["artifact"], id=key)] if stage.get("artifact") else [])
        for row in rows:
            if row["id"] == ident and kind in ("raw", "cleaned"):
                target = Path(row[kind]).resolve()
                if target.is_relative_to(root.resolve()) and target.is_file():
                    return target
    return None


def make_handler(options):
    mounts = {"nr": options.business, "nested": options.nested, "price": options.reference,
              "model": options.midterm_path.parent if options.midterm_path else None, "delivery": options.delivery, "calibration": options.calibration,
              "simulation": options.simulation.parent if options.simulation else None,
              "factor": options.factor_replay.parent if options.factor_replay else None,
              "candidates": options.home_candidates, "explain": options.home_explain,
              "multi-family": options.home_family_trial, "fundamentals": options.fundamentals,
              "forest-forward": options.forest_forward, "blend": options.blend_lab}
    file_links = {"ledger.csv": options.ledger, "quote.csv": options.quote_template,
                  "simulation.csv": options.simulation, "factors.csv": options.factor_metrics,
                  "model-audit.md": ROOT / "docs" / "home_model_audit.md",
                  "fundamentals.md": ROOT / "docs" / "global_fundamentals_replay.md",
                  "forest-forward.md": ROOT / "docs" / "forest_forward_90.md",
                  "research.md": ROOT / "docs" / "research_references.md",
                  "iteration.md": ROOT / "docs" / "workbench_iteration.md"}
    assets = {"/": "index.html", "/dashboard.js": "dashboard.js", "/dashboard.css": "dashboard.css",
              "/home-models.js": "home-models.js", "/collection.js": "collection.js"}
    refresh_dir = options.refresh_dir
    refresh_process = None
    process_lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def json_response(self, document, status=200):
            self.send_payload(json.dumps(document, ensure_ascii=False, allow_nan=False).encode(),
                              "application/json; charset=utf-8", status)

        def do_POST(self):
            nonlocal refresh_process
            if self.path != "/api/collection/run":
                self.send_error(404)
                return
            expected = f"http://127.0.0.1:{self.server.server_port}"
            if self.headers.get("Origin") != expected or self.headers.get("X-Workbench-Action") != "refresh":
                self.send_error(403)
                return
            with process_lock:
                if refresh_process is not None and refresh_process.poll() is None:
                    return self.json_response({"status": "running"}, 202)
                refresh_dir.mkdir(parents=True, exist_ok=True)
                try:
                    with (refresh_dir / "scheduler.log").open("ab") as log:
                        refresh_process = subprocess.Popen(
                            [sys.executable, "-X", "utf8", "-u", "-m", "scripts.refresh_workbench",
                             "--state-dir", str(refresh_dir), "--force"], cwd=ROOT, stdout=log,
                            stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                except OSError as error:
                    return self.json_response({"status": "failed", "message": str(error)}, 500)
            self.json_response({"status": "started"}, 202)

        def do_GET(self):
            path = unquote(urlsplit(self.path).path)
            if path == "/api/collection":
                return self.json_response(collection_summary(
                    refresh_dir, refresh_process is not None and refresh_process.poll() is None))
            if path.startswith("/sources/"):
                ident, _, kind = path[len("/sources/"):].partition("/")
                downloaded = collection_download(refresh_dir, ident, kind)
                if downloaded is None:
                    self.send_error(404)
                    return
                self.send_payload(downloaded.read_bytes(), "application/octet-stream",
                                  download=downloaded.name)
                return
            active = active_options(options, read_state(refresh_dir))
            if path == "/api/overview":
                self.json_response(overview(active))
                return
            if path == "/api/model-board":
                from backend.model_catalog import build_model_catalog
                bundle = {"board": build_board(active), "catalog": build_model_catalog(active),
                          "family_trial": optional_csv(options.home_family_trial / "metrics.csv")}
                self.send_payload(json.dumps(bundle, ensure_ascii=False, allow_nan=False).encode(),
                                  "application/json; charset=utf-8")
                return
            if path in assets:
                target = STATIC / assets[path]
            elif path.startswith("/files/"):
                name = path[len("/files/"):]
                target = active.ledger if name == "ledger.csv" else file_links.get(name)
            elif path.startswith("/artifacts/"):
                mount, _, tail = path[len("/artifacts/"):].partition("/")
                current = {"nr": active.business, "price": active.reference, "delivery": active.delivery,
                           "candidates": active.home_candidates}.get(mount)
                target = safe_artifact(current, tail)
                if target is None and (mount not in ("nr", "price", "delivery", "candidates")
                                       or tail.startswith("plots/") or tail == "index.html"
                                       or current == mounts.get(mount)):
                    target = safe_artifact(mounts.get(mount), tail)
            else:
                target = None
            if target is None or not target.is_file():
                self.send_error(404)
                return
            kind = guess_type(target.name)[0] or "application/octet-stream"
            self.send_payload(target.read_bytes(), kind)

        def send_payload(self, payload, kind, status=200, download=None):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{download}"')
            self.end_headers()
            self.wfile.write(payload)

    return Handler


def parser():
    cmd = argparse.ArgumentParser(description=__doc__)
    backtests = ROOT / "data" / "backtests"
    defaults = {
        "reference": backtests / "market_reference_20261205",
        "business": backtests / "nr_business_live_20261205",
        "nested": backtests / "nr_ru_nested_20261205",
        "ledger": ROOT / "data/forward/prediction_ledger.csv",
        "delivery": backtests / "nr_ru_delivery_20261205",
        "midterm-metrics": backtests / "nr_recursive_path_20261205/metrics.csv",
        "midterm-path": backtests / "nr_recursive_path_20261205/future_paths.csv",
        "simulation": backtests / "procurement_scenarios_20261205/metrics.csv",
        "factor-metrics": ROOT / "data/clean/driver_archive_20261205/coverage.csv",
        "factor-replay": backtests / "nr_factor_sensitivity_20261205/metrics.csv",
        "quote-template": ROOT / "templates/10cv_quotes.csv",
        "calibration": backtests / "nr_calibration_20261205",
        "blend-lab": backtests / "nr_frozen_blend_20261207",
    }
    for name, default in defaults.items():
        cmd.add_argument(f"--{name}", type=Path, default=default)
    cmd.add_argument("--home-validation", type=Path, default=backtests / "nr_20261203/validation_predictions.csv")
    cmd.add_argument("--home-candidates", type=Path, default=backtests / "nr_home_portfolio_20261205")
    cmd.add_argument("--home-explain", type=Path, default=backtests / "nr_lightgbm_90_explain_20261205")
    cmd.add_argument("--home-family-trial", type=Path, default=backtests / "nr_multi_family_extended_20261206")
    cmd.add_argument("--fundamentals", type=Path, default=backtests / "nr_global_fundamentals_verified_20261206")
    cmd.add_argument("--forest-forward", type=Path, default=backtests / "nr_forest_forward_20261206")
    cmd.add_argument("--port", type=int, default=8765)
    cmd.add_argument("--refresh-dir", type=Path, default=LIVE)
    return cmd


if __name__ == "__main__":
    arguments = parser().parse_args()
    overview(active_options(arguments, read_state(arguments.refresh_dir)))
    with ThreadingHTTPServer(("127.0.0.1", arguments.port), make_handler(arguments)) as http:
        print(f"Procurement dashboard: http://127.0.0.1:{arguments.port}", flush=True)
        http.serve_forever()
