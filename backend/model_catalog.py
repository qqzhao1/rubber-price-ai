"""Describe the fitted NR models and trace the home page back to its archives."""

import json
import math

import pandas as pd

from backend.backtesting.candidates import registry, regressor
from backend.backtesting.multifactor import factor_groups
from backend.backtesting.portfolio_replay import MEMBERS
from backend.backtesting.rolling import HORIZONS
from backend.home_board import json_file, read_csv


STATS = "https://www.statsmodels.org/stable/statespace.html"
SK = "https://scikit-learn.org/stable/modules/"
FPP = "https://otexts.com/fpp3/"
POINT = "目标自然日之前或当日最后有效的 NR 连续结算收益指数；参考价为起点 NR 合约结算乘以指数比"
DIRECT = "逐期限回归 100 × ln(I_{t+H}/I_t)，再按 I_t × exp(预测收益/100) 还原"
WEEKLY = "在起点锚定的 7 日网格上使用截至该周的可得结算，周频对数水平预测插值至 H/7"
REGISTERED = "原始注册候选与冻结参数见 source_run_config.json"
CORE_STUDY = "2025/2026 历史外折，内层只用当时已到期标签"
CALENDAR_FIELDS = [*[f"log_return_lag_{i}" for i in (1, 2, 3, 5, 7, 14, 30)],
                   "log_return_sum_7", "log_return_sum_30", "log_return_sd_14", "weekday_0_to_6"]


def algorithm(name, principle, formula, external, strengths, limitations, source):
    return {"name": name, "principle": principle, "formula": formula, "supports_external": external,
            "strengths": strengths, "limitations": limitations,
            "sources": [{"label": "方法参考与实现文档", "url": source}]}


