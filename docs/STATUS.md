<!--
类型：项目当前状态与工作入口。
留：当前阶段、阻塞点、下一步动作与仍生效的关键决策边界。
改：状态或事实变化时直接改写原句，只留当前真相。
不写：按日期追加的运行流水账、测试次数、操作手册或旧状态（历史留在 Git）。
-->

# 当前状态（Status）

- **时间窗口**：开始 `2026-12-04 19:25:50`（UTC+8）｜ 48 小时上限 `2026-12-06 19:25:50`
- **运行基线**：`D:\Anaconda\envs\llm-dev\python.exe`（Python 3.10.18）｜ 阿里云百炼 OpenAI 兼容接口 ｜ 本目录独立 Git 仓（`main`）
- **文档入口**：[PRD](PRD.md)（需求不变量）｜ [RESEARCH](RESEARCH.md)（调研与取舍）｜ [ARCHITECTURE](ARCHITECTURE.md)（系统与评估契约）

## 当前阶段

**任务一与任务二全部代码、164 条离线单测、双版本冻结评测轨迹、工具契约 P1 热修、全链路展示面与评估可视化升级（`tappulse-eval inspect / plot`）及终版三章因果闭环演示成片（`temp/TapNow_Agent_演示录屏_王鸿.mp4`，`06:58`，`15.05 MB`，无音轨纯画面）均已验收就绪；待检视终版成片、上传网盘填入公开链接与 `开始与完成时间.txt` 后执行最终审计与打包**

- **三路轻量模型**：Agent 底座 `qwen3.7-flash` ｜ 主 Judge `deepseek-v4.1-flash`（`temperature=0`、关思考）｜ 抽样复评 Judge `kimi-k2.5`（`temperature=0`、关思考）。
- **全链路契约复核已闭环**：§1 数据层（commits `0efb2cb`、`7c1e24e`，指纹 `e6bbbc9481f2...`）、§2–§3 运行时与 Trace（commits `f254864`、`508dda8`）、§4 评估器与用例校准（commits `db2780a`、`848a14e`、`a5b7df2`）、`iter_v2` 证据引用守卫（commit `93b7a8d`）。
- **`baseline_v1` → `iter_v2` 实测闭环结果（`dev` + 一次性解封 `holdout`）**：
  - **目标病灶清零**：`iter_v2` 在 `30/90` 条会话触发 32 次 `unbacked_citation` 拦截，零工具幽灵引用失败在 `dev`（`24/60 → 0/60`）与 `holdout`（`11/30 → 0/30`）上**100% 归零**，合法只读拒绝 `edge_02` `3/3` 无损放行。
  - **跨切分统计显著提升**：`dev` 试验通过率 `38.3% → 60.0%`、用例多数决 `45.0% → 65.0%`、配对均值差 `+15.84`（95% CI `[+6.20, +26.37]`）；盲测 `holdout` 试验通过率 `36.7% → 56.7%`、多数决 `30.0% → 60.0%`、配对均值差 `+12.88`（95% CI `[+2.53, +22.32]`）；全量 30 题配对均值差 **`+14.85`**（95% CI `[+7.63, +22.96]`，多数决翻转 `1` 败 vs `8` 胜，精确 McNemar `p = 0.0391 < 0.05`；剔除不可靠维度 `D4` 后三切分试验通过率均稳健上升）。
  - **二阶瓶颈与后续契约热修**：真实查库（工具步数均值 `1.94 → 3.49`，P50 `9.7s → 14.7s`、P90 `19.2s → 39.3s`）后暴露长链路 `causal_overclaim`（`5 → 11` 次，含唯一回退题 `holdout` `amb_04`）及未去重 `COUNT(*)` 缺陷（`simple_01/03`）；在不污染冻结评估基线的前提下，已落地 P1 建议二工具契约热修（`get_schema.primary_key_notes`、`run_sql` 未去重静态告警与 `profile_data_quality.columns` 防呆说明），同题复测已稳定输出精确去重值 `324`。
- **CLI 产品化与终版录屏进度**：零参数入口 `tappulse`（含 OTel 三级 `/trace` 瀑布/单步/全量视图、`/report` 出版级双图、`--db data/sample_ad_creative.csv` 外部自有数据动态自省及离线 `tappulse trace`）与 `tappulse-eval`（含全景 `summary`、微观案例剖析 `inspect` 与 150 DPI 诊断双图 `plot`）均已验收；终版成片 `temp/TapNow_Agent_演示录屏_王鸿.mp4`（`06:58`，按 `01 产品演示 → 02 任务二评估诊断 → 03 Cursor 真人承接 simple_03 排障修复` 因果闭环剪辑）已逐帧质检通过。
- **下一步**：检视终版成片并上传网盘填入 `deliverables/任务一/录屏链接.md` → 更新 `deliverables/开始与完成时间.txt` → 确认终版提交 commit → 执行 `audit_and_pack.py --pack` 生成最终 `dist/王鸿_TapNow_Agent_笔试.zip`。

## 后续主干路线

`M2 任务一实现与单测` → `M3 采集 30 条基线 Trace & 留真实报错录屏素材` → `M4 任务二评估、分层分析与 Case Study` → `M5 落地 1 条改动并改后复评` → `M6 录屏收口、日志提炼与审计打包`

## 现行工程边界

- 代码全英文结构（`src/`、`tests/`、`data/`、`traces/`、`docs/`），中文交付文档集中于 `deliverables/`，打包脚本保持 zip 根目录英文工程完整可运行并映射 `任务一/`、`任务二/`、`开始与完成时间.txt`。
- 踩坑沉淀遵循「一坑一文件」放入 `docs/pitfalls/`，不污染现行文档正文。
