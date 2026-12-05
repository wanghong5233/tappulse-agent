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

**分模块契约对齐复核中 · §1 数据层与 §2–§3（Agent Runtime & Trace）已完成对齐收口，待复核 §4（评估流水线）后统一重跑最终基线**

- **三路轻量模型（均已实测通过 `pytest -m live`）**：Agent 底座 `qwen3.7-flash` ｜ 主 Judge `deepseek-v4.1-flash`（`temperature=0`、关思考）｜ 抽样复评 Judge `kimi-k2.5`（`temperature=0`、关思考）。
- **§1 数据层复核与修正已闭环（commits `0efb2cb`、`7c1e24e`）**：
  - 修复 `D1` 同日原地重发、移除 `E1/E3` 人工流量强灌、补齐 24 小时连续日内分布与状态机一致性，新库指纹 `e6bbbc9481f2...`，并沉淀 `data/README.md` 与 `data/figures/` 四联分布看板。
- **§2–§3 Agent Runtime 与 Trace 复核与骨架加固已完成（待审阅提交）**：
  - 确立 `trace.py` 留在 `tapnow_agent` 作为单向生产端并将 Span 属性拼装下沉至 `TraceRecorder` 语义方法；引入 `PromptBuilder` 四层组装（预留外部上下文槽，不引入动态 Skill 以防退化为软编码脚本）。
  - 重构四维上下文管理（Pinning 保护 `get_schema` / `lookup_metric` 会话级元数据、跨轮立即裁剪报错/缓存废步骤、确定性微摘要压缩、可插拔 `ArtifactStore` 外置保存未截断完整结构化产出）。
  - 新增显式工具权限状态机 `permissions.py`（`proposed -> policy_eval -> allowed / approval_required / denied -> blocked / aborted`），修复同轮二次越权零重试阻断（`permission_abort`）与夹杂普通查询洗白计数漏洞；补齐 CLI `/report` 与 `report` 子命令、Trace `cache_hits` 拆分、`Filters` 空值说明与 `AIza` / 活跃环境变量密钥扫描（离线单测增至 149 条全绿）。
- **注意**：仓库中现有的 `traces/baseline_v1/` 对应旧数据指纹 `9a5bfcbc59a2...`；待 §4（评估流水线）代码复核完毕后，一次性重跑干净的 `baseline_v1`，随后完成 10 条盲标与单点迭代。
- **下一步**：审阅并提交 §2–§3 改动 → 复核 `ARCHITECTURE.md` 第三部分（§4 评估流水线与评分校准）与 `src/tapnow_eval/` 源码的一致性 → 统一重跑最终基线。

## 后续主干路线

`M2 任务一实现与单测` → `M3 采集 30 条基线 Trace & 留真实报错录屏素材` → `M4 任务二评估、分层分析与 Case Study` → `M5 落地 1 条改动并改后复评` → `M6 录屏收口、日志提炼与审计打包`

## 现行工程边界

- 代码全英文结构（`src/`、`tests/`、`data/`、`traces/`、`docs/`），中文交付文档集中于 `deliverables/`，打包脚本保持 zip 根目录英文工程完整可运行并映射 `任务一/`、`任务二/`、`开始与完成时间.txt`。
- 踩坑沉淀遵循「一坑一文件」放入 `docs/pitfalls/`，不污染现行文档正文。
