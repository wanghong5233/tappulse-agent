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

**分模块契约对齐复核中 · §1 数据层已修复闭环并沉淀可视化，待继续复核 §2–§3（Agent Loop）与 §4（评估流水线）后统一重跑最终基线**

- **三路轻量模型（均已实测通过 `pytest -m live`）**：Agent 底座 `qwen3.7-flash` ｜ 主 Judge `deepseek-v4.1-flash`（`temperature=0`、关思考）｜ 抽样复评 Judge `kimi-k2.5`（`temperature=0`、关思考）。
- **§1 数据层复核与修正已闭环**：
  - 修复了 `data/generate_db.py` 跨切片核查发现的 3 处实现差距：① `D1` 改为同日原地日志重发（消除跨日克隆造成的 `total_rows - distinct_task_ids != duplicate_copies` 评估误判与负排队时长污染）；② 移除 `E1/E3` 窗口期的人工流量强灌（消除 `11-21` 回滚日 `1080p` 流量暴涨 6 倍的失真）；③ 补齐 24 小时连续日内分布、未开始即取消任务 `completed_at=None` 状态机一致性、前 10% 用户贡献 `50.6%` 任务重尾度以及各模型 10 月基线失败率 `3.8%–8.0%` 梯度，并新增 `test_realism_invariants_and_no_cross_date_corruption` 单测锁死。
  - 新库指纹已更新为 `e6bbbc9481f2...`（Golden 缓存已同步重算），并在 `data/README.md` + `data/figures/` 沉淀了四组高清全景可视化与 14 模式对照表。
- **注意**：仓库中现有的 `traces/baseline_v1/` 对应旧数据指纹 `9a5bfcbc59a2...`；按既定节奏，待 §2–§3（Loop & Trace）与 §4（评估模块）代码全部复核完毕后，再花约 3.2 元一次性重跑干净的 `baseline_v1`，随后完成 10 条盲标与单点迭代。
- **下一步**：复核 `ARCHITECTURE.md` 第二部分（§2–§3 Agent Loop、工具与 Trace）与源码的一致性 → 复核第三部分（§4 评估体系）→ 统一重跑最终基线。

## 后续主干路线

`M2 任务一实现与单测` → `M3 采集 30 条基线 Trace & 留真实报错录屏素材` → `M4 任务二评估、分层分析与 Case Study` → `M5 落地 1 条改动并改后复评` → `M6 录屏收口、日志提炼与审计打包`

## 现行工程边界

- 代码全英文结构（`src/`、`tests/`、`data/`、`traces/`、`docs/`），中文交付文档集中于 `deliverables/`，打包脚本保持 zip 根目录英文工程完整可运行并映射 `任务一/`、`任务二/`、`开始与完成时间.txt`。
- 踩坑沉淀遵循「一坑一文件」放入 `docs/pitfalls/`，不污染现行文档正文。
