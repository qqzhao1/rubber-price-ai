# 开发进度

## 2026-12-04 | 环境与数据闭环

- 按现有 `main` 分支续做。开始时工作区干净，`origin` 指向目标仓库，`git ls-remote --heads origin main` 返回原提交 `a717fc3`。网络偶有连接重置，HTTP/1.1 重试成功。
- Windows Python 3.12.8、Node 24.22.3、Git 2.56.0。CPU 为 Core Ultra 5 125U（12 核/14 线程），内存 15.52 GiB，系统报告 Intel Graphics。PATH 中未发现 Docker、Compose、npm 或 NVIDIA CLI。当前使用本地 CPU。
- 已安装采集依赖并验过原有 4 项单测。审查原有忽略规则，已覆盖本地需求文件、原始数据、企业数据、密钥和权重。
- 基于原行情快照追加 3 个交易日，重新跑通 ECB、EIA、世界银行和 NASA 的公开接口；单次原油和部分站点传输失败经重试或官方替代入口继续。具体入口、质量指标和授权限制见 [数据源审计](docs/data_source_audit.md)。
- 核心命令为 `python -m scripts.extend_exchange_data --sessions 2026-12-01 2026-12-02 2026-12-03 --cache data/raw/daily_20261203 --out data/clean/exchange_contracts_20261203.csv` 与 `python -m scripts.collect_factors --through 2026-12-03 --cache data/raw/factors_20261203 --out data/clean/factors_20261203`。目标覆盖 2020-01-02 至 2026-12-03。
- 本阶段成果为本地有源数据快照、汇率可用日规则和可重跑的采集器。模型调优、回测和区间验收接续记录。

## 2026-12-04 | 完整算法调优和滚动回测

- 26 个候选、16 个模型/特征组合通过同口径五期限实验。验证 12,584 行，测试 3,216 行。测试前写出每个期限的冻结配置。
- 9 项单测、依赖检查、独立明细 MAE 重算和预测时序/完整性检查通过。已生成实际与预测曲线、30 天算法 MAE 图、跨期限热力图。
- 主实验通过 `python -m backend.backtesting.experiment --input data/clean/exchange_contracts_20261203.csv --fx data/clean/factors_20261203/usd_cny.csv --out data/backtests/nr_20261203` 执行。图由 `python -m scripts.plot_backtest data/backtests/nr_20261203` 生成。另以缩小候选集比较 3 年、5 年及扩展训练窗口。
- 14 天随机森林与 60 天 ARIMA 的候选测试 MAE 低于持平，改善分别为 2.18% 与 0.91%。7、30 和 90 天回落到持平。已导出 2026-12-03 起点的五期限预测及经验区间。区间测试覆盖 44.12%–68.18%，各期限暂未达到 80%。
- 数据阶段提交 `0e0bfb0`，已推送至 `origin/main`。本节与回测代码、图表脚本和测试一并进入下一阶段提交。生成行情、分析目录和完整企业需求原件均保存在本地。
- 下一阶段验证原油、库存和月度胶价的逐期发布信息，扩大前瞻独立样本，推进概率区间校准。后续阶段及外部依赖见 [任务清单](TASKS.md) 与 [已知问题](docs/known_issues.md)。
## 2026-12-05 | 多口径、逐模型可视化和前瞻签发

- 核实旧实验的 36,884 条行情、12,584 / 3,216 条预测、26 个参数配置及测试选型。此前本地提交 `bd80d07` 已同步到私有仓库。
- 新增 12 月 4 日官方 NR/RU 结算，输出 80 张 NR 模型期限历史图、16 张未来图及 11 张汇总图，每张有 300 DPI PNG 和 SVG。本地 HTML 可筛选查看。已将 80 个真实未来节点签发入台账。
- 20,416 条嵌套逐次预测及各口径指标由 `backend.backtesting.multifactor` 完成。新增 `market_delivery` 保存 NR/RU 三种口径的 220 张期限回放图、44 张未来图和 220 个未来节点。两个新图表目录合计核验 371 张图，每张均有 PNG 和 SVG。
- 已执行 13 项单测，核验未来节点及图表、到期门禁和新旧模型指标。风险区间 2026 年历史覆盖在本轮采用配置中提高到 65.79%–85.29%，30/60 天低于 80%。真实前瞻样本待到期。
- 采购侧先使用市场基准信号与条件式询价建议。下一阶段补齐库存、仓单和月度数据首发序列，持续评价前瞻结果。数据、运行和结果见 README 及 docs。
