"""Replay procurement policies on official NR settlement with hypothetical factory inputs."""

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path

import numpy as np
import pandas as pd


POLICIES = ("fixed_period", "safety_stock", "price_threshold", "forecast_trigger")


@dataclass(frozen=True)
class Assumptions:
    demand_tons: float = 4
    initial_tons: float = 32
    safety_tons: float = 12
    capacity_tons: float = 96
    lead_sessions: int = 3
    min_lot_tons: float = 5
    daily_supplier_tons: float = 40
    periodic_sessions: int = 5
    annual_holding_pct: float = 8
    shortage_penalty_per_ton: float = 6000


def history(market, forecast):
    raw = forecast.loc[forecast["series"].eq("nr") & forecast["family"].eq("lightgbm_core") &
                       forecast["target_type"].eq("index_endpoint") & forecast["horizon_days"].eq(30)].copy()
    if raw.empty or raw["origin"].duplicated().any() or not raw["last_train_due"].le(raw["origin"]).all():
        raise ValueError("Use the dated, causal nested forecast archive")
    raw["signal"] = raw["prediction"] / raw["origin_value"] - 1
    frame = pd.merge_asof(market.sort_values("date"), raw[["origin", "signal"]].sort_values("origin"),
                           left_on="date", right_on="origin", direction="backward", allow_exact_matches=False,
                           tolerance=pd.Timedelta(days=9))
    prior = frame["nr_settle"].shift()
    frame["low_price"] = prior.le(prior.rolling(42).quantile(.25))
    return frame


def simulate(data, policy, a):
    inventory, arrivals = a.initial_tons, {}
    rows = []
    for day, row in enumerate(data.itertuples(index=False)):
        received = arrivals.pop(day, 0.)
        fulfilled = min(a.demand_tons, inventory + received)
        inventory = inventory + received - fulfilled
        on_order = sum(arrivals.values())
        position = inventory + on_order
        lead_need = a.lead_sessions * a.demand_tons
        standard = lead_need + a.safety_tons
        order = 0.
        preferred = standard + a.periodic_sessions * a.demand_tons
        if policy == "fixed_period":
            if day % a.periodic_sessions == 0:
                order = a.demand_tons * a.periodic_sessions
        elif policy == "safety_stock":
            if position <= standard:
                order = preferred - position
        elif policy == "price_threshold":
            if position <= standard or row.low_price:
                order = preferred + (8 if row.low_price else 0) - position
        elif policy == "forecast_trigger":
            early = pd.notna(row.signal) and row.signal > .02
            if position <= standard or (early and position <= preferred):
                order = preferred + (8 if early else 0) - position
        else:
            raise ValueError(f"Unknown procurement policy: {policy}")
        # Daily routine may reserve capacity for pending deliveries and order only full lots.
        max_order = min(a.capacity_tons - position, a.daily_supplier_tons)
        if order >= a.min_lot_tons and day + a.lead_sessions < len(data):
            order = max(0., min(np.ceil(order / a.min_lot_tons), np.floor(max_order / a.min_lot_tons)) * a.min_lot_tons)
        else:
            order = 0.
        if order:
            when = day + a.lead_sessions
            arrivals[when] = arrivals.get(when, 0.) + order
        rows.append({"policy": policy, "date": row.date, "market_settlement": row.nr_settle,
                     "signal_origin": row.origin, "signal_change": row.signal, "received_tons": received,
                     "ordered_tons": order, "fulfilled_tons": fulfilled, "inventory_tons": inventory,
                     "short_tons": a.demand_tons - fulfilled, "purchase_cny": order * row.nr_settle,
                     "holding_cny": inventory * row.nr_settle * a.annual_holding_pct / 100 / 252})
    return pd.DataFrame(rows)


