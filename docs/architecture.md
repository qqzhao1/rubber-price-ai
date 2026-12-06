# 当前架构

| 层 | 入口和文件 | 选择原因 |
| --- | --- | --- |
| 历史归档 | `scripts/collect_exchange_data.py`，原始年档在 `data/raw` | 读取官方年档，保留原文件和 SHA-256 |
| 交易日追加 | `scripts/extend_exchange_data.py`，输入已确认交易日，输出新 CSV 及来源清单 | 逐日报告降低反复下载年度归档的成本，原有快照可重跑 |
| 外部数据 | `scripts/collect_factors.py`，按源下载、清洗并记录接口状态和 SHA-256 | 每个来源可单独获取，并可重复使用快照 |
| 特征与时序 | `backend/backtesting/rolling.py`、`experiment.py` | 复用已有指数、滞后特征和标签成熟规则，新增 ECB 按可用日对齐 |
| 模型 | `backend/backtesting/candidates.py` | 定义可枚举配置、拟合和统一预测输出。训练集中标准化，默认单线程 CPU |
| 回测及交付 | `experiment.py`、`scripts/plot_backtest.py`、`data/backtests/<run>` | 每次保留输入哈希、预测、验证锁定配置、各尺度指标和可核对图表 |

本阶段使用本地 CSV 和 JSON，方便在无 Docker、无数据库的机器上运行。Raw、Clean 与回测输出采用不同目录，特征集及最新预测随回测运行记录，数据库、服务 API、看板和调度接口将在后续阶段接入。保存的是实验配置和预测明细，部署版模型序列化接口待实现。

## 已审阅的开源实现

- QuantMind 的数据、因子、训练、回测与部署结构具有参考价值。产品主流程为多市场量化交易，AGPL-3.0 代码复用需另行审查。本项目独立实现指数与采购口径。 [QuantMind](https://github.com/qusong0627/QuantMind)
- AKShare 可用于候选接口发现。主行情用交易所原始档案和日报直接建立血缘，避免把聚合工具作为原始数据出处。 [AKShare](https://github.com/akfamily/akshare)
- skforecast 的重训练、外生变量和递归接口可供后续设计参考。现用 statsmodels 0.14.6 和独立回测代码，以支持自然日标签及逐期限成熟训练。 [skforecast](https://github.com/skforecast/skforecast) · [statsmodels](https://www.statsmodels.org/stable/statespace.html)
- 本轮模型依赖固定在 `requirements-backtest.txt`。XGBoost 使用 CPU 软件包，CatBoost、LightGBM 和 sklearn 走 CPU。后续引入部署端依赖时独立验证版本和许可证。

## 产业基本面扩展

采集由 DOSM/ALFRED、NOAA/NASA、GDACS 分进程写本地只新建快照。原始资料、逐项发布时间和来源哈希不进入 Git。模型前把数据整理成同一时间字段格式，严格和滞后实验分别运行。新预测输出支持同源或跨源的共同评价网格。

时序研究入口为 `backend.backtesting.fundamental_replay`。数据质量与时间对齐在 `fundamental_features`，统一概率和点误差在 `fundamental_metrics`，图表在 `fundamental_plots`。90 天随机森林候选及长周期 TSR20 月基准为各自独立入口。GDACS 快照和人工压力幅度只做事件监测与情景分析。工作台读取真实输出清单和签发摘要，原有采用规则由原应用维持。
