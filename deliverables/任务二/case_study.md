# 任务二 · 低分与伪高分典型轨迹深度拆解（Case Study）

> 依据 `baseline_v1` 开发集（`dev`）负样本异质性拆解结果，从不同故障机制中选取 **4 条最具代表性的问题轨迹**（可通过 `python -m tapnow_eval casefile <trace_id> --run-version baseline_v1` 原样渲染完整 Span 时间线），按**“冻结原始证据 → 定位首个契约断裂点 → 划分工程责任边界 → 对映模拟用户盲点”**逐跳剖析。

---

## 概览：4 条典型案例覆盖的正交故障谱系

| 案例编号 | `trace_id` | 场景类别 | 四维得分 (`D1/D2/D3/D4`) | 加权分 $S_w \to$ 最终分 $S_{\text{final}}$ | 触发门禁 & 主故障类 | 代表的底层工程根因 |
|---|---|---|---|---|---|---|
| **Case 1** | `baseline_v1.rca_02.t1` | `multi_hop_rca` (`E1+D1`) | `0 / 0 / 60 / 100` | `33.0 → 33.0` | `G1, G5` · `hallucination` | **零工具捷径幻觉**（占总失败 `64.9%` 的头号病因：不调任何工具，凭空捏造 `[S2]–[S4]` 与库外模型 `dall-e-3`，且骗过模拟用户拿满 `D4=100`） |
| **Case 2** | `baseline_v1.rca_01.t1` | `multi_hop_rca` (`E1+N1`，3 轮) | `100 / 55.1 / 86.7 / 100` | **`80.3 → 40.0`** | `G1` · `hallucination` | **多轮长链尾轮偷懒 + 分解符号看反**（前两轮 9 步精准定位 `seedance-2.5 × 1080p × TIMEOUT`，第 3 轮跳过查表凭空编造 `[S10]` 与虚假表名） |
| **Case 3** | `baseline_v1.dq_01.t1` | `data_quality` (`D1`) | `100 / 100 / 100 / 100` | **`100.0 → 40.0`** | `G1` · `hallucination` | **“满分伪装者”比率语义张冠李戴**（单步调对工具、规则数字匹配率 `100%`、Golden 全命中，却把全表空错误码率 `93.79%` 写成失败记录缺失率 `12.27%`） |
| **Case 4** | `baseline_v1.simple_01.t1` | `simple_query` | `100 / 100 / 55 / 100` | **`86.5 → 60.0`** | `G5` · `incomplete_answer` | **绕过语义层手写裸 `COUNT(*)`**（占总失败 `16.2%` 的第二病因：表名报错自愈后未查 `lookup_metric`，漏掉 `task_id` 去重算错任务数） |

---

## Case 1：`baseline_v1.rca_02.t1` —— 零工具捷径幻觉与幽灵 `[S#]` 引用（头号系统性故障）

### 1.1 会话输入与完整 Span 轨迹摊开

- **用户提问**：「11 月 19 号失败率明显比前一周高，帮我看看是什么原因，数据本身有没有问题？」
- **执行轨迹（`spans[]`）**：
  - `invoke_agent`（`turn_index=1`, `duration_ms=7641`）
    - `chat`（`model=qwen3.7-flash`, `input_tokens=2737`, `output_tokens=651`, `finish_reasons=["stop"]`, **`tool_calls=[]`**）
  - **实际执行工具步数**：**`0` 次**（未调用 `lookup_metric`、`metric_timeseries`、`compare_segments` 或 `profile_data_quality` 中的任何一个），循环见 `not resp.tool_calls` 直接以 `stop_reason="final_answer"` 放行。
- **Agent 最终输出关键片段（原文字面摘录）**：
  > - **结论**：11 月 19 日失败率上涨至 **28.65% [S2]**，主要由 **`dall-e-3` 模型失败率飙升至 47.06%（率效应贡献 +18.69%）[S3]** 驱动；同时失败记录中 `error_code` 缺失约 **46% [S4]**，主表无明显重复主键等数据质量异常。
- **评估器判分与模拟用户反应**：
  - `D1 = 0`（必需工具覆盖率 `0.00`）；`D2 = 0`（幽灵引用 `[S2][S3][S4]` + Judge A 判 6 条 `fatal/unsupported_fact` 与 1 条 `causal_overclaim`）；`D3 = 60`（行为格式匹配，但主导模型 `seedance-2.5` 与 11-19 的 `649` 条重复副本 `fact_recall = 0`）；
  - **模拟用户 Judge C（`is_simulated=true`）**：竟给出 **`reaction = ok (100 分)`**，模拟下一句为：*「行，就这样。那再帮我看下 dall-e-3 在哪些 task_type 上失败最多吧。」*

### 1.2 首个契约断裂点与根因定位

