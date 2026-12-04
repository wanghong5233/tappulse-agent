# TapNow Agent Data Scientist Take-Home Exam

DIY LLM Agent（任务一）与 Agent 评估体系（任务二）完整工程实现。

## 项目结构

```text
.
├── src/
│   ├── tapnow_agent/        # 任务一：Agent loop、工具集、JSONL trace 记录器
│   └── tapnow_eval/         # 任务二：规则 + LLM-as-Judge 评估、分层分析与导出
├── tests/                   # 单元测试
├── data/                    # 本地评测数据
├── traces/                  # Agent 运行产生的 JSONL trace
├── docs/                    # 工程调研、架构设计与进度账本（STATUS / RESEARCH / ARCHITECTURE / pitfalls）
├── deliverables/            # 对齐题面结构的中文交付文档与起止时间记录
│   ├── 任务一/
│   ├── 任务二/
│   └── 开始与完成时间.txt
├── pyproject.toml           # 依赖与 ruff / pytest 配置
└── .env.example             # 阿里云百炼 OpenAI 兼容接口配置模板
```

## 快速开始

1. 环境要求：Python 3.10+（本地开发复用 `conda activate llm-dev`）。
2. 配置环境变量：复制 `.env.example` 为 `.env` 并填入 `LLM_API_KEY`。
3. 安装精简依赖（可编辑模式）：
   ```bash
   pip install -e .
   ```
4. 运行测试与代码检查：
   ```bash
   pytest
   ruff check src tests
   ```

> 详细启动命令、示例用例与评估复现步骤将在任务一/二代码落地后同步补全。
