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

**M3 完成、M4 进行中 · `baseline_v1`（30×3，90/90 会话）已采集，主 Judge 已完整打分，复评 Judge 未补全**（Agent `qwen3.8-flash`、主 Judge `deepseek-v4-pro-0813`、复评 Judge `kimi-k3`）。

- **阻塞**：复评 Judge 重评时 90 条中有 34 条返回账号侧 `Arrearage`（欠费拒绝），须先确认百炼账号余额与按量计费状态，再补跑 `score --judge secondary`，然后重跑 `calibrate --perturb`（目前的 `calibration.json` 基于不完整数据，不可引用）。
- **待人工**：① 通读 `data/eval_cases.yaml` 的 30 条用例措辞；② 对 `data/annotations/human_labels.csv` 里的 10 条做盲标（`temp/casefiles/` 已生成盲版会话文件）。
- **下一步**：复评补全与校准重跑 → 提交 `baseline_v1` 采集产物 → 分层分析与 Case Study → 落地 1 条改动并用 dev 复评，holdout 在改动确定前由 `analyze` 封存。
- **基线要点（主 Judge）**：通过 29/90；48 次会话触发 G4（步数上限）；`multi_hop_rca` 21 次全未通过。

## 后续主干路线

`M2 任务一实现与单测` → `M3 采集 30 条基线 Trace & 留真实报错录屏素材` → `M4 任务二评估、分层分析与 Case Study` → `M5 落地 1 条改动并改后复评` → `M6 录屏收口、日志提炼与审计打包`

## 现行工程边界

- 代码全英文结构（`src/`、`tests/`、`data/`、`traces/`、`docs/`），中文交付文档集中于 `deliverables/`，打包脚本保持 zip 根目录英文工程完整可运行并映射 `任务一/`、`任务二/`、`开始与完成时间.txt`。
- 踩坑沉淀遵循「一坑一文件」放入 `docs/pitfalls/`，不污染现行文档正文。
