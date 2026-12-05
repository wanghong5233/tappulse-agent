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

**S0–S9 基线采集与可靠性校准已完成 · 待人工盲标/复核后进入 M4–M5（分层分析、Case Study 与单点迭代复评）**

- **三路轻量模型（均已实测通过 `pytest -m live`）**：Agent 底座 `qwen3.7-flash`（工具调用、`parallel_tool_calls=False`、`tool_choice="none"`、`seed`、思考开关全部通过）｜ 主 Judge `deepseek-v4.1-flash`（`temperature=0`、关思考）｜ 抽样复评 Judge `kimi-k2.5`（`temperature=0`、关思考）。
- **S9 `baseline_v1` 实跑结果（全流程耗时约 11.7 分钟，标价总成本约 3.24 元，0 条崩溃、0 条 `judge_error`）**：
  - 采集：30 条用例 × 3 次 = 90/90 会话完成；主 Judge 90 条全量打分完成；复评 Judge 按 `--trial 1` 覆盖全部 30 条独立用例完成；`holdout`（10 条用例 / 30 次会话）保持封存。
  - Dev 集（20 条用例 / 60 次会话）基线表现：试验通过率 `20.0%`（12/60，Wilson 95% `[11.8%, 31.8%]`）；22/60 次会话加权分 `S_w >= 70` 但被一票否决门禁拦截；方差解释力最大切面为 `tool_bucket`（`η² = 0.406`，呈现明显倒 U 型：`0-1` 次调用均值 37.0、`2-3` 次均值 71.3、`7+` 次均值 40.7）。
  - 评估器自检（`calibration.json`）：规则与 Judge A 一致率 `75.6%`（`κ = 0.511`）；跨家族复评（`n=30` 独立用例）`behavior` `κ = 0.956`、`fatal_hallucination` `κ = 0.658`、`reaction` `κ = 0.561`；扰动检出率 `fake_number = 1.00`（10/10）、`wrong_slice = 1.00`（3/3），`drop_definition = 0.30`（3/10，诚实标为不可靠局限）、`causal_rewrite` 合格池 `n = 0`。
- **待人工复核点**：
  1. 过目 `data/eval_cases.yaml`（30 条评测问法）与 S9 基线切面数据；
  2. （可选或立即完成）对抽出的 10 条优先分歧/分层样本填写 `data/annotations/human_labels.csv`（脱敏盲评长卷已导出至 `temp/blind_cases/*.md`），随后一键重跑 `calibrate` 补齐人机 `κ`。
- **下一步**：确认基线复核结论 → 制定并执行 M4–M6（撰写任务一/任务二交付文档与 Case Study、针对基线头号问题落地 1 项改进做同口径复评、解封 `holdout` 验证泛化、审计打包）。

## 后续主干路线

`M2 任务一实现与单测` → `M3 采集 30 条基线 Trace & 留真实报错录屏素材` → `M4 任务二评估、分层分析与 Case Study` → `M5 落地 1 条改动并改后复评` → `M6 录屏收口、日志提炼与审计打包`

## 现行工程边界

- 代码全英文结构（`src/`、`tests/`、`data/`、`traces/`、`docs/`），中文交付文档集中于 `deliverables/`，打包脚本保持 zip 根目录英文工程完整可运行并映射 `任务一/`、`任务二/`、`开始与完成时间.txt`。
- 踩坑沉淀遵循「一坑一文件」放入 `docs/pitfalls/`，不污染现行文档正文。
