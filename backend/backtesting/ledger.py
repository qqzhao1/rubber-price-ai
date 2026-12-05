"""Append real-time estimates and settle them separately in a local SQLite ledger."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd


SCHEMA = """
CREATE TABLE IF NOT EXISTS forecast (
 id INTEGER PRIMARY KEY, series TEXT NOT NULL, version TEXT NOT NULL, model TEXT NOT NULL,
 origin TEXT NOT NULL, due TEXT NOT NULL, horizon INTEGER NOT NULL, issued_at TEXT NOT NULL,
 data_version TEXT NOT NULL, payload TEXT NOT NULL,
 UNIQUE(series, version, model, origin, horizon)
);
CREATE TABLE IF NOT EXISTS outcome (
 forecast_id INTEGER PRIMARY KEY REFERENCES forecast(id), target_date TEXT NOT NULL,
 actual REAL NOT NULL, published_at TEXT NOT NULL, assessed_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS immutable_forecast BEFORE UPDATE ON forecast
BEGIN SELECT RAISE(ABORT, 'forecast is immutable'); END;
CREATE TRIGGER IF NOT EXISTS no_delete_forecast BEFORE DELETE ON forecast
BEGIN SELECT RAISE(ABORT, 'forecast is immutable'); END;
CREATE TRIGGER IF NOT EXISTS immutable_outcome BEFORE UPDATE ON outcome
BEGIN SELECT RAISE(ABORT, 'outcome is immutable'); END;
CREATE TRIGGER IF NOT EXISTS no_delete_outcome BEFORE DELETE ON outcome
BEGIN SELECT RAISE(ABORT, 'outcome is immutable'); END;
"""


def record(connection, nodes, version, data_version, now):
    if now.tzinfo is None:
        raise ValueError("Issue time must be timezone-aware")
    today = pd.Timestamp(now).tz_convert("Asia/Shanghai").date()
    values = []
    for row in nodes.to_dict("records"):
        origin, due = pd.Timestamp(row["origin"]).date(), pd.Timestamp(row["due"]).date()
        if not 0 <= (today - origin).days <= 5 or (due - origin).days != row["horizon_days"] or due <= today:
            raise ValueError("Forecast origin is stale or invalid, or target date has passed")
        if not row["converged"]:
            continue
        payload = {name: row[name] for name in ("origin_index", "prediction", "p10", "p50", "p90",
                                                "p_up", "p_down", "p_flat", "risk_lo", "risk_hi", "adopted")}
        values.append(("INE_NR_SETTLEMENT_RETURN_INDEX", version, row["model"], origin.isoformat(),
                       due.isoformat(), row["horizon_days"], now.isoformat(), data_version,
                       json.dumps(payload, sort_keys=True, allow_nan=False)))
    before = connection.total_changes
    with connection:
        connection.executemany("""INSERT INTO forecast
            (series, version, model, origin, due, horizon, issued_at, data_version, payload)
            VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(series, version, model, origin, horizon) DO NOTHING""", values)
    return connection.total_changes - before


def settle(connection, index, published, now):
    if now.tzinfo is None or not index.index.is_monotonic_increasing or index.index.has_duplicates:
        raise ValueError("Invalid date index or missing timezone")
    ready = connection.execute("""SELECT id, origin, due, issued_at FROM forecast
        WHERE due <= ? AND NOT EXISTS (SELECT 1 FROM outcome WHERE forecast_id = forecast.id)""",
        (index.index[-1].date().isoformat(),)).fetchall()
    values = []
    for number, origin, due, issued in ready:
        due_date = pd.Timestamp(due)
        target = index.index.asof(due_date)
        released = published.get(target)
        if (pd.isna(target) or target <= pd.Timestamp(origin) or released is None
                or not pd.Timestamp(issued) < released <= pd.Timestamp(now)):
            continue
        values.append((number, target.date().isoformat(), float(index.at[target]),
                       released.isoformat(), now.isoformat()))
    with connection:
        connection.executemany("INSERT INTO outcome VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING", values)
    return len(values)


def preview(connection):
    items = []
    for origin, due, h, model, version, issued, payload, data, target, actual, published in connection.execute("""
        SELECT f.origin, f.due, f.horizon, f.model, f.version, f.issued_at, f.payload, f.data_version,
               o.target_date, o.actual, o.published_at
        FROM forecast f LEFT JOIN outcome o ON f.id=o.forecast_id
        ORDER BY f.origin, f.horizon, f.model"""):
        items.append(dict(json.loads(payload), origin=origin, due=due, horizon_days=h,
                          model=model, version=version, issued_at=issued, data_version=data,
                          target=target, actual_index=actual, published_at=published,
                          evaluation="settled" if actual is not None else "pending"))
    return pd.DataFrame(items)


def monitor(rows):
    columns = ["horizon_days", "model", "n", "recent_mae", "direction_pct", "coverage_pct", "up_recall_pct"]
    if rows.empty:
        return pd.DataFrame(columns=columns)
    history = rows.loc[rows["evaluation"].eq("settled")].sort_values("origin")
    result = []
    for (horizon, model), group in history.groupby(["horizon_days", "model"]):
        group = group.tail(26)
        actual_change = group["actual_index"] / group["origin_index"] - 1
        pred_change = group["prediction"] / group["origin_index"] - 1
        actual_up = actual_change.gt(.01)
        result.append([horizon, model, len(group), (group["prediction"] - group["actual_index"]).abs().mean(),
                       100 * np.sign(actual_change.round(9)).eq(np.sign(pred_change.round(9))).mean(),
                       100 * group["actual_index"].between(group["risk_lo"], group["risk_hi"]).mean(),
                       100 * group.loc[actual_up, "p_up"].ge(.5).mean()])
    return pd.DataFrame(result, columns=columns)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--export", type=Path)
    parser.add_argument("--metrics", type=Path)
    cmds = parser.add_subparsers(dest="task", required=True)
    record_cmd = cmds.add_parser("record")
    record_cmd.add_argument("--run", type=Path, required=True)
    record_cmd.add_argument("--version", required=True)
    settle_cmd = cmds.add_parser("settle")
    settle_cmd.add_argument("--index", type=Path, required=True)
    settle_cmd.add_argument("--published", type=Path, required=True,
                            help="CSV of date,published_at with official timezone-aware timestamps.")
    args = parser.parse_args()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(args.db, timeout=15) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript(SCHEMA)
        now = datetime.now(timezone.utc)
        if args.task == "record":
            meta = json.loads((args.run / "quality.json").read_bytes())
            digest = ":".join([meta.get("forecast_tape_sha256", meta["tape_sha256"]),
                               meta.get("forecast_fx_sha256", meta["fx_sha256"])])
            written = record(connection, pd.read_csv(args.run / "future_nodes.csv"), args.version, digest, now)
        else:
            frame = pd.read_csv(args.index, parse_dates=["date"]).set_index("date")["nr_index"]
            source = pd.read_csv(args.published, parse_dates=["date"]).set_index("date")["published_at"]
            published = {d: pd.Timestamp(p) for d, p in source.items()}
            if any(ts.tzinfo is None for ts in published.values()):
                raise ValueError("Publication times must include a timezone")
            written = settle(connection, frame, published, now)
        rows = preview(connection)
        if args.export is not None:
            args.export.parent.mkdir(parents=True, exist_ok=True)
            rows.to_csv(args.export, index=False)
        if args.metrics is not None:
            args.metrics.parent.mkdir(parents=True, exist_ok=True)
            monitor(rows).to_csv(args.metrics, index=False)
        print(f"{args.task}: {written} new records; {len(rows)} total forecasts")


if __name__ == "__main__":
    main()