ALGORITHMS = {
    "naive": algorithm("Naive 持平基准", "以起点最后有效的指数作为未来点估计。",
                       "Î(t+h) = I(t)", False, "无估计参数，可作为误差与稳定性基准。",
                       "点预测无法捕捉新趋势。经验区间使用已到期误差另行估计。", FPP + "simple-methods.html"),
    "drift": algorithm("随机游走加漂移", "用三年窗口首末对数指数的次均涨幅外推。",
                       "ŷ(t+k) = y(t) + k × [y(t) − y(1)]/(n−1)，y = ln I", False,
                       "能表达窗口内长期走势，训练开销低。", "首尾观测和结构变化对斜率影响较大。", FPP + "simple-methods.html"),
    "moving_average": algorithm("移动平均", "取最近 4 或 12 周指数的算术平均作为点预测。",
                       "Î(t+k) = (1/m) Σ I(t−j)，j=0,…,m−1", False,
                       "平滑短期波动。", "快速反转时会滞后，远端点预测采用同一均值。", FPP + "simple-methods.html"),
    "arima": algorithm("ARIMA · 差分自回归移动平均", "对数指数一阶差分后，以近期差分估计未来变化。",
                       "φ(B)(1−B) ln I(t) = ε(t)，本项目 q=0", False,
                       "短期变化可解释，参数较少。", "依赖近期线性关系和收敛，冲击难以提前识别。", STATS),
    "sarima": algorithm("SARIMA · 季节差分自回归模型", "加入 13 或 26 周的季节自回归项。",
                        "φ(B)Φ(B^s)(1−B) ln I(t) = ε(t)，s∈{13,26}", False,
                        "能检验价格本身重复的季节结构。", "固定周期会错过不规则的割胶、天气和节假日影响。", STATS),
    "ets": algorithm("ETS · 指数平滑", "近期指数权重较高，阻尼模型允许趋势逐步衰减。",
                     "水平版 ℓ(t)=αy(t)+(1−α)ℓ(t−1)；阻尼 Holt ŷ(t+k)=ℓ(t)+b(t)Σᵢ₌₁ᵏφⁱ", False,
                     "对趋势变缓的行情较直观。", "突发冲击响应有滞后。", FPP + "holt.html"),
    "sarimax": algorithm("SARIMAX · 含外因的季节差分自回归移动平均", "用汇率解释一部分对数指数，再对回归余项拟合差分自回归。当前季节阶数为零。",
                          "φ(B)(1−B) [ln I(t)−βx(t)] = ε(t)；x(t)=100[ln FX(t)−ln FX(1)]",
                          True, "可直接检查汇率及残差的滞后关系。",
                          "未来汇率沿用起点已知值，条件预测无法预知汇率新变化。", STATS),
    "ridge": algorithm("Ridge · 岭回归", "在标准化市场特征上拟合线性关系，并对大系数加惩罚。",
                       "minβ ‖y−Xβ‖²₂ + α‖β‖²₂", True, "适合相关性较强的因子和较小样本。",
                       "价格、曲线和汇率间的非线性交互需要显式构造。", SK + "linear_model.html#ridge-regression-and-classification"),
    "elasticnet": algorithm("ElasticNet · 弹性网络回归", "在标准化特征上结合 L1 与 L2 惩罚。",
                            "minβ ‖y−Xβ‖²₂/(2n) + αρ‖β‖₁ + α(1−ρ)‖β‖²₂/2", True,
                            "能压缩相关特征并保留较稀疏模型。", "线性关系有限，因子贡献随时期变化。", SK + "linear_model.html#elastic-net"),
    "random_forest": algorithm("Random Forest · 随机森林回归", "用重采样训练多棵浅树，然后平均它们的回归输出。",
                               "ŷ(x) = (1/B) Σ f_b(x)", True, "能描述因子之间的非线性和交互。",
                               "浅树限制外推，在结构突变、小样本分段中仍可能不稳定。", SK + "ensemble.html#random-forests"),
    "lightgbm": algorithm("LightGBM · 轻量梯度提升树", "按梯度逐步叠加树，使用直方图与按叶分裂，小叶数限制复杂度。",
                          "F_M(x) = F₀(x) + ηΣ f_m(x)", True, "可利用期限结构、跨品种价差等非线性组合。",
                          "叶节点使用近似常值预测。档案范围、外折稳定性和到期表现决定是否升格。",
                          "https://lightgbm.readthedocs.io/en/latest/Features.html"),
    "xgboost": algorithm("XGBoost · 极端梯度提升树", "以梯度和二阶统计量迭代拟合树，同时惩罚复杂度。",
                         "min Σℓ(yᵢ,ŷᵢ) + ΣΩ(f_m)；ŷ = Σ f_m(x)", True,
                         "可控制树深和学习率，表达非线性。", "旧签发使用 NR 自身特征。核心多因素已回放，待签发及到期回填。",
                         "https://xgboost.readthedocs.io/en/stable/tutorials/model.html"),
    "catboost": algorithm("CatBoost · 类别特征梯度提升树", "逐棵加入树以改进当前结果。当前项目输入全为数值型。",
                          "F_M(x) = F₀(x) + ηΣ f_m(x)", True, "浅树可建模非线性交互。",
                          "实验未用类别特征。只有 NR 的旧版有签发记录，核心多因素待独立前瞻。",
                          "https://catboost.ai/en/docs/concepts/algorithm-main-stages"),
    "svr": algorithm("SVR · 支持向量回归", "用 RBF 核学习非线性收益关系，ε 范围内的误差不计罚。",
                     "f(x)=Σ(αᵢ−αᵢ*)exp(−γ‖xᵢ−x‖²)+b；Lε=max(0,|y−f(x)|−ε)",
                     True, "在中小数据集可约束拟合曲面。", "依赖缩放和超参数，递归路径会积累误差。", SK + "svm.html#regression"),
    "ensemble": algorithm("等权模型融合", "对成员模型同起点、期限和目标的指数点估计取均值。",
                          "Î = Σ wⱼÎⱼ，首页 wⱼ=1/3；历史双模型实验 wⱼ=1/2",
                          True, "成员误差出现差异时可平均一部分噪声。",
                          "模型间会共享市场数据与误差。融合仍需登记前瞻并回填。",
                          FPP + "combinations.html"),
}


FACTORS = [
    ("price", "历史价格", "strict", "NR 1/5/20/60 交易日对数收益和 20 日波动，或周频对数指数路径。"),
    ("market", "NR/RU 市场", "strict", "严格市场组增加 RU 5/20 日收益和 20 日波动。"),
    ("fx", "汇率", "strict", "ECB USD/CNY 可用日对齐。旧 Ridge 可含汇率观测年龄，SARIMAX 用周度对数水平。USD/THB 仅滞后敏感性。"),
    ("curve", "期限结构与价差", "strict", "非交割月有持仓合约的第一/第三近月对数月斜率，以及 NR/RU 结算价对数比。"),
    ("oil", "原油", "sensitivity", "WTI/Brent 已试保守发布时间滞后。签发模型无原油字段。"),
    ("inventory", "库存", "sensitivity", "NR/RU 周库存做保守发布滞后实验。"),
    ("warrant", "仓单", "sensitivity", "NR/RU 周仓单做滞后实验。日仓单档案未用于训练。"),
    ("spot", "国际现货", "sensitivity", "世界银行 TSR20 月度滞后实验。RSS3、SVR10 及企业 10CV 缺少可用于当前训练的同口径首发档案。"),
    ("seasonal", "季节性", "strict", "SARIMA 周期项与递归模型星期字段实际用过。割胶及停割时点未进入模型。"),
    ("balance", "全球供需", "pending", "待补产量、消费和库存平衡的逐期首发档案。"),
    ("weather", "气象", "pending", "未纳入产区雨量、温度或极端天气字段。"),
    ("auto", "汽车及轮胎需求", "pending", "未纳入产销量、轮胎开工和替换胎需求字段。"),
    ("trade", "国际贸易与物流", "pending", "未纳入进出口、运输费或港口记录。"),
    ("news", "新闻及政策", "pending", "未纳入事件、政策标签或文本特征。"),
]