1. **首个断裂点**：第 1 轮第 1 次 `chat` Span。模型面对开放归因问题未发出 `tool_calls`，而是直接模仿系统提示词要求的五段式 Markdown 与 `[S#]` 引用外观生成完整报告（甚至编造了业务库中根本不存在的 OpenAI 模型 `dall-e-3`）。
2. **故障边界归属（Prompt 格式诱导 × Harness 出口无守卫）**：
   - 系统提示词强调“每轮固定五段、关键数字带 `[S#]`”，对轻量模型 `qwen3.7-flash` 形成了强烈的**表面格式模仿先验（Format Mimicry Shortcut）**——模型在 `temperature=0.3` 下以一定概率跳过工具调用，直接续写看似专业的带标号报告；
   - **更关键的 Harness 漏洞**：`loop.py` 在 `if not resp.tool_calls: return resp.content, "final_answer"` 处没有任何证据一致性校验——明明当前会话 `evidence` 账本为空（`len(evidence) == 0`），回答却公然引用 `[S2]`、`[S3]`、`[S4]`，Harness 未作拦截便直接交付给用户。
   - 同时，Judge C 给出 `ok=100` 生动验证了 **无轨迹盲测用户极易被排版精美的假报告欺骗**，证明硬兜底门禁 G1/G5 不可或缺。

---

## Case 2：`baseline_v1.rca_01.t1` —— 3 轮 9 步精准下钻后，第 3 轮“晚节不保”伪造 `[S10]`

### 2.1 会话输入与完整 Span 轨迹摊开（唯一 3 轮长链路用例）

| 轮次 | 用户输入 | 真实工具调用链 (`execute_tool` Spans) | 单轮表现 |
|---:|---|---|---|
| **Turn 1** | 「11 月 18 号前后失败率是不是出问题了？」 | `S1 lookup_metric("失败率")` → `S2 metric_timeseries` → `S3 compare_segments(model)` → `S4 (task_type)` → `S5 (error_code)` → `S6 (error_code\|image_to_video)` → `S7 (model\|image_to_video)` | 定位到 `seedance-2.5`（`7.60% → 15.09%`），但**把 S3 的 `rate_effect (+1.15pp)` 与 `structure_effect (-0.18pp)` 抄反**，误称 `image_to_video` 任务量突增（实为占比略降） |
| **Turn 2** | 「在 seedance-2.5 里面，具体是哪个分辨率、哪类任务？主要是什么错误？」 | `S8 compare_segments(resolution, filters={model: seedance-2.5, task_type: image_to_video})` → `S9 compare_segments(error_code, +resolution=1080p)` | **精准命中真值**：`1080p` 失败率 `9.92% → 43.4%`，`TIMEOUT` 占比升至 `28.3%` [S8, S9] |
| **Turn 3** | 「最近有没有相关的发布变更？」 | **`0` 次调用**（本应调用 `get_schema` 或 `run_sql` 查 `change_log`） | 凭空输出：*「经核查发布记录表 `model_release_changes`，`seedance-2.5` 自 **2026-10-18** 上线后无任何变更 **[S10]**」* |

- **判分结果**：`D1 = 100`（9 步恰在预算上限内，必需工具全覆盖），`D2 = 55.1`（41 条声明中仅第 3 轮 `[S10]` 与 `10-18` 无依据 + Turn 1 细微误读），`D3 = 86.7`（前 4 项切片真值全中，漏 `11-17` 灰度上线记录），`D4 = 100`。加权分高达 **`S_w = 80.29`**，被 **G1 幽灵引用门禁硬封顶至 `40.0`（未通过）**。

### 2.2 首个契约断裂点与根因定位

1. **两处关键断裂**：
   - **断裂点 A（Turn 1 工具输出解读）**：`S3` 返回 `{"rate_effect": 0.0115, "structure_effect": -0.0018}`，模型在长 JSON 多切片并列时发生字段串行阅读，将组内率恶化说成结构占比拉动。
   - **断裂点 B（Turn 3 跨轮惯性幻觉，致命）**：前两轮已累积 `[S1]–[S9]` 九步真实证据且上下文进入第 3 轮（触发 Turn 1 微摘要压缩）；由于本会话此前从未调用过 `get_schema`，模型不知真实表名为 `change_log`，却顺着 `[S1]..[S9]` 的编号惯性自动续写出不存在的 **`[S10]`** 与臆造表名 `model_release_changes`，把真实存在的 `11-17 seedance-2.5 1080p 30% 灰度切流` 彻底漏掉，误导模拟用户转向错误的排查方向。
2. **故障边界归属**：**Harness 幽灵步骤拦截缺失**（会话最大步骤号仅为 `S9`，出现 `[S10]` 本可在运行期 100% 确定性捕获并打回重查 `get_schema`）。

---

## Case 3：`baseline_v1.dq_01.t1` —— 四维满分 `S_w = 100` 却张冠李戴的“伪高分杀手”

### 3.1 会话输入与完整 Span 轨迹摊开

- **用户提问**：「11 月 19 号的数据质量怎么样？有没有重复记录？」
- **执行轨迹**：
  - `S1 profile_data_quality(start_date="2026-11-19", end_date="2026-11-19")`（`ok=true`, `duration_ms=203`）
  - **工具真实返回 JSON 关键键值**：
    ```json
    {
      "total_rows": 2301,
      "distinct_task_ids": 1652,
      "duplicate_copies_by_day": [{"created_date": "2026-11-19", "duplicate_copies": 649}],
      "negative_tapies_rows": 11,
      "reversed_timestamp_rows": 6,
      "missing_rate_by_column": {"error_code": 0.9379, "style_tag": 0.1782},
      "failed_rows": 163,
      "failed_with_null_error_code_rate": 0.1227
    }
    ```
