"""Generate Chinese procurement charts and a local results browser."""

from html import escape
import json
import re

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.metrics import precision_recall_fscore_support, r2_score

from backend.backtesting.experiment import metrics


INK, BLUE, TEAL, ORANGE = "#243246", "#2463af", "#168174", "#b45a24"


def point_scores(rows):
    base = metrics(rows)
    records = []
    confusion = []
    for (h, model), group in rows.groupby(["horizon_days", "model"]):
        actual, forecast, origin = group["actual_index"], group["prediction"], group["origin_index"]
        delta, pred_delta = actual / origin - 1, forecast / origin - 1
        a = np.select([delta < -.01, delta > .01], [-1, 1], default=0)
        p = np.select([pred_delta < -.01, pred_delta > .01], [-1, 1], default=0)
        precision, recall, f1, n = precision_recall_fscore_support(a, p, labels=[-1, 0, 1], zero_division=0)
        error = forecast - actual
        records.append({"horizon_days": h, "model": model, "mse": (error ** 2).mean(),
                        "smape_pct": 200 * (error.abs() / (forecast.abs() + actual.abs())).mean(),
                        "wape_pct": 100 * error.abs().sum() / actual.abs().sum(),
                        "r2": r2_score(actual, forecast), "bias": error.mean(),
                        "macro_f1_1pct": f1[n > 0].mean(), "up_precision_1pct": precision[2],
                        "up_recall_1pct": recall[2], "down_recall_1pct": recall[0],
                        "up_miss_rate_1pct": 1 - recall[2] if n[2] else np.nan,
                        "up_false_alarm_1pct": (p[a != 1] == 1).mean(),
                        "up_class_n": n[2]})
        confusion.append({"horizon_days": h, "model": model, **{
            f"actual_{a_label}_predicted_{p_label}": int(((a == a_v) & (p == p_v)).sum())
            for a_v, a_label in ((-1, "down"), (0, "flat"), (1, "up"))
            for p_v, p_label in ((-1, "down"), (0, "flat"), (1, "up"))}})
    base = base.merge(pd.DataFrame(records), on=["horizon_days", "model"])
    naive = base.loc[base["model"].eq("naive")].set_index("horizon_days")["rmse_index"]
    base["rmse_skill_pct"] = 100 * (1 - base["rmse_index"] /
                                    base["horizon_days"].map(naive).replace(0, np.nan))
    return base.merge(pd.DataFrame(confusion), on=["horizon_days", "model"])


def style(ax):
    ax.grid(axis="y", color="#dce3ec", linewidth=.65)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)


def save(fig, path):
    fig.savefig(path.with_suffix(".png"), dpi=300)
    fig.savefig(path.with_suffix(".svg"))
    plt.close(fig)


def key(name):
    return re.sub(r"[^a-zA-Z0-9_-]", "_", name)


def replay_chart(group, row, status, path):
    group = group.sort_values("target")
    dates = group["target"]
    error = group["prediction"] - group["actual_index"]
    fig, (top, middle, low) = plt.subplots(3, sharex=True, figsize=(10, 7.1), layout="constrained",
                                         gridspec_kw={"height_ratios": [2.3, 1, 1.8]})
    top.plot(dates, group["actual_index"], color=INK, label="实际结算收益指数")
    top.plot(dates, group["prediction"], "--", color=BLUE, label="滚动预测")
    top.legend(loc="upper left")
    top.set_title(f"{dates.min():%Y-%m-%d} 至 {dates.max():%Y-%m-%d}  |  样本 {row.n}  |  "
                  f"MAE {row.mae_index:.2f}  RMSE {row.rmse_index:.2f}  MAPE {row.mape_pct:.2f}%  |  "
                  f"方向 {row.direction_pct:.1f}%  |  较持平 {row.mae_skill_pct:+.1f}%", loc="left", fontsize=10)
    top.set_ylabel("指数点")
    middle.bar(dates, error, width=3, color=np.where(error >= 0, ORANGE, TEAL), alpha=.76)
    middle.axhline(0, color=INK, linewidth=.8)
    middle.set_ylabel("误差（指数点）")
    middle.set_title(f"平均偏差 {error.mean():+.2f}  |  最大绝对误差 {error.abs().max():.2f}", loc="left", fontsize=9)
    low.fill_between(dates, group["risk_lo"], group["risk_hi"], color="#94cbbd", alpha=.58,
                     label="自适应风险区间（目标 80%）")
    low.plot(dates, group["actual_index"], color=INK, label="实际")
    low.plot(dates, group["p50"], "--", color=BLUE, label="经验 P50")
    low.legend(loc="upper left", ncols=3, fontsize=8)
    low.set_ylabel("指数点")
    low.set_xlabel("实际目标交易日（北京时间）")
    low.set_title(f"回放覆盖 {status.coverage_pct:.1f}%  |  平均区间宽度 {status.width_pct:.1f}%  |  前瞻待验证",
                  loc="left", fontsize=9)
    low.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    for ax in (top, middle, low):
        style(ax)
    fig.suptitle(f"NR 结算收益指数 / {row.model} / {row.horizon_days} 天历史回放", fontsize=16, color=INK)
    save(fig, path)


