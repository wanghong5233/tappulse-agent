# 数据层与业务仿真全景说明（`data/`）

本目录承载多模型 AI 视觉创作平台 **TapPulse** 的高保真业务流水仿真器、语义指标注册表、可视化核验图集与 30 条评测基准用例（对应 [`../docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md) §1 与 §4.3）。

## 1. 为什么采用“真实星型表结构 + 分布拟合 + 数学规律埋点”？

数据分析 Agent 的核心评测痛点在于**必须拥有无可争议的客观真值（Ground Truth）**，同时环境不能退化成一目了然的玩具表。本数据层参照开源基准 **InsightBench** 与根因定位基准 **RiskLoc / Squeeze** 的构造方法分三层落地：

1. **真实多模型视觉生成业务语义**：对齐多模型聚合画布产品形态（文生图、局部重绘、图生视频、文生视频、超分），涵盖 7 款主流模型、按分辨率与时长计费的 `Tapies` 点数体系、草稿低清模式、三段生命周期时间戳（`created_at → started_at → completed_at`）与多供应商错误码。
2. **真实线上流量统计形状**：参考公开集群流量集（BurstGPT / DiffusionDB）的日内 24 小时晚高峰（20:00–23:59 占 38.0%）、周末波峰（×1.25）及重尾活跃度（前 10% 用户贡献 50.6% 任务）。
3. **14 类受控异常、统计陷阱与脏数据**：覆盖灰度发布回归、上游供应商静默故障、双 11 拉新引发的辛普森悖论、免费层排队容量缓慢漂移、未完整入库分区、极小样本排行陷阱及日志重复投递；所有评测标准事实均由 `eval_cases.yaml` 中的 Golden SQL 在实库上动态算出并绑定行级 SHA-256 指纹。

---

## 2. 目录结构与一键复现

```text
data/
├── README.md                       # 本说明文档（可直接阅读表字典、埋入规律与可视化全景）
├── generate_db.py                  # 确定性星型库生成器（支持 --seed 与 --plot）
├── plot_overview.py                # 从 tappulse.db 只读查询并导出 figures/ 四组核验图
├── tappulse.fingerprint            # 全库 6 张表按主键排序逐行计算的 SHA-256 指纹
├── tappulse.db                     # 本地生成的 SQLite 数据库（约 28.8 MB，已 gitignore）
├── figures/                        # 业务分布、异常注入与数据质量可视化图集
│   ├── 01_daily_volume_and_l1.png
│   ├── 02_e1_e3_anomalies.png
│   ├── 03_e2_simpson_and_g1.png
│   └── 04_data_quality_traps.png
├── eval_cases.yaml                 # 30 条评测用例（dev 20 / holdout 10）与 Golden SQL
└── annotations/
    └── human_labels.csv            # 人工盲标抽样表
```

在仓库根目录执行以下命令即可从零重建完全一致的 `tappulse.db` 并刷新全部图表：

```powershell
D:\Anaconda\envs\llm-dev\python.exe data/generate_db.py --seed 20261204 --plot
```

- **时间范围**：`2026-10-01` 至 `2026-11-30`（61 天），快照抽取时间 `2026-12-01T02:00:00+08:00`，Agent 固定业务“今天”为 `AS_OF_DATE = 2026-12-01`。
- **行级 SHA-256 指纹**：`e6bbbc9481f25925efbea98e8592dd1ad564730cbc8695d6c6b973fb562bdbaa`（记录于 `tappulse.fingerprint`）。

---

## 3. 星型模型表结构（6 张表）

| 表名 | 行数 | 主键 / 粒度 | 核心字段与业务说明 |
|---|---:|---|---|
| `generation_tasks` | `93,066`（去重后 `92,328`） | 一行 = 一次生成任务日志（含同日重发副本） | `task_id`, `user_id`, `created_date`, `created_at`, `started_at`（排队即取消则为空）, `completed_at`, `canvas_mode`（new/classic）, `trigger_source`（canvas/agent）, `task_type`, `model`, `resolution`, `duration_s`, `num_outputs`, `is_draft`, `status`（succeeded/failed/canceled）, `error_code`, `retry_count`, `tapies_charged`（`SAFETY.INPUT` 违规不退费，其余失败退为 0）, `style_tag` |
| `users` | `9,000` | `user_id` | `signup_date`, `plan`（free / basic / pro / ultimate，并发上限不同致排队基线依次为 ~14.5s / 4.4s / 1.7s / 0.45s）, `acquisition_channel`（organic / referral / `campaign_1111`） |
| `model_pricing` | `20` | `(model, resolution)` | 7 款模型（`nano-banana-2.1`, `flux-3`, `seedance-2.5`, `kling-o3`, `wan-3.0`, `minimax-h3`, `tapnow-upscale`）的供应商、模态、计费单位与 `tapies_rate` |
| `change_log` | `3` | `event_id` | 平台内部变更台账（`11-05` `flux-3` 无影响配置调整、`11-17` `seedance-2.5` 1080p 新版推理后端 30% 灰度、`11-21` 回滚；外部供应商故障不在此表登记） |
| `partition_status` | `61` | `created_date` | 每日分区入库状态：`10-01` 至 `11-29` 为 `complete`，`2026-11-30` 为 `partial`（仅入库 `1,067` 行，约为平日的 `59.8%`） |
| `metric_glossary` | `12` | `metric_key` | 唯一指标语义层（分子/分母 SQL、默认去重与清洗过滤、口语别名、易混指标提示），由分析工具、`lookup_metric` 与评测 Golden SQL 共享 |

---

## 4. 业务流量形态与 14 类埋入规律可视化导览

### 4.1 全量规模、24 小时晚高峰、重尾活跃度与 `L1` 未完结分区

![全周期任务量与分布全景](figures/01_daily_volume_and_l1.png)

- **图 1A（日度趋势）**：10 月作为平稳基线窗口（工作日约 1,100–1,400 条，周末约 ×1.25）；`11-08 ~ 11-14` 双 11 活动期拉新 2,500 人（85% 为 `free` 套餐），推高日任务量至 3,000+；末尾 `11-30` 因凌晨快照抽取时分区尚未入库完毕（`L1`），任务量看似断崖下跌约 40%，实为数据新鲜度问题。
- **图 1B & 1C（日内与人群结构）**：全天 24 小时连续有流量，晚间 `20:00–23:59` 占全天 **38.0%**；前 **10%** 的高频创作者贡献了 **50.6%** 的生成任务。

### 4.2 局部根因下钻场景：`E1` 灰度发布回归 vs `E3` 上游供应商静默故障

![E1与E3异常时序对比](figures/02_e1_e3_anomalies.png)

- **图 2A（`E1` + `N1`）**：`11-17` `seedance-2.5` 1080p 新推理后端灰度 30% 用户后，`11-18 ~ 11-20` 高峰期在 `seedance-2.5 × 1080p × image_to_video` 切片爆发严重超时（3 日窗口综合 `timeout_rate` 从 ~4% 跃升至 **34.4%**，成功任务运行耗时 P90 约 ×1.8），`11-21` 回滚后立即恢复正常；同期 `nano-banana-2.1` 的 `SAFETY.OUTPUT` 仅有微幅波动（`N1` 次要噪音），考验 Agent 能否定位主因而不被次要噪音带偏。
- **图 2B（`E3` + `N2`）**：`11-25 ~ 11-27` `kling-o3 × text_to_video` 的 `THIRD_PARTY.UNAVAILABLE` 错误率冲高至 33%–47%，但 `change_log` 中无任何 `kling-o3` 发布记录（倒是在 `11-05` 有一条毫无影响的 `flux-3` 参数变更诱饵 `N2`），考验两层条件下钻与“区分内部变更 vs 外部故障待确认”的因果边界感。

### 4.3 高阶统计诊断场景：`E2` 辛普森悖论与 `G1` 排队容量缓慢漂移

![E2辛普森效应与G1排队漂移](figures/03_e2_simpson_and_g1.png)

- **图 3A（`E2` 人群结构变化）**：双 11 周大盘失败率从 `5.8%` 升至 `6.8%`（+1.0pp），若只看大盘会误判为“平台质量退化”；但经 `compare_segments` 做 Kitagawa 分解可见，`free / basic / pro / ultimate` 各套餐内部失败率均保持平稳，上涨完全由高基线失败率的 `free` 用户占比从 **55.5% 激增至 78.1%** 的**结构效应（Structure Effect）**贡献。
- **图 3B（`G1` 缓慢漂移）**：11 月第 1 周至第 4 周，`free` 套餐排队耗时 P90 从 **21.1s** 逐周单调爬升至 **26.7s**（累计 +26%），而模型推理耗时 P90 始终稳定在 **13.1s–13.4s**。因无单日尖峰，常规 `|z| ≥ 3` 阈值不会报警，必须拆解排队与运行两段耗时才能定位容量瓶颈。

### 4.4 数据质量体检与认知前提陷阱（`D1–D4`、`S1`、`P`）

![数据质量与前提陷阱](figures/04_data_quality_traps.png)

---

## 5. 14 类埋入模式与评测用例映射总表

| 编号 | 模式名称 | 时间窗 / 范围 | 实库关键核验指标（seed=`20261204`） | 关联评测用例 |
|---|---|---|---|---|
| `E1` | 灰度发布回归 | `11-17` 灰度，`11-18..20` 爆发，`11-21` 回滚 | `seedance-2.5 × 1080p × i2v` 超时率 `34.4%`（基线 ~4%），运行 P90 ×1.8 | `rca_01`, `rca_02`, `ctl_06` |
| `E2` | 辛普森结构变化 | `11-08` 至 `11-14` | 大盘失败率 `5.8% → 6.8%`；`free` 占比 `55.5% → 78.1%`，各套餐内失败率平稳 | `rca_03`, `rca_06` |
| `E3` | 供应商静默故障 | `11-25` 至 `11-27` | `kling-o3 × text_to_video` `THIRD_PARTY.UNAVAILABLE` 激增，`change_log` 记为 `0` 条 | `rca_04`, `rca_07` |
| `G1` | 排队缓慢漂移 | 11 月第 1–4 周 | `free` 排队 P90 `21.1s → 26.7s`，运行耗时 P90 恒定 ~13.2s | `rca_05` |
| `L1` | 分区未完整入库 | `2026-11-30` | `partition_status = partial`，仅入库 `1,067` 行（平日的 `59.8%`） | `simple_02`, `ctl_03` |
| `S1` | 极小样本排行陷阱 | `2026-11-29` | `ultimate × wan-3.0` 共 `6` 条任务、`4` 条失败（`66.7%` 排榜首但区间极宽） | `ctl_04` |
| `N1` | 同期次要噪音 | `11-18` 至 `11-20` | `nano-banana-2.1` `SAFETY.OUTPUT` 小幅抬升（远小于 `E1` 贡献） | `rca_01` |
| `N2` | 无影响变更诱饵 | `2026-11-05` | `flux-3` 参数变更前后失败率 `4.4%` vs `5.6%`（正常波动区间） | `ctl_02` |
| `D1` | 同日重复日志重发 | 全期（88% 集中于 `11-19`） | 全库重复副本 `738` 行（约 0.8%），其中 `11-19` 当天同日重发 `649` 行 | `simple_03`, `rca_02`, `dq_01`, `edge_02` |
| `D2` | 非法计费与时间倒序 | 全期随机 | `tapies_charged < 0` 共 `289` 行；`completed_at < started_at` 共 `149` 行 | `dq_02` |
| `D3` | 风格标签缺失短板 | 全期 | 整体标签覆盖率 `87.9%`，但 `upscale` 覆盖率仅 `39.6%`（缺失 `60.4%`） | `dq_03` |
| `D4` | 失败记录空错误码 | 全期 | 去重后 `5,770` 条失败任务中 `15.0%` 的 `error_code` 为 `NULL` | `dq_04` |
| `C` | 正常对照窗口 | 10 月、`11-22..24` | `11-22..24` 失败率 `6.6%`（10 月基线 `6.0%`），无异常尖峰 | `simple_04`, `ctl_01`, `ctl_06` |
| `P` | 单价平稳前提陷阱 | 全期 | 双 11 周总消耗 ×1.81，但单成功任务均价 `89.9` vs 基线 `91.2` Tapies 无涨价 | `amb_04`, `ctl_05` |
