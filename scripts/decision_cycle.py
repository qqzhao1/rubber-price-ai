"""Advance the local forward ledger using official release times and render a business report."""

import argparse
from datetime import datetime, timezone
import json
from math import isfinite
from pathlib import Path
import sqlite3

import pandas as pd

from backend.backtesting import ledger
from scripts.nr_publications import source_dates


def render_report(reference, ledger_rows):
    source = json.loads((reference / "market_snapshot.json").read_bytes())
    actual = pd.read_csv(reference / "market_reference.csv")
    active = actual[actual["status"].eq("adopted_observation")].sort_values("horizon_days")
    prospective = actual[actual["status"].eq("prospective_candidate")]
    scores = pd.read_csv(reference / "paired_settlement_metrics.csv")
    count = len(ledger_rows)
    settled = int(ledger_rows["evaluation"].eq("settled").sum()) if count else 0
    lines = [f"# 天然橡胶采购监测 · {source['observation_date']} 官方快照", "",
             "### 实际市场锚点", ""]
    lines.extend(f"- {product['name']} {product['contract'].upper()} 官方结算 "
                 f"{product['settlement']:,.0f} 元/吨，收益指数 {product['index']:.2f}，"
                 f"近 5 个交易日指数变化 {product['change_5_sessions_pct']:+.2f}%。"
                 for product in source["products"])
    lines += ["", "### NR 到期市场参考估算", "",
              "参考价使用预测起点的官方结算，乘以预测指数与起点真实指数的比值。"
              "分位数采用同一换算关系。未来指定期货合约结算和企业 10CV 采购价各有独立口径。", "",
              "| 自然日 | 模型 | 元/吨 | 累计涨跌 | P10 / P50 / P90（元/吨） | 涨 / 跌 / 震荡 |",
              "| ---: | --- | ---: | ---: | --- | --- |"]
    for row in active.itertuples():
        lines.append(f"| {row.horizon_days} | {row.model} | {row.reference_cny_t:,.0f} | {row.change_pct:+.2f}% | "
                     f"{row.p10_reference_cny_t:,.0f} / {row.p50_reference_cny_t:,.0f} / "
                     f"{row.p90_reference_cny_t:,.0f} | {row.p_up:.1%} / {row.p_down:.1%} / {row.p_flat:.1%} |")
    lines += ["", "方向阈值为起点指数的 ±1%。这些是经验概率；区间及方向可靠性仍需前瞻样本。", "",
              "### 历史同口径回放", "",
              "| 品种 | 历史折 | 期限 | 该折最低 MAE 方法 | 样本 | MAE（元/吨） |",
              "| --- | ---: | ---: | --- | ---: | ---: |"]
    middle = scores[scores["horizon_days"].ge(30)].sort_values("mae_cny_t").drop_duplicates(
        ["series", "outer_year", "horizon_days"]).sort_values(["series", "outer_year", "horizon_days"])
    name = {"mapped": "指数映射", "direct": "所选合约直接预测", "naive": "持平"}
    for row in middle.itertuples():
        lines.append(f"| {row.series.upper()} | {row.outer_year} | {row.horizon_days} | "
                     f"{name[row.method]}（{row.family}） | {row.n} | {row.mae_cny_t:,.1f} |")
    lines += ["", "以上按已观察历史折描述。配对评估使用目标日当时按规则选出的合约，"
              "因此误差包含跨换月的价位变化。过去折内名次用于诊断。", "",
              "### 前瞻验收和采购关注", "",
              f"台账共 {count} 条，已回填 {settled} 条，待回填 {count-settled} 条。"]
    for row in prospective.itertuples():
        lines.append(f"- {row.horizon_days} 天 {row.model} 已作为独立版本登记，市场参考估算 "
                     f"{row.reference_cny_t:,.0f} 元/吨。")
    lines += ["- 已确认的近期待采购量可先并行询价，比较报价有效期和交货周期。"
              "安全库存及交期允许时，可由采购人员评估分批锁价。",
              "- 企业采购数量、到厂成本和最优下单时点待企业报价、库存、生产需求及合同数据校准。", ""]
    return "\n".join(lines)


