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

**M2/M4 之间 · 评估代码主体已实现**（数据、6 个工具、Agent 循环、Trace、命令行入口、30 条评测用例与 golden 查询、Runner、四维评分器、三路 Judge、合成与门禁、Judge 可靠性检验、分层分析与配对对比均已实现并通过无 token 单测）。

- **待确认 / 阻塞**：本地 `.env` 填入百炼 API Key，确定 Agent 底座模型与两个不同家族的 Judge 模型；真实调用尚未发生，工具调用、`tool_choice="none"`、思考模式与 `seed` 的兼容性待实测；Judge 提示词未经真实模型验证。
- **待人工**：通读 `data/eval_cases.yaml` 的 30 条用例措辞（用例措辞决定评测难度，须本人认可）。
- **下一步**：`.env` 就绪后依次执行 `python -m tapnow_eval run → score → calibrate`，跑基线 `baseline_v1`（30×3）、跨家族复评与扰动检验；用 `casefile --blind` 标 10 条人工样本；holdout 在改动确定前由 `analyze` 封存。

## 后续主干路线

`M2 任务一实现与单测` → `M3 采集 30 条基线 Trace & 留真实报错录屏素材` → `M4 任务二评估、分层分析与 Case Study` → `M5 落地 1 条改动并改后复评` → `M6 录屏收口、日志提炼与审计打包`

## 现行工程边界

- 代码全英文结构（`src/`、`tests/`、`data/`、`traces/`、`docs/`），中文交付文档集中于 `deliverables/`，打包脚本保持 zip 根目录英文工程完整可运行并映射 `任务一/`、`任务二/`、`开始与完成时间.txt`。
- 踩坑沉淀遵循「一坑一文件」放入 `docs/pitfalls/`，不污染现行文档正文。
