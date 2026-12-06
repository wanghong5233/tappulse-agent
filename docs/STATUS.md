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

**任务一与任务二全部代码、163 条离线单测、双版本冻结评测轨迹、工具契约 P1 热修及全链路展示面升级（实时护栏/告警流、出版级 Kitagawa/时序图表、OTel 三级 `/trace` 视图与 `tappulse-eval` 统计复评全景）均已就绪；Part 2 真人 Cursor 实操母带已捕获（`temp/part2_raw_capture.mp4`），待审阅本次展示面升级 Diff 并提交后即执行 Part 1/3 自动录制与三段合成**

- **三路轻量模型**：Agent 底座 `qwen3.7-flash` ｜ 主 Judge `deepseek-v4.1-flash`（`temperature=0`、关思考）｜ 抽样复评 Judge `kimi-k2.5`（`temperature=0`、关思考）。
- **全链路契约复核已闭环**：§1 数据层（commits `0efb2cb`、`7c1e24e`，指纹 `e6bbbc9481f2...`）、§2–§3 运行时与 Trace（commits `f254864`、`508dda8`）、§4 评估器与用例校准（commits `db2780a`、`848a14e`、`a5b7df2`）、`iter_v2` 证据引用守卫（commit `93b7a8d`）。
- **`baseline_v1` → `iter_v2` 实测闭环结果（`dev` + 一次性解封 `holdout`）**：
  - **目标病灶清零**：`iter_v2` 在 `30/90` 条会话触发 32 次 `unbacked_citation` 拦截，零工具幽灵引用失败在 `dev`（`24/60 → 0/60`）与 `holdout`（`11/30 → 0/30`）上**100% 归零**，合法只读拒绝 `edge_02` `3/3` 无损放行。
  - **跨切分统计显著提升**：`dev` 试验通过率 `38.3% → 60.0%`、用例多数决 `45.0% → 65.0%`、配对均值差 `+15.84`（95% CI `[+6.20, +26.37]`）；盲测 `holdout` 试验通过率 `36.7% → 56.7%`、多数决 `30.0% → 60.0%`、配对均值差 `+12.88`（95% CI `[+2.53, +22.32]`）；全量 30 题配对均值差 **`+14.85`**（95% CI `[+7.63, +22.96]`，多数决翻转 `1` 败 vs `8` 胜，精确 McNemar `p = 0.0391 < 0.05`；剔除不可靠维度 `D4` 后三切分试验通过率均稳健上升）。
  - **二阶瓶颈与后续契约热修**：真实查库（工具步数均值 `1.94 → 3.49`，P50 `9.7s → 14.7s`、P90 `19.2s → 39.3s`）后暴露长链路 `causal_overclaim`（`5 → 11` 次，含唯一回退题 `holdout` `amb_04`）及未去重 `COUNT(*)` 缺陷（`simple_01/03`）；在不污染冻结评估基线的前提下，已落地 P1 建议二工具契约热修（`get_schema.primary_key_notes`、`run_sql` 未去重静态告警与 `profile_data_quality.columns` 防呆说明），同题复测已稳定输出精确去重值 `324`。
- **CLI 产品化与终版录屏进度**：零参数入口 `tappulse`（含 OTel 三级 `/trace` 瀑布/单步/全量视图、`/report`、`--db data/sample_ad_creative.csv` 外部自有数据动态自省及离线 `tappulse trace`）与 `tappulse-eval` 均已就绪；Part 2 真人 Cursor 排障改契约母带已落盘 `temp/part2_raw_capture.mp4`，待完成 Part 1/3 全屏终端录制、三段精剪合成与门面文档同步精修。
- **下一步**：完成 Part 1/3 录制与三段合成 → 精修 5 份门面文档首屏对齐 → 上传视频填入 `deliverables/任务一/录屏链接.md` 与 `deliverables/开始与完成时间.txt` → 执行 `audit_and_pack.py --pack` 生成最终 zip。

## 后续主干路线

`M2 任务一实现与单测` → `M3 采集 30 条基线 Trace & 留真实报错录屏素材` → `M4 任务二评估、分层分析与 Case Study` → `M5 落地 1 条改动并改后复评` → `M6 录屏收口、日志提炼与审计打包`

## 现行工程边界

- 代码全英文结构（`src/`、`tests/`、`data/`、`traces/`、`docs/`），中文交付文档集中于 `deliverables/`，打包脚本保持 zip 根目录英文工程完整可运行并映射 `任务一/`、`任务二/`、`开始与完成时间.txt`。
- 踩坑沉淀遵循「一坑一文件」放入 `docs/pitfalls/`，不污染现行文档正文。