def cost_scenarios(reference, tons, custom_pct):
    if not isfinite(tons) or tons <= 0 or not isfinite(custom_pct) or custom_pct <= -100:
        raise ValueError("Positive purchase volume and a scenario above -100% are required")
    data = pd.read_csv(reference / "market_reference.csv")
    current = data.loc[data["status"].eq("adopted_observation")].sort_values("horizon_days")
    anchor = current["anchor_settle"].iat[0]
    scenarios = [(f"change_{pct:+g}pct", None, anchor * (1 + pct / 100)) for pct in (-10, -5, 0, 3, 5, 10)]
    scenarios.append(("custom_change", None, anchor * (1 + custom_pct / 100)))
    for row in current.itertuples():
        scenarios.extend([("p10", row.horizon_days, row.p10_reference_cny_t),
                          ("p50", row.horizon_days, row.p50_reference_cny_t),
                          ("p90", row.horizon_days, row.p90_reference_cny_t)])
    out = pd.DataFrame(scenarios, columns=["scenario", "horizon_days", "price_cny_t"])
    return out.assign(assumed_tons=tons, base_price_cny_t=anchor, scenario_cost_cny=out["price_cny_t"] * tons,
                      change_cny=(out["price_cny_t"] - anchor) * tons,
                      basis="NR index-mapped reference; excludes taxes, delivery, and holding")


def advance(db_path, market_path, manifest, reference, report, export, metrics, now):
    market = pd.read_csv(market_path, parse_dates=["date"]).set_index("date")["nr_index"]
    document = json.loads(manifest.read_bytes())
    published = {pd.Timestamp(day): pd.Timestamp(at) for day, at in source_dates(document).items()}
    with sqlite3.connect(db_path, timeout=15) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(ledger.SCHEMA)
        count = ledger.settle(db, market, published, now)
        rows = ledger.preview(db)
    if export:
        rows.to_csv(export, index=False)
    if metrics:
        ledger.monitor(rows).to_csv(metrics, index=False)
    report.write_text(render_report(reference, rows), encoding="utf-8")
    print(f"Forward settlement: {count} new, {len(rows)} total; report {report}", flush=True)


if __name__ == "__main__":
    sub = argparse.ArgumentParser(description=__doc__)
    for name in ("db", "market", "manifest", "reference", "report"):
        sub.add_argument(f"--{name}", type=Path, required=True)
    sub.add_argument("--export", type=Path)
    sub.add_argument("--metrics", type=Path)
    sub.add_argument("--cost-csv", type=Path)
    sub.add_argument("--strategy-metrics", type=Path)
    sub.add_argument("--tons", type=float, default=100, help="Demonstration quantity")
    sub.add_argument("--change", type=float, default=3, help="Custom percentage price move")
    a = sub.parse_args()
    scenarios = cost_scenarios(a.reference, a.tons, a.change) if a.cost_csv else None
    advance(a.db, a.market, a.manifest, a.reference, a.report, a.export, a.metrics, datetime.now(timezone.utc))
    if a.cost_csv:
        scenarios.to_csv(a.cost_csv, index=False, float_format="%.2f")
    if a.strategy_metrics:
        strategies = pd.read_csv(a.strategy_metrics)
        lines = ["", "### 采购策略情景回放", "",
                 "使用官方 NR 所选合约结算和明确的演示库存/需求。企业实际采购节省尚待验证。", "",
                 "| 策略 | 模拟总成本（元） | 相对固定周期 | 生产保障率 |",
                 "| --- | ---: | ---: | ---: |"]
        for row in strategies.itertuples():
            lines.append(f"| {row.policy} | {row.scenario_cost_cny:,.2f} | "
                         f"{row.change_vs_fixed_pct:+.2f}% | {row.service_pct:.1f}% |")
        with a.report.open("a", encoding="utf-8") as destination:
            destination.write("\n".join(lines) + "\n")
