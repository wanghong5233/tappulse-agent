# TapPulse · AI 视觉创作引擎数据诊断 Agent 与离线评估体系

面向多模型 AI 视觉创作平台运行流水的只读数据诊断 Agent（`tapnow_agent`）与确定性规则 + 跨家族三路 Judge 离线评估体系（`tapnow_eval`）。

- **演示录屏**：<https://wh5233.me/videos/tappulse-agent-demo.mp4>
- **工程规格文档**：[`docs/PRD.md`](docs/PRD.md) ｜ [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) ｜ [`docs/RESEARCH.md`](docs/RESEARCH.md) ｜ [`docs/pitfalls/01-evaluator-calibration-pitfalls.md`](docs/pitfalls/01-evaluator-calibration-pitfalls.md)

## 系统架构

![TapPulse 数据诊断 Agent 与离线评估联动架构](docs/assets/architecture.png)

- **零编排框架 Agent Harness（`tapnow_agent`）**：基于 OpenAI SDK 手写 `Agent Loop`、四维上下文管理（分层保护 / 历史废步裁剪 / 确定性微摘要压缩 / `ArtifactStore` 外置）、工具权限状态机 + SQLite `set_authorizer` 引擎级只读沙箱，逐字落盘 OpenTelemetry GenAI 语义可回放 Trace。
- **离线评估与裁判校准闭环（`tapnow_eval`）**：在含结构变化、灰度回归、上游故障、分区不全与小样本陷阱的 9.5 万行合成基准库上，结合确定性数字溯源规则与跨家族三路解耦 Judge，先做扰动检出率与跨家族 Cohen's κ 裁判校准，再通过 5 条 Veto 硬门禁拦截“文笔漂亮但结论致命”的伪高分样本，严格区分 `dev`（20 例）与盲测 `holdout`（10 例）。

## 离线评估与单点迭代结果（`baseline_v1` → `iter_v2`）

单变量对照锁定模型、系统提示词、工具签名与数据库快照，仅在 Harness 出口植入确定性 `unbacked_citation` 守卫（拦截幽灵 `[S#]` 引用与零工具编造百分比），在 `30 用例 × 3 试验`（`90 vs 90` 会话，0 崩溃）上的配对复评结果：

| 切分 | 版本 | 试验通过率（Wilson 95% CI） | 用例多数决 | `pass^3`（3/3） | `S_final` 均值 ± SD | `ΔS_final`（95% Bootstrap CI） |
|---|---|---:|---:|---:|---:|---:|
| **`dev`**（20 例 / 60 次） | `baseline_v1` → **`iter_v2`** | `38.3%` → **`60.0%`** | `45.0%` → **`65.0%`** | `20.0%` → **`45.0%`** | `59.10` → **`74.94`** | **`+15.84`**（`[+6.20, +26.37]`） |
| **`holdout`**（10 例 / 30 次盲测） | `baseline_v1` → **`iter_v2`** | `36.7%` → **`56.7%`** | `30.0%` → **`60.0%`** | `10.0%` → **`20.0%`** | `57.37` → **`70.25`** | **`+12.88`**（`[+2.53, +22.32]`） |
| **`all`**（30 例 / 90 次） | `baseline_v1` → **`iter_v2`** | `37.8%` → **`58.9%`** | `40.0%` → **`63.3%`** | `16.7%` → **`36.7%`** | `58.53` → **`73.38`** | **`+14.85`**（`[+7.63, +22.96]`，McNemar `p=0.039`） |

- 零工具幽灵引用失败由 **`35/90` 归零（`0/90`）**，合法只读拒绝零误伤（`3/3` 满分放行）；G1 致命幻觉门禁率由 `52.2%` 降至 **`23.3%`**。
- 评估同时暴露二阶瓶颈：长链路多步推理中通过率随工具步数显著衰减（Spearman `ρ = -0.537`：`2–3` 步 `75%` → `4–6` 步 `44%` → `7+` 步 `14%`），并定位出 24 次 `S_w ≥ 80` 却因字段误读或因果过度推断被门禁拦截的伪高分样本。

![6 大业务场景配对复评提升](docs/assets/eval_paired_lift.png)

![Veto 伪高分拦截与多步工具链可靠性衰减](docs/assets/eval_veto_and_decay.png)

## 项目结构

