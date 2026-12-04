<!--
类型：调研与选型依据。
留：业务背景、原题四方向对比、业界开源项目与标准横评、既往经验迁移与框架/模型取舍理由。
改：新增调研证据或推翻选型时改原句。
不写：已定型的细粒度接口/表结构契约（见 ARCHITECTURE.md）或开发进度（见 STATUS.md）。
-->

# 调研与选型依据（Research）

> 对应需求：[PRD.md](PRD.md) ｜ 架构契约：[ARCHITECTURE.md](ARCHITECTURE.md) ｜ 当前状态：[STATUS.md](STATUS.md)  
> 调研原则：先广度扫描（业务现状 + 原题四方向 + 业界成熟开源与标准协议），再收敛拍板，杜绝闭门造车与过度引入重型框架。

---

## 1. TapNow 业务与产品现状（一手公开资料核验）

基于 TapNow 官方文档（[What is TapNow Creative OS](https://docs.tapnow.ai/en/docs/start/what-is-tapnow-creative-os)、[Meet the New Canvas](https://docs.tapnow.ai/en/docs/new-canvas/meet-the-new-canvas)、[Publish to TapTV](https://docs.tapnow.media/en/docs/publish/publish-to-taptv)）与第三方测评（[TapNow Review 2026-11](https://ottermind.ai/blog/tapnow-review)）：

- **核心产品架构（Creative OS）**：由三层组成——**Agent**（理解 brief、拆任务、调度 Apps）、**Apps**（生图、修图、视频编辑、Smart Clip、Astra 6 Studio、Lark/Notion/Slack 连接器）与 **Canvas**（New Canvas 语音与并行 Agent 节点 vs Classic Canvas 手动节点/3D/Studio）。
- **核心业务实体与计费口径**：最小任务单元是**画布节点**（引用上游资产 `@` 传递）；消耗单位为 **Tapies 积分**；作品可发布至社区 **TapTV** 或赛事 **Arena**，支持公开画布、Clone Project 及 **Explain How It's Made**（需登录，单次消耗 40–150 Tapies）。
- **对本岗位的含义**：TapNow 内部已围绕「画布 Agent」做过 4 轮评估迭代（见题面末尾）。本岗（Agent 方向数据科学家）的核心不是堆前端或重写画布，而是**把 Agent 运行轨迹当数据对象做观测、评估、归因与闭环迭代**。

---

## 2. 原题四个选题方向广度对比

对照原题给出的 4 个方向，从**动态分支必要性（非脚本）**、**任务二真值可核验性**、**业务贴合度**与**48h 可控性**四个维度横评：

| 候选方向（对应原题） | 业务贴合度 | 动态多步决策（为何非脚本） | 任务二评估友好度（关键） | 48h 工程风险 | 综合判断 |
|---|---|---|---|---|---|
| **方向 1：原始流水异常检测 + 数据质量检查小结** | 高（DS 高频本职） | 强：先查全局异常窗口，再按结果动态下钻细分维度或触发脏数据体检 | **极高**：本地 SQLite 具备确定性真值，可做代码级数值/结论核验，天然抓幻觉 | **低**：零外部依赖，确定性种子可 100% 复现 | **强候选** |
| **方向 2：刷 TapNow/TapTV 社区一周作品 + 总结 + 人群偏好图** | 极高 | 中偏弱：易退化为“抓取 → 聚合 → 画图”线性脚本 | **低**：TapTV（`app.tapnow.ai/#/home/taptv`）为前端 SPA 且细节需登录，无公开人群画像字段；主观“值得学习”缺客观真值 | **高**：反爬/登录阻塞，难复现 | 淘汰 |
| **方向 3：标签体系覆盖率（自取数 + 自定口径 + 出报告）** | 高（DS 核心日常） | 中强：需先查表结构与口径字典，再分层算覆盖率并识别覆盖短板 | **高**：口径声明、覆盖率数字、短板定位均可精确核验 | **低**：本地表可控 | **可与方向 1 融合** |
| **方向 4：自拟（将方向 1 + 方向 3 融合为 TapNow 创作引擎流水诊断、异常归因与标签口径审计 Agent）** | **极高**（直接采用 TapNow 真实业务实体：`canvas_mode`、`app_type`、`tapies_cost`、`style_tag`、错误码） | **极强**：简单直查 1 步收敛；异常归因走「检测突变 → 多维下钻 → 排除脏数据」；模糊提问先查语义口径字典；越权/空集硬拒答 | **极高**：一套数据源同时覆盖 5 类正交场景（简单直查 / 多跳归因 / 数据与标签体检 / 模糊口径 / 边界安全），天然暴露多样负样本，极利于任务二分层分析与改后复评 | **低**：全本地确定性构建，不碰付费 API/爬虫 | **推荐首选** |

> **收敛建议**：选 **方向 4（方向 1 + 方向 3 的 TapNow 业务化融合）**。既 100% 贴近原题给出的 DS 本职场景与 TapNow 真实产品概念，又规避了方向 2 爬虫不可复现、无客观真值的致命坑，为任务二保留最大发挥空间。

---

## 3. 业界成熟开源项目与行业标准横评（站在前人肩膀上）

为避免闭门造车，从 **Trace 观测协议**、**Data/SQL Agent 模式**、**Agent 评估体系与框架** 三个领域调研 2026 年主流开源方案与行业共识。

### 3.1 Trace 与可观测性标准（对接字节面经教训）

| 项目 / 标准 | 核心机制与设计亮点 | 本项目是否直接引入？ | 我们借鉴什么 |
|---|---|---|---|
| **OpenTelemetry GenAI Semantic Conventions** ([open-telemetry/semantic-conventions-genai](https://github.com/open-telemetry/semantic-conventions-genai)) & **Google ADK** ([adk-docs/observability/traces](https://github.com/google/adk-docs/blob/main/docs/observability/traces.md)) | 定义行业统一树状 Span 模型：`invoke_agent`（根）→ `generate_content`（LLM 推理，含 `gen_ai.usage.input_tokens/output_tokens`、`finish_reasons`）与 `execute_tool`（工具执行，含 `gen_ai.tool.name`、`tool.call.id`、`arguments`、`result`、`error.type`） | **不接 OTLP 后端/Jaeger**（48h 笔试不增加部署门槛） | **完整借鉴其语义字段与父子 Span 结构**落盘 JSONL：每条 trace 包含树状 `spans[]`（对齐 `gen_ai.*` 命名）+ 扁平 `metrics` 汇总，零外部服务即可本地分析，未来无缝对接 OTLP |
| **OpenAI Agents SDK Tracing** ([openai-agents-python/tracing](https://openai.github.io/openai-agents-python/tracing/)) & **Arize OpenInference / Phoenix** ([Arize-ai/openinference](https://github.com/Arize-ai/openinference)) | 内置 `TraceProvider` + `SpanProcessor` 解耦记录与导出；区分 `agent_span`、`generation_span`、`function_span`、`guardrail_span` | 不引入整套 SDK / Phoenix Server | 借鉴 `guardrail_span` 思想：把“SQL 权限拦截 / 重复指纹拦截”显式记成独立事件，方便任务二统计门禁触发率 |
| **Langfuse** ([langfuse.com/resources/engineering/ai-agent-evaluation](https://langfuse.com/resources/engineering/ai-agent-evaluation)) | 生产级 Trace 存储 + 在线/离线 Judge + Dataset 实验版本对照 | 不部署 Docker 服务 | 借鉴 `run_version` + `prompt_version` 绑定 Trace 的版本化实验对照设计 |

### 3.2 成熟开源 Data / SQL Agent 架构参考

| GitHub 开源项目 | 核心工程模式（痛点解法） | 我们直接吸收的设计 |
|---|---|---|
| **Canner/WrenAI** ([architecture.md](https://github.com/Canner/WrenAI/blob/main/docs/core/reference/architecture.md)) | **语义层（Semantic Layer / MDL）**：明确区分“Schema（数据在哪）”与“Semantic Context（指标口径、枚举含义、模糊词规则）”；将 `schema linking / value profiling / ambiguity detection / dry-run repair` 暴露为原子能力由 Agent 自主编排 | 在本地库旁建轻量 **Semantic Glossary（指标口径与模糊词词典）**，让 Agent 通过 `inspect_schema` 主动查询官方口径，而非硬塞进超长 Prompt |
| **LeonAchata/SQL-Agent** ([GitHub](https://github.com/LeonAchata/SQL-Agent)) & **gelevanog/text-to-sql-agent** ([GitHub](https://github.com/gelevanog/text-to-sql-agent)) | **纵深防御（Defense in Depth）**：① 静态只读校验（单语句、`SELECT/WITH`、禁 DDL/DML/PRAGMA/危险函数、强制外层 `LIMIT`）+ SQLite 只读执行；② 有界自修复（语法/列名错误返回 hint 允许有限重试，**越权写删直接零重试硬拦截**）；③ **Answer Number Verification**（核对最终回答中的数字是否来自真实查询结果）；④ 模糊词采用 `assume & state` 显式声明假设策略 | 全部 4 项轻量复用！特别是**越权零重试阻断**、**错误结构化 hint 自修复**、以及任务二中的**代码级数值溯源核验** |
| **vanna-ai/vanna** ([GitHub](https://github.com/vanna-ai/vanna)) | 检索式上下文增强 + 行级权限审计 + 表格/图表/摘要流式输出 | 本题数据规模小无需重型向量检索与前端流式 UI，保留其“按需查询元数据而非全量灌 Prompt”的上下文克制原则 |

### 3.3 Agent 评估体系与框架横评（任务二核心方法论）

| 来源 / 开源框架 | 核心方法论与亮点 | 是否引入依赖？ | 我们借鉴什么 |
|---|---|---|---|
| **Anthropic《Demystifying evals for AI agents》** ([anthropic.com](https://www.anthropic.com/research/demystifying-evals-for-ai-agents)) | ① 严格区分 **Transcript/Trajectory（轨迹过程）** 与 **Outcome（最终状态/产物）**；② 三类 Grader 协同：**Code-based**（快/便宜/确定）+ **Model-based Judge**（灵活/需 Rubric 与校准）+ **Human calibration**；③ 区分 `pass@k`（至少成功 1 次）与 `pass^k`（连续 k 次全稳，面向用户产品更关键）；④ 同行案例 **Descript（AI 视频编辑 Agent）** 的三维度：*don't break things / do what I asked / do it well* + 定期人工校准 | 纯方法论 | 作为任务二评估设计的顶层理论骨架；在核心样本上补做小规模多 trial 抽测讨论 `pass^k` 稳定性 |
| **Pydantic Evals (Agentic Evaluators)** ([pydantic.dev/docs/ai/evals/evaluators/agentic](https://pydantic.dev/docs/ai/evals/evaluators/agentic/)) | 基于 OTel Span 树的确定性轨迹评估器：`ToolCorrectness`（工具覆盖）、`TrajectoryMatch`（顺序/路径）、`ArgumentCorrectness`（参数合法）、`MaxToolCalls / MaxModelRequests`（预算纪律，默认将失败调用计入预算） | 不引入 `pydantic-ai` + `logfire` 重栈 | 直接在 `src/tapnow_eval/` 用纯 Python 复现这套基于 Trace Span 的 4 项确定性规则评估器 |
| **UK AISI Inspect AI** ([vdf.ai 2026 Eval Comparison](https://vdf.ai/blog/llm-evaluation-tools/)) & **Promptfoo** | Inspect 将评估解耦为 `Dataset → Solver(Agent) → Scorer`；Promptfoo 强调声明式用例集与回归对比 | 不引入外部 CLI 框架 | 借鉴 `Dataset / Runner / Scorer / Report` 四层清晰解耦，保证同一套代码无缝跑 `baseline_v1` 和 `iter_v2` 回归对比 |

---

## 4. 既往个人笔记与实战教训迁移

| 本地沉淀来源 | 核心要点 / 踩过的坑 | 在本项目中的直接转化 |
|---|---|---|
| **《Agent 概念速查》§1.1 / §6.3–6.5** | ① Agent = Model + Harness（状态、工具权限、停止条件、上下文裁剪）；② 跑偏监控看**规范化动作指纹是否重复**，不只看步数；③ 输出四层验证（格式/事实/安全/业务规则）；④ 裁判模型不能与被测模型同源，避免共同盲点 | 任务一实现手撸 Harness + 指纹防死循环 + 只读 SQL 门禁；任务二采用不同档位/独立裁判模型 + 分层评估 |
| **《数据分析与评估方法论扫盲》** | ① 耗时/token/步数为长尾分布，必看 `p50/p75/p90` 不止均值；② 负样本存在异质性，混算均值会稀释根因；③ 多维度冲突不能靠平均分掩盖；④ 局限性必须量化带数字；⑤ 统计结论配正例/负例/回归案例 | 任务二实现多切面分层 + 负样本故障拆解 + **Veto Cap 硬兜底门禁** + 10 条人工抽检算一致率/Kappa + 改后正/负/回归三类案例对照 |
| **字节 09-01 & 10-14 面经复盘** | 09-01 暴露出缺乏 OTel 级结构化 Trace 意识；10-14 强调危险操作不能只靠 Prompt/XML 软约束，必须在工具执行层硬拦截 | 用 OTel 对齐的 JSONL Span Trace + 执行层只读 SQL 门禁把短板直接变成亮点 |

---

## 5. 框架与模型最终选型结论

| 决策项 | 选定方案 | 为什么不选替代方案 |
|---|---|---|
| **Agent 运行时** | **纯 Python 手撸 Agent Loop**（基于 `openai` 官方 SDK 调 DashScope OpenAI 兼容接口） | 不选 LangChain / Google ADK / OpenAI Agents SDK：题面明确鼓励手撸；手写 <200 行完全透明，便于精准植入指纹防循环、只读门禁、分段计时与 OTel 风格 Span 记录，无框架黑盒干扰任务二归因 |
| **Trace 存储与格式** | **本地 JSONL 文件（内置 OTel GenAI 语义 `spans[]` + 汇总 `metrics`）** | 不部署 Langfuse / Phoenix / Jaeger：面试官无需 Docker 或注册账号即可直接复现与核查 |
| **评估引擎** | **自写轻量 Python 评估模块**（借鉴 Inspect AI 分层 + Pydantic Evals 确定性 Span 评估器 + 独立 LLM-as-Judge） | 不绑死 Promptfoo/DeepEval：可自由实现硬兜底 Veto Cap、数值溯源正则校验、多切面分位数统计与自定义 CSV/Markdown 导出 |
| **被测模型 vs 裁判模型** | 阿里百炼 DashScope 双轨：被测 Agent 用轻量/低成本模型（如 `qwen-turbo` 或 `qwen-plus`），Judge 用更强独立模型（如 `qwen-max`） | 题面不评模型强弱；轻量被测模型更易暴露真实 Agent 缺陷（模糊口径、过度调用、报错恢复弱），强独立 Judge 减少同源盲点，再辅以人工抽检校准 |
