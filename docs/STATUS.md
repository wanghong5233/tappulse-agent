# Project Status & Decision Ledger

- **开始时间**：`2026-12-04 19:25:50`（UTC+8）
- **48 小时上限**：`2026-12-06 19:25:50`（早于 12-10 邮件截止）
- **运行环境**：复用 `D:\Anaconda\envs\llm-dev\python.exe`（Python 3.10.18）
- **LLM 接口**：阿里云百炼（DashScope OpenAI 兼容模式，配置在本地 `.env`）
- **Git 仓库**：当前目录独立 Git 仓（`main` 分支，`0材料/` 与 `.cursor/` 均被 `.gitignore` 排除）

---

## 阶段里程碑

| 阶段 | 目标 | 状态 | 核心产物 |
|---|---|---|---|
| **M0 工程初始化** | 目录结构、独立 Git、Rule/Skill、审计打包脚本、`docs/` 建档 | **已完成** | `pyproject.toml`, `docs/*`, `.cursor/*` |
| **M1 方案拍板 & API 探活** | 确认 `docs/PRD.md` & `docs/ARCHITECTURE.md` + 跑通阿里百炼 Function Calling | **待确认** | `.env` 连通性验证 |
| **M2 任务一开发与联调** | 本地 SQLite 模拟库 + 手撸 Agent Loop + 5 工具 + JSONL Trace + 单测 | 待开始 | `src/tapnow_agent/`, `data/`, `tests/` |
| **M3 基线 Trace 采集** | 跑满 30 条分层评测集，产出 `traces/baseline_v1.jsonl` + 留真实报错录屏素材 | 待开始 | `traces/baseline_v1.jsonl` |
| **M4 任务二评估与分析** | 规则 + 独立 Judge 评估脚本 + 多切面分层统计 + 2–3 条 Case Study + 3 条迭代建议 | 待开始 | `src/tapnow_eval/`, `deliverables/任务二/*` |
| **M5 闭环复评（加分）** | 落地 1 条高置信改动，重跑 30 条产出 `traces/iter_v2.jsonl`，对比改前/改后 | 待开始 | `deliverables/任务二/改后复评.md` |
| **M6 录屏、日志与交卷** | 5–10 分钟录屏上传 + 收口 `ai_workflow_log.md` + 填完成时间 + 审计打包 zip | 待开始 | `dist/王鸿_TapNow_Agent_笔试.zip` |

---

## 关键决策记录（ADR 摘要）

1. **代码与交付解耦**：代码采用标准英文 Python 工程（`src/tapnow_agent/`、`src/tapnow_eval/`、`tests/`、`data/`、`traces/`、`docs/`）；中文交付文档收口在 `deliverables/`；打包脚本保持根目录英文工程完整可运行，同时将中文交付文档映射到 zip 顶层 `任务一/`、`任务二/`、`开始与完成时间.txt`。
2. **Skill 极简原则**：不盲抄上层通用开发 skill，仅保留 1 条 15 行常驻规则 + 3 个正交项目 Skill（`tapnow-agent-ds-eval`、`tapnow-exam-workflow`、`tapnow-submission-audit`）。
3. **日志去噪原则**：`deliverables/任务一/ai_workflow_log.md` 只记录架构拆解、3–5 条关键 Prompt、真实踩坑纠偏与验收证据，不记杂活流水账；开发踩坑先落 `docs/pitfalls/`。