```text
.
├── src/
│   ├── tapnow_agent/        # 数据诊断 Agent：手撸 Agent Loop、权限状态机、四维上下文、6 只读工具、OTel Trace
│   └── tapnow_eval/         # 离线评估体系：确定性规则 + 跨家族三路 Judge、校准、分层统计与配对检验
├── data/                    # 确定性业务数据库生成器（generate_db.py）、30 条评测集（eval_cases.yaml）与样例 CSV
├── traces/                  # 运行落盘轨迹（baseline_v1 / iter_v2 的 sessions.jsonl、评分与分层表）
├── docs/                    # 工程设计规格文档（PRD / RESEARCH / ARCHITECTURE / pitfalls）
├── tests/                   # 164 条零网络开销离线单元测试（SQL 引擎沙箱、循环守卫、评分器与统计检验）
├── pyproject.toml           # 精简依赖声明与 CLI 入口（tappulse / tappulse-eval）
├── requirements.txt         # 与 pyproject.toml 对齐的最小依赖清单
└── .env.example             # 阿里云百炼（或任意 OpenAI 兼容接口）配置模板
```

## 快速开始（本地 3 步跑通）

### 1. 安装依赖与准备环境变量

环境要求 Python 3.10+：

```bash
pip install -e .
```

复制 `.env.example` 为 `.env`，填入 OpenAI 兼容 API Key（默认对接阿里云百炼 DashScope）：

```bash
cp .env.example .env
# 编辑 .env 填入 LLM_API_KEY（Judge 若共用同一平台可留空 JUDGE_API_KEY 自动复用）
```

若本地尚未生成业务 SQLite 数据库 `data/tappulse.db`（固定种子 `20261204`，含数据内容 SHA-256 指纹校验），运行：

```bash
python data/generate_db.py
```

### 2. 运行 TapPulse 自主数据诊断 Agent

安装后可直接输入极简命令 `tappulse`（或 `python -m tapnow_agent`）进入交互式诊断终端：

```bash
# 方式 A（推荐）：零参数直接进入多轮交互式会话
# 内置快捷指令：/trace 查看瀑布轨迹（支持 /trace S#、/trace full） | /report 导出图表报告 | /new 新会话 | /exit 退出
tappulse

# 方式 B：单次提问（实时流式回显工具调用树并将 OTel Trace 写入 traces/adhoc/sessions.jsonl）
tappulse ask "11 月 18 号前后失败率是不是出问题了？帮我查查原因"

# 方式 C：从已有会话轨迹直接查看瀑布树或渲染可视化报告与 PNG 图表
tappulse trace --trace-dir traces/iter_v2 --trace-id iter_v2.rca_01.t1
tappulse report --trace-dir traces/baseline_v1 --trace-id baseline_v1.rca_04.t1

# 方式 D：直接挂载自有业务数据文件（任意 SQLite .db 或本地 .csv，自动动态自省表结构并开启只读沙箱）
tappulse --db data/sample_ad_creative.csv
```

### 3. 运行离线评估、信度校准与改后配对复评

```bash
# 零参数快速总览：裁判信度校准 + 改前 vs 改后（baseline_v1 → iter_v2）跨切分复评与翻转明细
tappulse-eval

# 微观 Case 剖析（评分理由、Veto 门禁截断与模拟用户反馈）与 150 DPI 诊断双图生成
tappulse-eval inspect simple_02 rca_03 simple_03
tappulse-eval plot

# 1) 批量运行 30 条评测用例 × 3 次独立试验
python -m tapnow_eval run --run-version baseline_v1 --trials 3 --workers 4

# 2) 规则 + 跨家族三路独立 Judge 评分（可选 --judge secondary 跑第二家族复评算 Kappa）
python -m tapnow_eval score --run-version baseline_v1 --judge primary --workers 4

# 3) 开发集裁判可靠性校准（已知方向扰动测试 + 跨家族 Kappa + 规则与 Judge 交叉核对）
python -m tapnow_eval calibrate --run-version baseline_v1 --split dev --perturb

# 4) 开发集多切面分层分析、分位数、η² 排序与预登记假设检验（改动锁定前 holdout 自动封存阻断）
python -m tapnow_eval analyze --run-version baseline_v1 --split dev

# 5) 改动落地跑完 iter_v2 后，解封 holdout 执行配对 Bootstrap CI 与精确 McNemar 检验
python -m tapnow_eval compare --base baseline_v1 --new iter_v2 --split dev
python -m tapnow_eval compare --base baseline_v1 --new iter_v2 --split holdout --unseal

# 6) 渲染单条轨迹完整分析档案 / 导出中文《评估结果表.csv》
python -m tapnow_eval casefile baseline_v1.dq_01.t1 --run-version baseline_v1
python -m tapnow_eval export-table --run-versions baseline_v1,iter_v2 --split all --unseal
```

### 4. 代码检查与离线单元测试

```bash
pytest -q
ruff check src tests
```
