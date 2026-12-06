# TapPulse · AI 视觉创作引擎数据诊断 Agent 与离线评估体系

面向多模型 AI 视觉创作平台运行流水的只读数据诊断 Agent（`tapnow_agent`）与确定性规则 + 跨家族三路 Judge 离线评估体系（`tapnow_eval`）。

- **演示录屏**：<https://wh5233.me/videos/tappulse-agent-demo.mp4>
- **工程规格文档**：[`docs/PRD.md`](docs/PRD.md) ｜ [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) ｜ [`docs/RESEARCH.md`](docs/RESEARCH.md) ｜ [`docs/pitfalls/01-evaluator-calibration-pitfalls.md`](docs/pitfalls/01-evaluator-calibration-pitfalls.md)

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