def future_chart(family, group, nr, path):
    group = group.sort_values("due")
    origin = group["origin"].iat[0]
    current = group["origin_index"].iat[0]
    hist = nr.loc[origin - pd.Timedelta(days=150):origin]
    fig, ax = plt.subplots(figsize=(10.2, 4.8), layout="constrained")
    ax.plot(hist.index, hist["index"], color=INK, linewidth=1.7, label="历史实际")
    ax.axvline(origin, color="#8796a8", linewidth=1)
    ax.errorbar(group["due"], group["prediction"], fmt="none", ecolor="#68ad9b",
                yerr=np.vstack([(group["prediction"] - group["risk_lo"]).clip(lower=0),
                                (group["risk_hi"] - group["prediction"]).clip(lower=0)]),
                capsize=4, alpha=.75, label="自适应风险区间（前瞻待验证）")
    ax.plot([origin, *group["due"]], [current, *group["prediction"]], color=BLUE, marker="o",
            linestyle="--", linewidth=1.5, label="预测节点（虚线仅连接）")
    for row in group.itertuples():
        change = 100 * (row.prediction / current - 1)
        ax.annotate(f"{row.horizon_days}天  {change:+.1f}%", (row.due, row.prediction),
                    textcoords="offset points", xytext=(0, -16), ha="center", fontsize=8, color=BLUE)
    ax.set(ylabel="指数点", xlabel="自然日到期日（北京时间）")
    ax.set_title(f"行情起点 {origin:%Y-%m-%d}  |  历史 150 天  |  各期限配置见 CSV", loc="left", fontsize=10)
    ax.legend(loc="upper left", fontsize=8)
    style(ax)
    fig.suptitle(f"NR 结算收益指数 / {family} / 未来五期限", fontsize=16, color=INK)
    save(fig, path)


def comparison(rows, point, risk, path):
    slates = (point.sort_values("mae_index").groupby("horizon_days"))
    for h, summary in slates:
        selected = list(dict.fromkeys(["naive", *summary.nsmallest(4, "mae_index")["model"]]))
        by_model = rows[rows["horizon_days"].eq(h)].groupby("model")
        actual = by_model.get_group("naive").sort_values("target")
        fig, ax = plt.subplots(figsize=(10, 4.9), layout="constrained")
        ax.plot(actual["target"], actual["actual_index"], color=INK, linewidth=2, label="实际")
        for model in selected:
            data = by_model.get_group(model).sort_values("target")
            ax.plot(data["target"], data["prediction"], "--", linewidth=1.2, label=model)
        ax.set(title=f"NR / {h} 天 / 历史回放走势", ylabel="指数点", xlabel="实际目标交易日")
        ax.legend(ncols=3, fontsize=8)
        style(ax)
        save(fig, path / f"h{h}_comparison")
        fig, axes = plt.subplots(2, 3, figsize=(13.5, 8), layout="constrained")
        for ax, (name, label) in zip(axes.flat, (
            ("mae_index", "MAE / 指数点"), ("rmse_index", "RMSE / 指数点"), ("mape_pct", "MAPE / %"),
            ("direction_pct", "方向命中 / %"), ("up_recall_1pct", "上涨识别 / 比例"),
            ("mae_skill_pct", "相对持平 MAE 改善 / %"),
        )):
            ax.barh(summary["family"], summary[name], color=BLUE)
            ax.invert_yaxis()
            ax.set_title(label)
            ax.tick_params(axis="y", labelsize=7)
            ax.grid(axis="x", alpha=.25)
        fig.suptitle(f"NR / {h} 天 / 历史回放指标", color=INK)
        save(fig, path / f"h{h}_metrics")

    fig, ax = plt.subplots(figsize=(9.5, 4.5), layout="constrained")
    for method, part in risk.groupby("method"):
        mean = part.groupby("horizon_days")["coverage_pct"].mean()
        ax.plot(mean.index, mean, marker="o", label={"empirical": "原经验区间", "adaptive": "自适应风险区间"}[method])
    ax.axhline(80, linestyle=":", color=INK, label="目标 80%")
    ax.set(title="NR 各期限模型平均覆盖率（历史回放）", xlabel="自然日", ylabel="覆盖率（%）",
           ylim=(0, 100), xticks=[7, 14, 30, 60, 90])
    ax.legend()
    style(ax)
    save(fig, path / "coverage")