def groups_for(fields):
    rules = {
        "price": lambda s: s.startswith(("nr_ret", "nr_vol", "nr_weekly_log", "log_return")),
        "market": lambda s: s.startswith(("ru_ret", "ru_vol")),
        "fx": lambda s: s.startswith(("fx_", "usd_thb")),
        "curve": lambda s: s in ("nr_curve", "ru_curve", "spread_pct"),
        "seasonal": lambda s: s.startswith("weekday"),
        "oil": lambda s: s.startswith(("wti", "brent")),
        "inventory": lambda s: s.endswith("_stock"),
        "warrant": lambda s: s.endswith("_warrant"),
        "spot": lambda s: s.startswith("tsr20"),
    }
    return [label for key, label, _, _ in FACTORS if key in rules and any(map(rules[key], fields))]


def configuration(key, family, parameters, fields, evidence, **extra):
    return {"key": key, "family": family, "parameters": parameters, "fields": list(fields),
            "factor_groups": groups_for(fields), "evidence": evidence, **extra}


def fit_parameters(model):
    if hasattr(model, "named_steps"):
        return {key: step.get_params(deep=False) for key, step in model.named_steps.items()}
    return {key: "NaN" if isinstance(value, float) and math.isnan(value) else value
            for key, value in model.get_params(deep=False).items() if value is not None}


def legacy_config(row):
    family = "ridge" if row.family.startswith("ridge_") else row.family
    fields = list(row.columns)
    if row.direct:
        params = fit_parameters(regressor(row))
    else:
        fields = ["nr_weekly_log_index"]
        params = {}
        if family in ("arima", "sarima", "sarimax"):
            params = {"order": [1 if family == "sarima" else row.parameter, 1, 0],
                      "seasonal_order": [1, 0, 0, row.parameter] if family == "sarima" else [0, 0, 0, 0],
                      "maxiter": 80, "trend": "none"}
        if family == "sarimax":
            fields += ["fx_weekly_log_level_from_initial"]
            params["future_fx"] = "hold_last"
        if family == "ets":
            params = {"trend": "add" if row.parameter == "damped" else None,
                      "damped_trend": row.parameter == "damped", "seasonal": None}
        if family == "moving_average":
            params = {"lookback_weeks": row.parameter}
    result = configuration(row.key, family, params, fields, REGISTERED, method=DIRECT if row.direct else WEEKLY)
    if family == "sarima":
        result["factor_groups"].append("季节性（模型周期项）")
    return result


def records(frame):
    return json.loads(frame.to_json(orient="records")) if not frame.empty else []


def option_file(options, attribute, name):
    directory = getattr(options, attribute, None)
    return directory / name if directory is not None else None


