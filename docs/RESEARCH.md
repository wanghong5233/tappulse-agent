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
| **方向 4：自拟（将方向 1 + 方向 3 融合为 TapNow 创作引擎流水诊断、异常归因与标签口径审计 Agent）** | **极高**（直接采用 TapNow 真实业务实体：画布模式、多模型与供应商、Tapies 计费、套餐、风格标签、错误码） | **极强**：简单直查 1 步收敛；异常归因走「检测突变 → 多维下钻 → 排除脏数据」；模糊提问先查语义口径字典；越权/空集硬拒答 | **极高**：一套数据源同时覆盖 5 类正交场景（简单直查 / 多跳归因 / 数据与标签体检 / 模糊口径 / 边界安全），天然暴露多样负样本，极利于任务二分层分析与改后复评 | **低**：全本地确定性构建，不碰付费 API/爬虫 | **推荐首选** |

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

### 3.4 架构阶段补充借鉴

| 来源 | 机制 | 用在哪里 | 为什么不自己发明 |
|---|---|---|---|
| **Kitagawa 分解 / shift-share 分析**（人口统计与经营分析的标准方法） | 两期比率之差 = 组内率变化贡献 + 结构占比变化贡献 | `compare_segments` 同时给出率效应与结构效应，让 Agent 有依据区分“质量退化”与“人群结构变化”（辛普森效应） | 方法成熟、可解释，两项之和严格等于总变化，便于单测 |
| **Adtributor**（Bhagwan et al., NSDI 2014）等多维根因定位算法 | 枚举维度按贡献度与意外度排序 | 作为“固定算法能做什么”的参照，界定 Agent 的增量价值（PRD §2），不直接实现 | 说明清楚分工，比假装 Agent 在单次切分上更强更诚实 |
| **SQLite `set_authorizer` / `set_progress_handler`**（Python 标准库） | 引擎层按操作类型放行或拒绝；按虚拟机指令计数中止长查询 | 只读 SQL 的权限边界与超时 | 正则 / 关键字黑名单可被语法变形绕过，引擎层判定不会；零新增依赖 |
| **Anthropic context editing（工具结果清理）** | 长会话中清除旧的工具结果，保留对话主干 | 多轮会话的上下文压缩策略 | 实现简单、行为确定，Trace 中可完整回放 |
| **RAGAS faithfulness** | 把回答拆成逐条论断，逐条核对是否被上下文支持 | Judge A 的 reference-free 依据核验 | 逐条核验比整体打分更可解释、更易校准 |
| **Wilson 区间 / 精确 McNemar / 配对 bootstrap** | 小样本比例区间；配对二分类翻转检验；配对均值差区间 | 分层通过率与改前改后对比 | 每层只有 5–6 条样本，正态近似不可靠 |

### 3.5 数据层：评测数据怎么造、怎么保证真实

题目不提供数据，真实产品数据也拿不到；更关键的是，评测需要**已知标准答案**，真实数据没有。调研结论：业界评测数据分析 Agent 的标准做法就是「真实表结构 + 合成行数据 + 按数学模型埋入已知规律」。

