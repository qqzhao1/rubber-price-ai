# 技术方法依据

- Chen Xu、Yao Xie（2021，ICML），*Conformal prediction interval for dynamic time-series*。以连续预测残差构建顺序区间。论文覆盖时间序列数据和区间有效性，与本项目的 NR 品级、时间尺度和采样频率不同。借鉴只使用已完成样本估计风险，当前使用较轻量的滚动残差方法。 [PMLR 原文](https://proceedings.mlr.press/v139/xu21h.html)
- Isaac Gibbs、Emmanuel Candès（2021，NeurIPS），*Adaptive Conformal Inference Under Distribution Shift*。研究在线覆盖率及分布漂移。采用已到期的误差回馈调整分位水平，并按起点波动率标准化。长周期标签存在延迟及重叠，本轮仅按历史观测覆盖评估。 [NeurIPS 原文](https://papers.neurips.cc/paper/2021/hash/0d441de75945e5acbc865406fc9a2559-Abstract.html)
- Chen Xu、Hanyang Jiang、Yao Xie（2023，ICML），*Sequential Predictive Conformal Inference for Time Series*。研究用序列依赖改进条件分位数预测，当前保留为可与自适应区间比较的方案。 [PMLR 原文](https://proceedings.mlr.press/v202/xu23r.html)
- 中国及泰国橡胶市场油价传导研究（2026，Economies）。官方全文列出原油、合成胶、可交割库存、汇率和汽车等解释变量。该研究使用另一套期间与识别方法。本项目先做 WTI 与月度 TSR20 增量敏感性，合成胶及库存等待连续且有发布日期的历史。 [出版原文](https://www.mdpi.com/2227-7099/14/6/222)
- 上期所天然橡胶 VMD–BiGRU 应用研究（Applied Soft Computing），用于短期价格预测。后续如果实现，应在滚动起点单独分解、检查重构，按近端与中期分别比较。当前先实测成本更低的 Ridge、LightGBM 和等权融合。 [出版原文](https://www.sciencedirect.com/science/article/pii/S1568494619305204)

代码使用已锁版本的 sklearn、LightGBM、statsmodels 和 pandas。开源代码候选见 [架构记录](architecture.md)，上表方法保持独立实现。文献里的跨市场时段、预测周期或误差值未直接用于采购模型排名。

- Souhaib Ben Taieb 与 Rob Hyndman（2014，ICML）研究单步递归与分期限直接预测的误差权衡。本项目递归路径与直接预测按同起点、同目标日分别评价。论文的提升方法和结果未用于直接替换现行模型。 [Boosting multi-step autoregressive forecasts](https://proceedings.mlr.press/v32/taieb14.html)
- Rob J Hyndman 与 George Athanasopoulos 的教材给出滚动预测起点、基准模型及区间评估实例。本轮用相同折的同一真值比较映射、直接预测和持平，用覆盖、宽度及区间分数共同评价。 [Forecasting: Principles and Practice](https://otexts.robjhyndman.com/fpp3/toolbox.html)

## 全球产业基本面实施

- Ghysels、Sinko 和 Valkanov（2007，*Econometric Reviews*），DOI `10.1080/07474930600972467`。将高低频滞后压缩为少量系数。本轮实跑可解释的固定分布滞后，比较最新月与三个月变动的组合。正式非线性 MIDAS 和预测参数选择留给新的样本外验证。 [出版原文](https://www.tandfonline.com/doi/full/10.1080/07474930600972467)
- Rao、Saraswathyamma 和 Sethuraj（1998，*Agricultural and Forest Meteorology*），DOI `10.1016/S0168-1923(98)00051-3`。局地橡胶树乳胶产量对不同时间窗的温度与降雨有不同反应。本轮输出 7–90 日气象窗口，局地试验结果不用于确定跨国价格预测的系数。 [出版原文](https://www.sciencedirect.com/science/article/pii/S0168192398000513)
- Li、Hou、Liu 等（2024，*Forests*），DOI `10.3390/f15101732`。用中国与泰国种植点通量和遥感估算干旱影响，支持使用具有种植代表性的局地观测，并区分土壤湿度与降雨。研究的响应变量为初级生产力，本轮没有把它转换为实际橡胶产量。 [出版原文](https://www.mdpi.com/1999-4907/15/10/1732)
- Pinitjitsamut（2026，*Economies*），DOI `10.3390/economies14060222`。用长期月度数据研究油价、合成橡胶与库存状态的联系。该机制支持将油、替代材料及库存分开验证。当前没有逐期版本的油或替代材料只作为诊断候选。 [出版原文](https://www.mdpi.com/2227-7099/14/6/222)