def evaluate(daily, a):
    rows = []
    for policy, frame in daily.groupby("policy"):
        purchase, holding = frame["purchase_cny"].sum(), frame["holding_cny"].sum()
        ending = frame["inventory_tons"].iat[-1]
        # Normalize differences in purchased tons via opening and ending stock valuation.
        adjustment = a.initial_tons * frame["market_settlement"].iat[0] - ending * frame["market_settlement"].iat[-1]
        shortage = frame["short_tons"].sum()
        filled = frame["fulfilled_tons"].sum()
        average = frame["inventory_tons"].mean()
        volume = frame["ordered_tons"].sum()
        rows.append({"policy": policy, "sessions": len(frame), "ordered_tons": volume,
                     "procurement_cny": purchase, "holding_cny": holding,
                     "ending_value_adjustment_cny": adjustment, "shortage_tons": shortage,
                     "scenario_cost_cny": purchase + holding + adjustment + shortage * a.shortage_penalty_per_ton,
                     "average_price_cny_t": purchase / volume if volume else np.nan,
                     "service_pct": 100 * filled / (len(frame) * a.demand_tons),
                     "average_stock_tons": average, "ending_stock_tons": ending,
                     "stock_turns_in_period": filled / average if average else np.nan,
                     "average_capital_cny": (frame["inventory_tons"] * frame["market_settlement"]).mean()})
    result = pd.DataFrame(rows)
    base = result.set_index("policy").at["fixed_period", "scenario_cost_cny"]
    return result.assign(change_vs_fixed_pct=100 * (result["scenario_cost_cny"] / base - 1))


def chart(result, out):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": ["Microsoft YaHei", "DejaVu Sans"], "svg.fonttype": "path"})
    labels = {"fixed_period": "固定周期", "safety_stock": "安全库存", "price_threshold": "价格阈值",
              "forecast_trigger": "预测触发"}
    fig, ax = plt.subplots(figsize=(8.7, 3.7), layout="constrained")
    percent = result["change_vs_fixed_pct"]
    ax.barh(result["policy"].map(labels), percent, color=["#208d79" if v <= 0 else "#b26540" for v in percent])
    ax.axvline(0, color="#263f54")
    ax.set(xlabel="较固定周期的模拟成本变化（%）", title="NR 历史市场基准 · 采购策略情景")
    ax.grid(axis="x", alpha=.24)
    fig.savefig(out / "policy_comparison.png", dpi=260)
    fig.savefig(out / "policy_comparison.svg")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for parameter in ("market", "predictions", "out"):
        parser.add_argument(f"--{parameter}", type=Path, required=True)
    parser.add_argument("--start", default="2025-01-02")
    parser.add_argument("--end", default="2026-12-04")
    args = parser.parse_args()
    market = pd.read_csv(args.market, parse_dates=["date"])
    forecasts = pd.read_csv(args.predictions, parse_dates=["origin", "last_train_due"])
    data = history(market, forecasts)
    data = data.loc[data["date"].between(pd.Timestamp(args.start), pd.Timestamp(args.end))]
    if len(data) < 10 or not data["nr_settle"].gt(0).all() or data["date"].duplicated().any():
        raise ValueError("Insufficient official market history")
    a = Assumptions()
    daily = pd.concat([simulate(data, policy, a) for policy in POLICIES], ignore_index=True)
    scores = evaluate(daily, a)
    args.out.mkdir(parents=True, exist_ok=False)
    daily.to_csv(args.out / "daily.csv", index=False)
    scores.to_csv(args.out / "metrics.csv", index=False)
    manifest = {"status": "hypothetical_factory_inputs", "basis": "selected NR contract settlement",
                "first_session": str(data["date"].iat[0].date()), "last_session": str(data["date"].iat[-1].date()),
                "signal": "archived 30-day NR LightGBM core; prior origins only; 9 natural-day freshness",
                "same_day_price": "used for execution valuation; not an order signal",
                "tax_freight_and_contracts": "excluded", "parameters": asdict(a)}
    (args.out / "assumptions.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    chart(scores, args.out)
    print(scores.round(3).to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
