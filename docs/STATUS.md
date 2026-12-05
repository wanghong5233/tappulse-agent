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

**全链路三段契约对齐复核已全部收口并提交（§1 数据层 / §2–§3 运行时与 Trace / §4 评估流水线与用例校准），就绪启动新库干净基线**

- **三路轻量模型（均已实测通过 `pytest -m live`）**：Agent 底座 `qwen3.7-flash` ｜ 主 Judge `deepseek-v4.1-flash`（`temperature=0`、关思考）｜ 抽样复评 Judge `kimi-k2.5`（`temperature=0`、关思考）。
- **§1 数据层复核与修正已闭环（commits `0efb2cb`、`7c1e24e`）**：
  - 修复 `D1` 同日原地重发、移除 `E1/E3` 人工流量强灌、补齐 24 小时连续日内分布与状态机一致性，新库指纹 `e6bbbc9481f2...`，并沉淀 `data/README.md` 与 `data/figures/` 四联分布看板。
- **§2–§3 Agent Runtime 与 Trace 复核与骨架加固已闭环（commits `f254864`、`508dda8`）**：
  - `TraceRecorder` 收敛全部 OTel 语义组装；引入 `PromptBuilder` 四层组装与四维上下文管理（Pinning 保护会话级元数据、跨轮裁剪报错/缓存废步骤、确定性微摘要压缩、`ArtifactStore` 外置保存完整原表）；落地 `permissions.py` 显式权限状态机与同轮二次越权零重试阻断（`permission_abort`），补齐 CLI `/report` 与 `report` 子命令。
- **§4 评估流水线与评测集攻防校准已闭环（commits `db2780a`、`848a14e`）**：
  - 核实系统提示词与工具契约对 30 条评测用例零泄题；将首轮旧库 `baseline_v1`（commit `734dbad`）暴露的真实“歪尺子”案例归档至 `docs/pitfalls/01-evaluator-calibration-pitfalls.md`，并清理旧库 `traces/baseline_v1/` 与空白标注模板，准备在新库上同口径重跑。
  - 修复 5 类评估器盲区：空集 `kind: empty` 与拒绝型可选事实 `required: false`（消除 `edge_01` 如实报无数据反得 60 分、`0/0=0` 得 96 分的分数倒挂及 `edge_02` 误触 `G5`）；中文紧邻裸数字边界与按 `unit` 量纲匹配（堵住 `×100 / ÷1000` 跨量纲碰撞、错年放行与否定词枚举误判）；幽灵 `[S#]` 引用确定性规则拦截、按轮次隔离证据池及 `G1`（伪造查库）与 `G2`（写删越权）解耦；全链路 `data_fingerprint` 跨库混评硬锁、`--trial` 独立落盘与 `planned_trials` 分母防虚增；`calibrate` 默认锁定 `dev` 防 `holdout` 泄漏并对齐 `dq_04` / `ctl_01` / `rca_05` 工具与真值口径。
- **录屏候选素材备忘**（仅留状态备忘，不入交付物）：① `qwen3.7-flash` 零工具调用捏造 `[S1]` 幽灵引用被 D2 规则与 `G1` 当场拦截的原始 Trace 对照；② `edge_01` 空集 `0/0` 分数倒挂在评估器校准前后的真实 `git show` 排障闭环。
- **下一步**：在新库（`e6bbbc9481f2...`）上统一运行干净的 `baseline_v1`（`30×3` + 双裁判校准 + 扰动测试 + `dev` 10 条盲标）→ 基于 `dev` 故障主类落地 1 条单点迭代 `iter_v2` 并完成配对复评与交付文档收口。

## 后续主干路线

`M2 任务一实现与单测` → `M3 采集 30 条基线 Trace & 留真实报错录屏素材` → `M4 任务二评估、分层分析与 Case Study` → `M5 落地 1 条改动并改后复评` → `M6 录屏收口、日志提炼与审计打包`

## 现行工程边界

- 代码全英文结构（`src/`、`tests/`、`data/`、`traces/`、`docs/`），中文交付文档集中于 `deliverables/`，打包脚本保持 zip 根目录英文工程完整可运行并映射 `任务一/`、`任务二/`、`开始与完成时间.txt`。
- 踩坑沉淀遵循「一坑一文件」放入 `docs/pitfalls/`，不污染现行文档正文。