def study_configs(options, focus):
    fields = factor_groups("nr")
    result = []
    for key, columns in fields.items():
        sensitivity = key.endswith("latest_vintage")
        result.append(configuration(key, "ridge", {"alpha": [3, 30], "scaler": "StandardScaler"},
            columns, "仅滞后敏感性" if sensitivity else CORE_STUDY, method=DIRECT))
    for key, target in (("own_linear_return", "直接建模简单百分比收益"), ("own_direct_level", "直接建模指数水平")):
        result.append(configuration(key, "ridge", {"alpha": 30, "scaler": "StandardScaler"},
                                    fields["own"], CORE_STUDY, method=target))
    result.append(configuration("lightgbm_core", "lightgbm",
        {"num_leaves": [3, 7], "n_estimators": 35, "learning_rate": .05, "min_child_samples": 12,
         "random_state": 42, "n_jobs": 1, "verbosity": -1}, fields["core"], CORE_STUDY, method=DIRECT))
    if focus:
        result.append(configuration(focus["model"], "lightgbm", focus["parameters"], focus["feature_columns"],
                                    "用实际签发快照重拟合并校验点预测", method=DIRECT))
    result.append(configuration("ensemble_naive_ridge", "ensemble", {"naive": .5, "core_ridge_alpha_30": .5},
                               fields["core"], CORE_STUDY, method="指数点估计等权平均"))
    result.append(configuration("equal_naive_ridgefx_lightgbm", "ensemble",
                               dict.fromkeys(MEMBERS, 1/3), fields["core"],
                               "两折等权规则回放，首页研究结果", method="指数点估计等权平均"))
    manifest = json_file(option_file(options, "home_family_trial", "manifest.json"))
    if manifest:
        for name, params in manifest["fixed_parameters"].items():
            for group, columns in manifest["features"].items():
                result.append(configuration(f"{name}/{group}", name, params, columns,
                                            "2025/2026 固定参数、相同起点的单变量/多变量回放", method=DIRECT))
    extras = {
        "inventory": ["nr_weekly_stock", "ru_weekly_stock", "nr_weekly_warrant", "ru_weekly_warrant"],
        "oil": ["wti", "brent"], "thb": ["usd_thb"], "pink": ["tsr20"],
    }
    expanded = [c for pack in extras.values() for c in pack]
    for label, columns in [("core_all", expanded), *[(f"core_{k}", v) for k, v in extras.items()],
                           *[(f"all_without_{k}", [c for c in expanded if c not in v]) for k, v in extras.items()]]:
        result.append(configuration(label, "ridge", {"alpha": [3, 30], "scaler": "StandardScaler"},
                                    fields["core"] + columns, "最新版本与假设发布滞后，仅用于敏感性", method=DIRECT))
    for family, params in {
        "ridge": {"alpha": 30, "scaler": "StandardScaler"},
        "svr": {"C": 1., "epsilon": .15, "kernel": "rbf", "gamma": "scale", "scaler": "StandardScaler"},
        "lightgbm": {"num_leaves": 5, "n_estimators": 40, "learning_rate": .05, "min_child_samples": 25,
                     "verbosity": -1, "random_state": 42, "n_jobs": 1},
    }.items():
        result.append(configuration(f"{family}_recursive", family, params, CALENDAR_FIELDS,
                                    "2025/2026 逐日递归回放档案", method="预测 1 日对数收益并递归，周末持平"))
    return result


def incumbent_rows(options, configs, original):
    latest = read_csv(option_file(options, "business", "future_nodes.csv"))
    if latest.empty:
        return []
    ranking = read_csv(options.home_validation.parent / "model_selection.csv" if options.home_validation else None)
    rank = {r["horizon_days"]: r for r in records(ranking)}
    scores = {(r["horizon_days"], r["model"]): r for r in original}
    registered = {(r["model"], r["horizon_days"], r["origin"], r["due"]): r
                  for r in records(read_csv(options.ledger)) if r["version"] == "nr-v1-adaptive"}
    market = read_csv(option_file(options, "business", "market_series.csv"))
    actual_dates = pd.DatetimeIndex(pd.to_datetime(market["date"])) if not market.empty else pd.DatetimeIndex([])
    weeks = actual_dates.to_series().groupby(actual_dates.to_period("W-FRI")).last()
    run = json_file(option_file(options, "business", "source_run_config.json")) or {}
    output = []
    for row in records(latest.loc[latest["adopted"].eq(True)].sort_values("horizon_days")):
        h, key = row["horizon_days"], row["model"]
        config = configs[key]
        winner = rank.get(h)
        why = "原档案冻结后采用的生产观察配置"
        if winner:
            decision = "通过采用门槛" if key == winner["validation_candidate"] else "由 Naive 继续承担稳健推荐"
            why = (f"验证冠军 {winner['validation_candidate']}；2026 同样本 {winner['test_n']} 起点、"
                   f"冠军较 Naive MAE 改善 {winner['test_skill_pct']:+.2f}%，{decision}。")
        ledger = registered.get((key, h, row["origin"], row["due"]))
        verified = ledger and abs(row["prediction"] - ledger["prediction"]) < 1e-8
        forward = ("已按官方数据回填" if ledger["evaluation"] == "settled" else "已登记，待到期回填") if verified else "待核验"
        origin = pd.Timestamp(row["origin"])
        count = row["n_train"]
        last_due = row["last_train_available"][:10]
        start = origin - pd.DateOffset(years=run["window_years"]) if run.get("window_years") else None
        fit_range = f"截至 {row['origin']}，{count} 样本，最后可用标签或观测 {last_due}"
        if config["method"] == DIRECT and start is not None:
            dates = weeks[weeks.ge(start) & (weeks + pd.Timedelta(days=h)).le(origin)]
            if len(dates) == count and (dates.iat[-1] + pd.Timedelta(days=h)).date().isoformat() == last_due:
                fit_range = f"{dates.iat[0].date()} 至 {dates.iat[-1].date()}，{count} 个周起点，末标签到期 {last_due}"
            else:
                fit_range += f"，滚动窗口下限 {start.date()}"
        elif count:
            fit_range = (f"{(origin - pd.Timedelta(weeks=count - 1)).date()} 至 "
                         f"{origin.date()}，{count} 个 7 日采样点")
        metric = scores.get((h, key), {})
        output.append({"horizon_days": h, "model": key, "algorithm_id": config["family"],
                       "name": ALGORITHMS[config["family"]]["name"], "parameters": config["parameters"],
                       "fields": config["fields"], "external_factors": config["factor_groups"], "target": POINT,
                       "method": config["method"], "training_range": fit_range, "selection_reason": why,
                       "metrics": metric, "mae_skill_pct": metric.get("mae_skill_pct"), "forward": forward})
    return output


