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

**M3 重做中 · 模型改为低价档后须重跑基线**（Agent `qwen3.7-flash`、主 Judge `deepseek-v4.1-flash`、复评 Judge `kimi-k2.5`；此前用 `qwen3.8-flash` / `deepseek-v4-pro-0813` / `kimi-k3` 跑过一遍 `baseline_v1`，成本偏高，仅作历史）。

- **阻塞**：百炼账号当前对所有模型（含千问）返回 `Arrearage`（欠费拒绝），须先在控制台确认余额与按量计费状态；恢复后先实测三个新模型的合约，再重跑基线与重评。`traces/baseline_v1/` 里的现有产物与 `calibration.json` 来自旧模型，不可引用，也尚未提交。
- **待人工**：① 通读 `data/eval_cases.yaml` 的 30 条用例措辞；② 新基线出来后，对 `data/annotations/human_labels.csv` 抽出的 10 条做盲标（旧模型的盲标会话文件作废）。
- **下一步**：账号恢复 → 实测三个新模型 → 用新模型重跑 `baseline_v1`（先删旧产物）→ 主 Judge 打分、复评抽样 → `calibrate --perturb` → 提交基线产物 → 分层分析与 Case Study → 落地 1 条改动并用 dev 复评，holdout 在改动确定前由 `analyze` 封存。

## 后续主干路线

`M2 任务一实现与单测` → `M3 采集 30 条基线 Trace & 留真实报错录屏素材` → `M4 任务二评估、分层分析与 Case Study` → `M5 落地 1 条改动并改后复评` → `M6 录屏收口、日志提炼与审计打包`

## 现行工程边界

- 代码全英文结构（`src/`、`tests/`、`data/`、`traces/`、`docs/`），中文交付文档集中于 `deliverables/`，打包脚本保持 zip 根目录英文工程完整可运行并映射 `任务一/`、`任务二/`、`开始与完成时间.txt`。
- 踩坑沉淀遵循「一坑一文件」放入 `docs/pitfalls/`，不污染现行文档正文。