def portal(out, items):
    entries = json.dumps(items, ensure_ascii=False)
    title = escape("天然橡胶市场预测 · 历史回放与未来节点")
    (out / "index.html").write_text(f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><style>
body{{margin:0;background:#eef3f8;color:#243246;font:16px system-ui,sans-serif}} main{{max-width:1100px;margin:32px auto;padding:0 24px 36px}}
h1{{font-size:clamp(25px,4vw,37px);margin-bottom:10px}} p{{max-width:76ch;line-height:1.6}}
section{{background:white;border:1px solid #dce3ec;border-radius:12px;padding:20px;margin:16px 0}}
label,a{{display:inline-block;margin:0 16px 12px 0}} select{{font:inherit;padding:6px}}
img{{width:100%;display:block;margin-top:12px}} a{{color:#225cac}}
</style><main><h1>{title}</h1>
<p>NR 为上期能源 20 号胶，RU 为上期所天然橡胶。连续收益指数单位是指数点。两类市场信号用于 10CV 询价参考，企业采购价校准待取得真实报价。</p>
<p>2026 年样本是已观察历史回放。风险区间覆盖需通过新增前瞻样本验证。</p>
<section><label>模型 <select id="family"></select></label><label>查看 <select id="view">
<option value="latest">未来五期限</option><option>7</option><option>14</option><option>30</option>
<option>60</option><option>90</option></select></label><a id="png">高清 PNG</a><a id="svg">矢量 SVG</a>
<a href="point_metrics.csv">模型指标</a><a href="replay_predictions.csv">历史逐次预测</a>
<a href="future_nodes.csv">未来预测与概率</a><a href="plots/summary/coverage.png">覆盖率</a><img id="plot" alt="预测走势"></section>
<script>
const files={entries};const family=document.getElementById("family");
const view=document.getElementById("view");
for(const name of Object.keys(files)) family.add(new Option(name,name));
function show() {{ const base=files[family.value][view.value];
for (const ext of ["png","svg"]) document.getElementById(ext).href=base+"."+ext;
document.getElementById("plot").src=base+".png"; }}
family.onchange=view.onchange=show;show();
</script></main></html>""", encoding="utf-8")


def draw(history, latest, nr, point, risk, out):
    plt.rcParams.update({"font.family": ["Microsoft YaHei", "SimHei", "DejaVu Sans"],
                         "axes.unicode_minus": False, "svg.fonttype": "path"})
    plots = out / "plots"
    (plots / "summary").mkdir(parents=True)
    point_index = point.set_index(["horizon_days", "model"])
    statuses = risk[risk["method"].eq("adaptive")].set_index(["horizon_days", "model"])
    entries = {}
    for (family, h, model), group in history.groupby(["family", "horizon_days", "model"]):
        folder = plots / key(family)
        folder.mkdir(exist_ok=True)
        path = folder / f"nr_h{h}_replay"
        row = point_index.loc[h, model].copy()
        row["model"], row["horizon_days"] = model, h
        replay_chart(group, row, statuses.loc[h, model], path)
        entries.setdefault(family, {})[str(h)] = path.relative_to(out).as_posix()
    for family, group in latest.groupby("family"):
        path = plots / key(family) / "nr_latest_forecast"
        future_chart(family, group, nr, path)
        entries[family]["latest"] = path.relative_to(out).as_posix()
    comparison(history, point, risk, plots / "summary")
    portal(out, entries)