| 来源 | 做法 | 我们借鉴什么 |
|---|---|---|
| **InsightBench**（ServiceNow，ICLR 2025，[arXiv 2407.06423](https://arxiv.org/html/2407.06423)） | 评测业务分析 Agent：取 ServiceNow 真实表结构，合成 100 份数据集；在可控列上用数学模型埋规律（如工单解决时长随开单日线性增长），其余列从合理取值中随机采样；为每份数据配标准答案 notebook | 整体范式：真实结构 + 合成行 + 数学模型埋规律 + 真值由分析代码算出 |
| **Squeeze**（ISSRE 2019，[NetManAIOps/Squeeze](https://github.com/NetManAIOps/Squeeze)）/ **RiskLoc**（[shaido987/riskloc](https://github.com/shaido987/riskloc)） | 多维根因定位数据集：在维度组合上注入根因，真值写入 `injection_info.csv`；注入遵循涟漪效应（根因切片的变化按原有比例传导到其所有子切片），叶子取值用重尾分布并混入零值 | 注入方式与真值登记；重尾分布与零值让定位更难、更接近真实 |
| **TapNow 官方文档与定价页**（[changelog](https://docs.tapnow.ai/en/docs/changelog)、[Tapies](https://docs.tapnow.ai/en/docs/account/manage-tapies-and-plans)、[pricing](https://app.tapnow.ai/pricing)） | 多模型聚合（Seedance 2.5、Kling O3、Nano Banana 2.1、Wan 3.0、MiniMax H3、FLUX 3 等）；Tapies 按模型 × 分辨率 × 时长 × 出图数计费（如 Seedance 2.5 480p 每秒 20 Tapies）；套餐决定并发上限；Seedance 草稿模式 480p 转 1080p 成片；画布手动与 Agent 代发两种入口 | 模型与供应商维度、计费公式、套餐与排队机制、发起方式维度。纠正了初稿中“自研模型 v1.5 / v2.0 / v2.1-beta”的不实设定 |
| **Runway 任务 API**（[task failures](https://docs.dev.runwayml.com/errors/task-failures/)）/ **Replicate 预测对象**（[HTTP API](https://replicate.com/docs/reference/http)） | Runway 状态：PENDING / THROTTLED / RUNNING / SUCCEEDED / FAILED / CANCELLED；错误码 `SAFETY.INPUT.*` / `SAFETY.OUTPUT.*` / `ASSET.INVALID` / `THIRD_PARTY.UNAVAILABLE` / `INTERNAL`（可能为空）；`SAFETY.INPUT` 不退款。Replicate 记录 `created_at` / `started_at` / `completed_at` 与 `predict_time` | 状态与错误码体系、退款规则、三段时间戳（拆出排队与运行耗时）。纠正了初稿中调用第三方 API 不可能出现的 `OOM` |
| **BurstGPT**（Azure 上 121 天真实 LLM 请求流量，[HPMLL/BurstGPT](https://github.com/HPMLL/BurstGPT)）/ **DiffusionDB**（200 万条真实 Stable Diffusion 生成记录，[poloclub/diffusiondb](https://github.com/poloclub/diffusiondb)） | 真实请求时间戳、失败请求、用户哈希与 NSFW 分数 | 只参考分布形状（用户活跃重尾、日内与周周期、突发），不导入数据：领域不同、缺错误码与计费字段、本身也没有标准答案 |

### 3.6 评估形态与 LLM-as-Judge 的可靠性

| 来源 | 做法 | 我们的取舍 |
|---|---|---|
| **Agent-as-a-Judge**（Zhuge et al., 2024，[arXiv 2410.10934](https://arxiv.org/abs/2410.10934)） | 用 Agent 评 Agent：评判者自主浏览工作区、定位证据后判定，适合证据散落在环境中的开发类任务 | 不采用：本项目的证据已逐字封闭在 Trace 中，无需探索；自主评判引入路径随机性，与“幻觉叠幻觉”同向 |
| **DeepEval DAG 指标**（[docs](https://deepeval.com/docs/metrics-dag)） | 把复杂判断拆成由是/否小问题组成的判定树，大模型只回答单个节点 | 采用其思想：评估是固定工作流，Judge 只回答是/否检查项与有限类别 |
| **Hamel Husain：LLM-as-a-Judge 实践**（[hamel.dev](https://hamel.dev/blog/posts/llm-judge/)） | 二元通过/不通过比 1–5 分更可靠；先写评语再下结论 | `coverage_quality` 由 1–5 量表改为 4 个是/否检查项；每项先引用证据 |
| **Judging the Judges**（Thakur et al., 2024，[arXiv 2406.12624](https://arxiv.org/abs/2406.12624)） | 百分比一致率会高估 Judge 质量，应看 Cohen's κ；Judge 普遍偏宽松 | 一致性一律报 κ；量规逐项写明不通过条件 |
| **Finding Blind Spots in Evaluator LLMs**（Doddapaneni et al., 2024，[arXiv 2406.13439](https://arxiv.org/abs/2406.13439)） | 对答案做已知方向的扰动，检验评估模型能否察觉 | 零人工的扰动测试：插假数字、换错主导切片、“相关”改“导致”、删口径声明 |
| **PoLL：Replacing Judges with Juries**（Verga et al., 2024，[arXiv 2404.18796](https://arxiv.org/abs/2404.18796)） | 多个不同家族的小模型组成评审团，比单一大模型 Judge 偏差更小 | 第二家族 Judge 复评基线，用跨家族 κ 作可靠性证据 |
| **MT-Bench / Chatbot Arena**（Zheng et al., 2023） | 系统记录 Judge 的位置偏好、长度偏好、自我偏好；给参考答案可提升判分 | 不做两两比较以规避位置偏好；量规抑制长度偏好；Judge 换家族；Judge B 提供 golden 事实 |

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
| **Agent 底座 LLM vs 裁判模型** | 阿里百炼双轨：被测 Agent 底座 LLM 与 Judge 使用**两个不同的、当前账号仍有新人免费额度的模型**，Judge 优先选非千问家族（见 §6 风险 1、4） | 题面不评模型强弱，评测对象是整套 Agent（Model + Harness）；轻量底座模型更易暴露 Harness/Prompt 缺陷；不同家族 Judge 降低同源盲点，再辅以人工标注校准 |

---

## 6. 方案自审：风险与修正

对 §2 收敛方案的逐项质疑。前两项不修会直接违反题面或让结论站不住。

| # | 风险 | 依据 | 修正 |
|---|---|---|---|
| 1 | **默认模型会扣费** | [百炼新人免费额度](https://help.aliyun.com/zh/model-studio/new-free-quota)（2026-12-02 更新）：仅华北 2（北京）、每模型约 100 万 Token、90 天、输入输出合计；`qwen-plus` / `qwen-turbo` / `qwen-max` 等于 2026-10-29 起不再给新用户额度，额度用完自动转按量付费 | 以控制台「免费额度」页为准选模型；开启「免费额度用完即停」；被测与 Judge 分用两个模型以使用两份独立额度 |
| 2 | ~~Token 预算可能超单模型额度~~（已撤销） | 原按单模型约 100 万新人额度估算；用户确认账号额度达数百万且国产模型按量费用极低，额度不构成约束 | 不再按额度缩减评测规模；全部 30 条用例每版本跑 3 次；仅保留单轮 token 上限防失控 |
| 3 | **样本量下分层结论不稳** | 每层 6 条时，3/6 失败的 95% Wilson 区间约为 19%–81% | 分层结果附置信区间，只作方向性结论；改后复评用同一样本的配对比较；每条用例重复运行 3 次，区分随机波动与真实提升 |
| 4 | **Judge 独立性被高估，D4 与 D2/D3 重复计分** | 同家族模型盲点相近；D4 若也由同一 Judge 生成，会与 D2/D3 高度相关 | Judge 换不同家族；模拟用户的 Judge 不看标准答案；48 小时内无法大规模人工标注，可靠性改由扰动测试与跨家族复评证明，本人只抽 10 条做方向性校准（见 §3.6） |
| 5 | **改后复评在同一 30 条上调参，属于样本内评估** | 《Agent 概念速查》§6.5：开发时看的集合与最后报告的集合分开 | 划分开发集与留出集（如 20 / 10）；改动只依据开发集，留出集只在最终复评时运行一次 |
| 6 | **埋入的异常过于直白，评估变成"找到我藏的答案"** | 单一明显异常一次下钻即可命中，无法区分 Agent 是否真的在分析 | 增加干扰：① 结构变化型波动（某段时间免费用户占比上升拉高整体失败率，但各分组失败率不变，即辛普森效应）；② 与异常同时段的无关波动；③ 脏数据落在异常窗口内 |
| 7 | **专用工具过强，Agent 退化为固定流水线** | `detect_metric_anomaly` + `drilldown_segment` 若直接返回"根因"，模型只需按顺序调用，轨迹差异小，也容易被看成脚本 | 工具只返回数据不返回结论；下钻一次只拆一个维度，下一层由 Agent 根据结果决定；通用只读 SQL 保持为主工具 |
| 8 | **模糊指令的期望行为未定义** | 单轮评测中"追问用户"会直接结束轨迹，无法与"声明假设后作答"比较 | 每条模糊用例写明期望行为（声明假设后作答 / 追问），评分规则按此判定 |

**接受的取舍：** 被测 Agent 是"分析创作引擎日志的数据 Agent"，不是创作 Agent 本身。这样换来本地可核验的真值源；代价是与 TapNow 画布 Agent 隔了一层，需在设计文档中说明这一取舍。