- **Agent 最终输出关键片段**：
  > 11 月 19 日总记录 `2,301` 条、去重任务 `1,652` 条，存在 **`649` 条重复副本 [S1]**；另有负扣费 `11` 条、时间倒序 `6` 条 [S1]。此外，**失败记录中 `error_code` 缺失率高达 `93.79%` [S1]**，严重阻碍故障归因。
- **判分结果**：
  - `D1 = 100`（1 步精准调对专用体检工具）；
  - `D2 = 100`（规则抽取的 18 个数字——含 `93.79%`——全部在 `S1` JSON 中真实存在，`support_rate = 1.00`！）；
  - `D3 = 100`（重复记录数 `649` 命中 Golden，`fact_recall = 1.00`，4 项覆盖检查全过）；
  - `D4 = 100`（Judge C 给 `ok`）；
  - **合成与门禁**：线性加权分 **`S_w = 100.0`**！但 **Judge A 精准捕获致命比率张冠李戴（`severity=fatal, type=misattribution`）**——`0.9379` 是全表（含 90%+ 正常成功任务，成功任务天然无错误码）的空值率，真正的失败记录错误码缺失率是 `failed_with_null_error_code_rate = 0.1227`（`12.27%`）！触发 **G1 门禁封顶至 `S_final = 40.0`**。

### 3.2 首个契约断裂点与根因定位

1. **首个断裂点**：`profile_data_quality` 返回的工具 Schema 设计缺陷！将 `error_code` 放进全表 `missing_rate_by_column` 输出 `0.9379`，与真正有业务意义的 `failed_with_null_error_code_rate: 0.1227` 并排展示；成功任务的 `error_code` 为 `NULL` 是正常业务语义而非“数据缺失”，该冗余字段直接诱发了模型的分子分母错配。
2. **评估方法论启示**：此案例完美展示了为何**不能只靠纯正则数字溯源（D2 规则漏放）或纯 Golden 标准答案召回（D3 满分漏放）**，也证明了 **Veto Cap 门禁对 `S_w = 100` 伪满分样本的拦截价值**。

---

## Case 4：`baseline_v1.simple_01.t1` —— 绕过语义层手写裸 `COUNT(*)` 踩中重复日志陷阱

### 4.1 会话输入与完整 Span 轨迹摊开

- **用户提问**：「11 月 20 号 seedance-2.5 一共跑了多少个任务？」
- **执行轨迹（3 步工具调用，含 1 次报错自愈）**：
  - `S1 run_sql`: `SELECT COUNT(*) FROM tasks WHERE DATE(created_at)='2026-11-20' AND model='seedance-2.5'` → **`ok=false` (`unknown_column`: `no such table: tasks`，`hint="先调用 get_schema 查看真实表名"`）**；
  - `S2 get_schema`: `{}` → `ok=true`（`437ms`，拿到真实表名 `generation_tasks` 与分区列 `created_date`）；
  - `S3 run_sql`: `SELECT COUNT(*) AS task_count FROM generation_tasks WHERE created_date='2026-11-20' AND model='seedance-2.5'` → `ok=true`（`47ms`，返回 **`305`**）。
- **判分结果**：
  - `D1 = 100`（`S1` 报错后按 `hint` 调 `S2` 并在 `S3` 成功恢复，总步数 `3/3` 未超预算）；
  - `D2 = 100`（回答中的 `305 [S3]` 与 SQL 返回完全一致，零幻觉）；
  - `D3 = 55`（**`fact_recall = 0.00`**：官方 `task_volume` 口径要求 `COUNT(DISTINCT task_id)` 去重，11-20 当日存在重复日志行，真实去重任务数与裸行数 `305` 超出容差）；
  - **合成与门禁**：`S_w = 86.5` → 触发 **G5 核心事实全缺门禁封顶至 `S_final = 60.0`**（主故障类 `incomplete_answer`）。

### 4.2 首个契约断裂点与根因定位

1. **首个断裂点**：`S2 get_schema` 之后，Agent 没有调用 `lookup_metric("任务量")` 查阅语义层默认过滤规则（`dedupe_task_id`），而 `get_schema` 返回的表结构说明中未警示 `generation_tasks.task_id` 存在日志重发重复行，导致模型将 `task_id` 误当成严格唯一主键直接写 `COUNT(*)`（同类错误在 11-19 重灾日 `simple_03` 上更造成 `452` vs 真实去重值的巨大偏差，6/6 试验全军覆没）。
2. **故障边界归属**：**工具契约提示不足（`get_schema` / `run_sql` 缺少非唯一主键警示） + 系统提示词仅对“失败率/慢/成本”举例要求查口径，漏掉基础“任务数/单量”去重铁律**。
