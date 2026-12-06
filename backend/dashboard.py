"""Serve the local procurement dashboard and selected, verified result files."""

import argparse
from datetime import date, datetime
from zoneinfo import ZoneInfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pandas as pd

from backend.home_board import build_board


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
                             "delivery": options.delivery is not None and options.delivery.is_dir()}}


def safe_artifact(root, tail):
    if root is None:
        return None
    root = root.resolve()
    target = (root / tail).resolve()
    if target.is_relative_to(root) and target.suffix.lower() in ARTIFACT_EXTENSIONS and target.is_file():
        return target
    return None


def make_handler(options):
    mounts = {"nr": options.business, "nested": options.nested, "price": options.reference,
              "model": options.midterm_path.parent if options.midterm_path else None, "delivery": options.delivery, "calibration": options.calibration,
              "simulation": options.simulation.parent if options.simulation else None,
              "factor": options.factor_replay.parent if options.factor_replay else None,
              "candidates": options.home_candidates, "explain": options.home_explain,
              "multi-family": options.home_family_trial, "fundamentals": options.fundamentals,
              "forest-forward": options.forest_forward}
    file_links = {"ledger.csv": options.ledger, "quote.csv": options.quote_template,
                  "simulation.csv": options.simulation, "factors.csv": options.factor_metrics,
                  "model-audit.md": ROOT / "docs" / "home_model_audit.md",
                  "fundamentals.md": ROOT / "docs" / "global_fundamentals_replay.md",
                  "forest-forward.md": ROOT / "docs" / "forest_forward_90.md"}
    assets = {"/": "index.html", "/dashboard.js": "dashboard.js", "/dashboard.css": "dashboard.css",
              "/home-models.js": "home-models.js"}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = unquote(urlsplit(self.path).path)
            if path == "/api/overview":
                self.send_payload(json.dumps(overview(options), ensure_ascii=False, allow_nan=False).encode(),
                                  "application/json; charset=utf-8")
                return
            if path == "/api/model-board":
                from backend.model_catalog import build_model_catalog
                bundle = {"board": build_board(options), "catalog": build_model_catalog(options),
                          "family_trial": optional_csv(options.home_family_trial / "metrics.csv")}
                self.send_payload(json.dumps(bundle, ensure_ascii=False, allow_nan=False).encode(),
                                  "application/json; charset=utf-8")
                return
            if path in assets:
                target = STATIC / assets[path]
            elif path.startswith("/files/"):
                target = file_links.get(path[len("/files/"):])
            elif path.startswith("/artifacts/"):
                mount, _, tail = path[len("/artifacts/"):].partition("/")
                target = safe_artifact(mounts.get(mount), tail)
            else:
                target = None
            if target is None or not target.is_file():
                self.send_error(404)
                return
            kind = guess_type(target.name)[0] or "application/octet-stream"
            self.send_payload(target.read_bytes(), kind)

        def send_payload(self, payload, kind):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

    return Handler


def parser():
    cmd = argparse.ArgumentParser(description=__doc__)
    for name in ("reference", "business", "nested", "ledger"):
        cmd.add_argument(f"--{name}", required=True, type=Path)
    for name in ("midterm-metrics", "midterm-path", "simulation", "factor-metrics", "factor-replay", "quote-template", "delivery", "calibration"):
        cmd.add_argument(f"--{name}", type=Path)
    backtests = ROOT / "data" / "backtests"
    cmd.add_argument("--home-validation", type=Path, default=backtests / "nr_20261203/validation_predictions.csv")
    cmd.add_argument("--home-candidates", type=Path, default=backtests / "nr_home_portfolio_20261205")
    cmd.add_argument("--home-explain", type=Path, default=backtests / "nr_lightgbm_90_explain_20261205")
    cmd.add_argument("--home-family-trial", type=Path, default=backtests / "nr_multi_family_extended_20261206")
    cmd.add_argument("--fundamentals", type=Path, default=backtests / "nr_global_fundamentals_verified_20261206")
    cmd.add_argument("--forest-forward", type=Path, default=backtests / "nr_forest_forward_20261206")
    cmd.add_argument("--port", type=int, default=8765)
    return cmd


if __name__ == "__main__":
    arguments = parser().parse_args()
    overview(arguments)
    with ThreadingHTTPServer(("127.0.0.1", arguments.port), make_handler(arguments)) as http:
        print(f"Procurement dashboard: http://127.0.0.1:{arguments.port}", flush=True)
        http.serve_forever()