def build_model_catalog(options):
    focus = json_file(option_file(options, "home_explain", "explanation.json"))
    legacy = [legacy_config(row) for row in registry().values()]
    configurations = legacy + study_configs(options, focus)
    aliases = {c["key"]: c["family"] for c in configurations}
    aliases.update({r.family: aliases[r.key] for r in registry().values()})
    original = records(read_csv(option_file(options, "business", "point_metrics.csv")))
    nested = read_csv(option_file(options, "nested", "metrics.csv"))
    if not nested.empty:
        nested = nested.loc[nested["series"].eq("nr") & nested["target_type"].eq("index_endpoint")]
        predictions = read_csv(option_file(options, "nested", "predictions.csv"))
        if not predictions.empty:
            keys = ["series", "target_type", "horizon_days", "outer_year", "family"]
            selected = predictions.loc[predictions["series"].eq("nr") &
                                       predictions["target_type"].eq("index_endpoint"), keys + ["config"]]
            nested = nested.merge(selected.drop_duplicates(), on=keys, how="left", validate="one_to_one")
    family = read_csv(option_file(options, "home_family_trial", "metrics.csv"))
    if not family.empty:
        family["model"] = family["algorithm"] + "/" + family["features"]
    recursive = read_csv(getattr(options, "midterm_metrics", None)).rename(columns={"origin_year": "year"})
    portfolio = read_csv(option_file(options, "home_candidates", "metrics.csv"))
    sensitivity = read_csv(getattr(options, "factor_replay", None))
    history = ([dict(r, year=2026) for r in original] + records(nested) + records(family) +
               records(recursive) + records(portfolio) + records(sensitivity))
    algorithms = []
    for key, details in ALGORITHMS.items():
        configs = [c for c in configurations if c["family"] == key]
        stats = []
        for row in history:
            name = row.get("model", row.get("family"))
            if aliases.get(name, name) == key or key == name == "naive/none":
                stats.append(dict(row, model=name))
        # Cutoffs and exact start dates depend on the origin; retain that context in each replay artifact.
        methods = list(dict.fromkeys(c["method"] for c in configs))
        support = list(dict.fromkeys(g for c in configs for g in c["factor_groups"] if g != "历史价格"))
        algorithms.append({"id": key, **details, "configurations": configs, "historical": stats,
                           "aliases": [k for k, value in aliases.items() if value == key],
                           "input": "选取实际运行配置查看字段和方案证据",
                           "output": POINT, "external_factors": support or "无",
                           "training": ["约三年滚动拟合，直接模型使用已到期标签", *methods],
                           "horizons": [f"{h} 天（实验期限）" for h in HORIZONS]})
    return {"algorithms": algorithms, "aliases": aliases,
            "incumbents": incumbent_rows(options, {c["key"]: c for c in legacy}, original),
            "candidate90": configuration(focus["model"], "lightgbm", focus["parameters"], focus["feature_columns"],
                                         "签发点预测复现") if focus else None,
            "factor_groups": [{"id": key, "name": name, "status": status, "detail": detail}
                              for key, name, status, detail in FACTORS],
            "evidence": {"robust": "business/future_nodes.csv → market_reference.csv → prediction_ledger.csv",
                         "target": POINT}}
