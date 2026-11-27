# Agent Foundry · AI 应用开发底座与智能体编排平台

[![Mock 功能全览](docs/assets/demo-preview.gif)](docs/demo.mp4)

[在线演示](https://jym-1.github.io/agent-foundry/)（Mock 1:30 + 真实模型 0:47，中文字幕）完整章节目录见 [docs/demo-chapters.txt](docs/demo-chapters.txt)

## 项目速览

| 维度 | 内容 |
| --- | --- |
| 项目角色 | 独立开发：架构设计、后端、工作流、控制台、Trace/评测、测试与容器化 |
| 业务场景 | AI 应用原型：Prompt 版本 → RAG → 工具 → LangGraph 编排 → 人工审批 → Trace → 评测 |
| 核心架构 | FastAPI + LangGraph StateGraph + 模型网关 + RAG + 工具注册 + SSE/Trace + 评测 |
| 安全与风险 | Jinja 沙箱、工具 JSON Schema、HTTP 域名白名单 / 私网阻断、可选 API Key、`Idempotency-Key` |
| 稳定性 | 任务状态机、并发槽、重试/超时、取消、审批恢复、SSE 回放、重启孤儿运行回收 |
| 技术栈 | Python 3.11+ · FastAPI · LangGraph · SQLAlchemy async · SQLite / PostgreSQL + pgvector · Redis · Docker · 原生前端 |
| 交付验证 | 15 项自动化测试 · 2 段演示视频 · Mock + 真实 Provider · GitHub Pages |

**项目成果**：完成可运行的 Agent 原型底座，覆盖提示词版本、RAG、工具、工作流编排、人工审批、Trace 与评测，配有控制台、Docker、自动化测试和可复现的演示视频。

项目定位是 AI 应用原型底座，不是企业生产级平台。默认 Mock 模式可离线运行；真实 Anthropic-compatible Provider 已验证（`claude-sonnet-5`），真实回答、Token/成本、工具调用和评测均已跑通。RAG 默认仍使用离线 Hash Embedding，真实语义检索需要额外配置 Embedding 并重建索引。

## 设计目标

Agent 原型的难点通常不是“调用一次模型”，而是让能力可复用、执行可控制、结果可解释、改动可比较。

- **能力可复用**：Prompt、知识文档、工具和工作流分别版本化，不把某个 Prompt 写死在一次运行里。
- **执行可控制**：用 LangGraph 表达条件、并行、重试、超时与人工审批；运行锁定工作流版本。
- **结果可解释**：节点级 Trace 记录输入、输出、模型、工具、Token、成本和失败分类。
- **改动可比较**：固定数据集运行不同工作流 / Prompt 版本，给出逐用例结果和版本对比。

## 核心能力

- **版本化 Prompt 与工作流**：模板变量、不可变版本、production / staging 标签、沙箱渲染、缺失变量校验和版本 diff；运行锁定工作流版本。
- **RAG 管线**：标题感知切分、Hash / OpenAI Embedding、SQLite / pgvector 双路径、向量 + 词法混合排序和 Redis 查询缓存。
- **工具治理**：JSON Schema 参数校验、内置工具、HTTP 工具、域名白名单、私网 SSRF 阻断、超时与响应大小限制。
- **LangGraph 编排**：条件路由、并行分支、循环上限、节点重试 / 超时、运行取消和断点恢复。
- **人工接管**：LangGraph `interrupt()` 暂停，计划审批与高风险操作可取消或批准后 `Command(resume=...)` 原地恢复。
- **可观测与失败分析**：SSE 实时事件流、节点级 Trace、Token / 成本、失败分类、运行建议和完整步骤输入输出。
- **评测与对比**：数据集、`contains` / `exact_match` / `regex` / `json_field` / `latency` / `llm_judge` 指标、逐用例结果和版本对比。
- **双模型、双主题**：Mock / Anthropic / OpenAI 兼容 Provider；深色优先的控制台与浅色模式，终端日志始终高可读。

**规模数字**：8 个节点类型 · 3 个模型 Provider · 6 类评测指标 · 15 项测试 · 2 段演示视频。

## 演示场景

| 视频 | 时间 | 场景 | 展示点 |
| --- | --- | --- | --- |
| Mock | 00:05 | 概览 | 运行统计、六段能力链路、最近运行 |
| Mock | 00:13 | 工作流与版本 | 节点结构、JSON 校验、版本 diff |
| Mock | 00:19 | 提示词 | 版本管理、沙箱渲染、模板 diff |
| Mock | 00:25 | 知识库 | 文档导入、片段切分、混合检索 |
| Mock | 00:29 | 工具 | Schema 校验、调用结果、工具配置 |
| Mock | 00:35 | 运行与 Trace | SSE、节点瀑布、步骤详情、运行分析 |
| Mock | 00:44 | 路由与容错 | 条件路由、工具节点、故意失败与失败分析 |
| Mock | 00:55 | 人工审批 | 暂停、取消、批准与断点恢复 |
| Mock | 01:10 | 评测 | 数据集、逐用例指标、评测对比 |
| Mock | 01:20 | 双主题 | 深色 / 浅色切换，终端日志 |
| Live | 00:05 | 真实 Provider | 侧边栏 `anthropic · python-cosine`，真实运行统计 |
| Live | 00:12 | 真实问答与 Trace | 真实回答、真实 Token / 成本、provider / model |
| Live | 00:26 | 真实工具调用 | 模型自主调用 `calculator`，结果 `4053` 回传模型 |
| Live | 00:37 | 真实评测 | 3 个用例真实调用，100% 通过，平均 3.1s，成本约 `$0.036` |

[在线演示页](https://jym-1.github.io/agent-foundry/) 支持两段视频与章节跳转；视频为静音中文字幕版，完整章节目录见 [docs/demo-chapters.txt](docs/demo-chapters.txt)。演示页包含项目概览、两段视频、功能卡片、三步架构与系统分层，完整技术说明在本 README 中。

> 在线演示页由 `docs/index.html` 发布；在仓库 `Settings → Pages` 中选择 `/docs` 后生效。如果最终仓库名不是 `-`，把上方在线演示链接替换成实际的 Pages 地址。

## 系统架构

```mermaid
flowchart LR
  UI["控制台 / SSE"] --> API["FastAPI"]
  API --> RUN["Run Manager"]
  RUN --> GRAPH["LangGraph StateGraph"]
  GRAPH --> LLM["模型网关"]
  GRAPH --> RAG["RAG 管线"]
  GRAPH --> TOOLS["工具注册中心"]
  GRAPH --> TRACE["Trace / 分析"]
  API --> EVAL["评测服务"]
  LLM --> P1["Mock"]
  LLM --> P2["Anthropic"]
  LLM --> P3["OpenAI 兼容"]
  RAG --> DB[("PostgreSQL + pgvector / SQLite")]
  API --> DB
  API --> REDIS[("Redis 会话 / 缓存")]
  EVAL --> DB
```

| 层 | 组成 | 职责 |
| --- | --- | --- |
| 接入层 | FastAPI、SSE、API Key、请求 ID | 异步 HTTP、任务创建、事件流、统一错误响应 |
| 编排层 | LangGraph StateGraph、Run Manager、WorkflowSpec | 图编译、条件边、并行分支、重试、审批中断、检查点恢复 |
| 能力层 | 模型网关、Prompt 版本、RAG、工具注册中心 | 模型调用、模板渲染、检索、工具执行 |
| 观测层 | Trace、运行分析 | 节点级步骤、Token / 成本、失败分类与优化建议 |
| 评测层 | 数据集、指标、评测运行 | 逐用例执行、指标聚合、版本对比 |
| 存储层 | PostgreSQL + pgvector / SQLite、Redis | 持久化、向量检索、会话与查询缓存 |

### 一次运行如何发生

1. `POST /api/v1/runs` 写入 `Run(queued)`，可带 `Idempotency-Key`；运行锁定工作流版本。
2. Run Manager 读取 `WorkflowSpec`，编译为 LangGraph `StateGraph`，初始化 `input` / `vars`。
3. 节点包装器处理重试、超时和步骤记录；LLM、RAG、工具调用写入 Trace，并通过 SSE 广播事件。
4. Router 根据 `route` 走条件边，支持并行分支；审批节点通过 `interrupt()` 暂停为 `waiting_approval`。
5. 运行结束后聚合 Token / 成本、写入最终状态与输出，关闭事件流；审批运行可用 `Command(resume=...)` 恢复。

## 核心模块

| 模块 | 位置 | 职责 |
| --- | --- | --- |
| API | `app/api/` | 路由、依赖、鉴权、SSE 与错误封装 |
| Run Manager | `app/services/runner.py` | 队列、并发、状态机、取消、审批恢复 |
| Workflow | `app/services/workflow/` | Spec 校验、模板、节点、LangGraph 编译、事件总线 |
| Model Gateway | `app/services/llm/` | Mock / Anthropic / OpenAI 兼容 Provider、重试、Token、成本 |
| RAG | `app/services/rag/` | 切分、Embedding、pgvector / Python 检索、混合排序 |
| Tools | `app/services/tools/` | 工具注册、Schema 校验、内置工具、HTTP 工具 |
| Eval | `app/services/evals.py` | 数据集、指标、评测执行与版本对比 |
| Analysis | `app/services/analysis.py` | 失败分类与运行分析 |
| Console | `web/` | 无构建步骤的控制台 |
| Demo Page | `docs/` | GitHub Pages 静态视频页与素材 |

## 工作流 DSL

工作流由节点与有向边组成，节点类型包括：

| 类型 | 用途 |
| --- | --- |
| `start` / `end` | 入口与出口 |
| `llm` | 模型调用；支持 `prompt` / `prompt_ref`、工具循环、流式输出、会话历史 |
| `rag` | 检索并把片段注入 `context`，可限定 `document_ids` |
| `tool` | 调用注册工具，参数支持 `{{ input.x }}` 表达式 |
| `router` | 规则或模型路由，写入 `route`，驱动条件边 |
| `template` | Jinja 沙箱模板或结构化映射 |
| `approval` | LangGraph `interrupt()` 人工审批 |

运行状态字段：`input`、`vars`、`node_outputs`、`last_node`、`route`、`answer`。节点输出通过 `{{ nodes.<node_id>.<field> }}` 引用。

```json
{
  "nodes": [
    {"id": "start", "type": "start"},
    {"id": "retrieve", "type": "rag", "config": {"query": "{{ input.question }}", "top_k": 4}},
    {"id": "answer", "type": "llm", "config": {
      "prompt": "资料：{{ nodes.retrieve.context }}\n问题：{{ input.question }}",
      "model": {"temperature": 0.2}
    }},
    {"id": "end", "type": "end"}
  ],
  "edges": [
    {"source": "start", "target": "retrieve"},
    {"source": "retrieve", "target": "answer"},
    {"source": "answer", "target": "end"}
  ]
}
```

条件边写作 `{"source": "router", "target": "calc", "when": {"route": "calc"}}`；同一节点多条无条件出边形成并行分支，汇合节点等待所有上游完成。纯无条件环在保存时被拒绝，条件环受 `recursion_limit` 约束。

## 数据模型

| 实体 | 关键字段 / 用途 |
| --- | --- |
| `prompts` / `prompt_versions` | 名称、模板、变量、标签、不可变版本 |
| `workflows` / `workflow_versions` | 工作流元信息与版本化 `WorkflowSpec` |
| `runs` / `run_steps` | 运行状态、输入输出、Token / 成本、节点 Trace |
| `documents` / `chunks` | 文档、切片、Embedding、检索元数据 |
| `tools` | 工具名称、JSON Schema、配置、启用状态、超时 |
| `eval_datasets` / `eval_cases` | 评测集与输入 / 期望输出 |
| `eval_runs` / `eval_results` | 评测运行、指标汇总、逐用例分数 |

## API 速览

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `POST` | `/api/v1/runs` | 发起运行，支持幂等键 |
| `GET` | `/api/v1/runs/{id}/events` | SSE 实时事件流 |
| `GET` | `/api/v1/runs/{id}/trace` | Trace 与运行分析 |
| `POST` | `/api/v1/runs/{id}/resume` | 批准 / 拒绝审批 |
| `POST` | `/api/v1/runs/{id}/cancel` | 取消运行 |
| `POST` | `/api/v1/workflows/{id}/versions` | 保存工作流版本 |
| `POST` | `/api/v1/prompts/{id}/render` | 渲染 Prompt |
| `POST` | `/api/v1/rag/search` | 混合检索 |
| `POST` | `/api/v1/tools/{name}/invoke` | 调用工具 |
| `POST` | `/api/v1/evals/runs` | 发起评测 |
| `GET` | `/api/v1/evals/compare` | 对比两次评测 |

## 目录结构

```text
app/
  api/              路由与鉴权
  core/             配置、错误、日志、常量
  db/               async engine、UTC 时间、向量列
  models/           SQLAlchemy 模型
  schemas/          API Schema 与工作流 DSL
  services/
    llm/            模型网关与 Provider
    rag/            切分、检索、入库
    tools/          工具注册与内置工具
    workflow/       校验、模板、节点、LangGraph 编译、事件
    runner.py       运行管理、取消、审批、恢复
    evals.py        评测执行与对比
    analysis.py     失败分类与运行分析
web/                控制台
docs/               GitHub Pages 视频页、视频与素材
tests/              单元测试 + API 全流程测试
```

## 关键配置

| 变量 | 默认值 / 说明 |
| --- | --- |
| `FOUNDRY_DATABASE_URL` | 默认 `sqlite+aiosqlite:///./data/foundry.db`；也可用 `postgresql+asyncpg://...` |
| `FOUNDRY_REDIS_URL` | 空则使用进程内缓存；Docker 模式使用 Redis |
| `FOUNDRY_LLM_PROVIDER` | `mock` / `anthropic` / `openai` |
| `FOUNDRY_EMBEDDING_PROVIDER` | `hash`（离线） / `openai` |
| `FOUNDRY_RUN_CONCURRENCY` | 同时执行的运行数，默认 `4` |
| `FOUNDRY_RUN_TIMEOUT_S` | 单次运行墙钟超时，默认 `300` |
| `FOUNDRY_TOOL_HTTP_ALLOWED_HOSTS` | HTTP 工具域名白名单，逗号分隔 |
| `FOUNDRY_API_KEY` | 设置后启用单 Key 鉴权，健康检查除外 |

## 启动与访问

本地零依赖模式（SQLite + 哈希向量 + Mock 模型）：

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m app.cli seed
uvicorn app.main:app --reload --port 8000
```

| 入口 | 地址 | 用途 |
| --- | --- | --- |
| Web 控制台 | <http://127.0.0.1:8000> | 工作流、Prompt、知识库、工具、运行与评测 |
| API 文档 | <http://127.0.0.1:8000/docs> | Swagger UI 与接口调试 |
| 健康检查 | <http://127.0.0.1:8000/api/v1/health> | 数据库、缓存、Provider 与向量模式 |
| 存活检查 | <http://127.0.0.1:8000/healthz> | 仅返回 `{"status":"ok"}` |

服务启动时会自动建表并注入内置工具；`python -m app.cli seed` 会写入演示 Prompt、知识文档、工作流、评测集和示例运行，重复执行会跳过已存在的演示数据。只想准备数据、不跑示例运行和评测时：

```powershell
python -m app.cli seed --no-samples
```

注意：如果已经切换到真实 Provider，默认 `seed` 会执行 2 次示例运行和 2 次评测，产生真实 Token 成本；只准备数据时请加 `--no-samples`。

如果 8000 端口被占用，临时换一个端口即可：

```powershell
uvicorn app.main:app --reload --port 8123
```

此时控制台、API 文档和健康检查分别变为 `http://127.0.0.1:8123`、`/docs` 和 `/api/v1/health`。

Docker 模式（PostgreSQL + pgvector + Redis）：

```powershell
docker compose up -d --build
docker compose exec api python -m app.cli seed
```

Docker 默认映射 `8000:8000`，启动后访问方式与本地模式一致。

## 接入真实模型

默认使用 Mock，适合离线演示和测试。接入真实模型只需在项目根目录 `.env` 中设置 Provider；`FOUNDRY_LLM_PROVIDER` 支持 `mock`、`anthropic`、`openai`，其中 `openai` 同时覆盖 OpenAI 兼容端点。本项目所有配置统一使用 `FOUNDRY_` 前缀，示例模型名仅作占位，以服务商当前提供的 ID 为准。

先准备配置：

```powershell
Copy-Item .env.example .env
# macOS / Linux: cp .env.example .env
```

已有 `.env` 时直接编辑，不要覆盖其中的 Key。修改配置后重启服务。

### Anthropic / Claude

```dotenv
FOUNDRY_LLM_PROVIDER=anthropic
FOUNDRY_ANTHROPIC_API_KEY=sk-ant-xxxxxxxx
FOUNDRY_ANTHROPIC_BASE_URL=https://api.anthropic.com
FOUNDRY_ANTHROPIC_MODEL=claude-sonnet-5
```

`FOUNDRY_ANTHROPIC_BASE_URL` 不带 `/v1`，Provider 会自行拼接 `/v1/messages`。

### OpenAI / DeepSeek / Ollama / 兼容端点

```dotenv
# OpenAI
FOUNDRY_LLM_PROVIDER=openai
FOUNDRY_OPENAI_API_KEY=sk-xxxxxxxx
FOUNDRY_OPENAI_BASE_URL=https://api.openai.com/v1
FOUNDRY_OPENAI_MODEL=gpt-4o-mini

# DeepSeek（OpenAI 兼容）
# FOUNDRY_LLM_PROVIDER=openai
# FOUNDRY_OPENAI_API_KEY=sk-xxxxxxxx
# FOUNDRY_OPENAI_BASE_URL=https://api.deepseek.com/v1
# FOUNDRY_OPENAI_MODEL=deepseek-chat

# 本地 Ollama（Key 可填任意非空值）
# FOUNDRY_LLM_PROVIDER=openai
# FOUNDRY_OPENAI_API_KEY=ollama
# FOUNDRY_OPENAI_BASE_URL=http://localhost:11434/v1
# FOUNDRY_OPENAI_MODEL=qwen2.5:7b
```

任何兼容 `POST /chat/completions` 的服务都可以通过 `FOUNDRY_OPENAI_BASE_URL` 接入；Base URL 要包含服务要求的版本前缀（通常以 `/v1` 结尾）。

可选失败降级：

```dotenv
FOUNDRY_LLM_FALLBACK_PROVIDER=mock
```

未配置 Key 时请求会返回 `model_not_configured`，不会静默使用 Mock；`FOUNDRY_LLM_FALLBACK_PROVIDER` 只在主 Provider 调用失败时尝试。

演示录制使用 DeepSeek 的 Anthropic 兼容端点 `https://api.deepseek.com/anthropic`，Provider 配为 `anthropic`、模型为 `claude-sonnet-5`。该组合已在真实问答、真实工具调用和真实评测中验证。

### 真实语义向量

默认 `FOUNDRY_EMBEDDING_PROVIDER=hash`，只做离线确定性检索，不提供真实语义。切换 OpenAI Embedding：

```dotenv
FOUNDRY_EMBEDDING_PROVIDER=openai
FOUNDRY_EMBEDDING_MODEL=text-embedding-3-small
FOUNDRY_EMBEDDING_BASE_URL=https://api.openai.com/v1
FOUNDRY_EMBEDDING_API_KEY=sk-xxxxxxxx
FOUNDRY_EMBEDDING_DIM=1536
```

`FOUNDRY_EMBEDDING_DIM` 必须与模型实际输出维度一致。切换 Embedding Provider / 模型后，旧文档的向量不可继续使用：删除旧文档并重新导入；若维度改变，则重建 `chunks` 表或数据库。

### 向量库

- 默认 SQLite：向量存为 JSON，检索在 Python 中计算余弦相似度。
- PostgreSQL：使用 pgvector；Docker 镜像自带扩展，查询失败会回退到 Python 余弦。
- 项目没有单独的 Chroma / 外部向量库开关，向量模式由 `FOUNDRY_DATABASE_URL` 决定。

### 确认是否真的接通

打开 `http://127.0.0.1:8000/api/v1/health`，确认 `llm.default_provider` 与目标 Provider 一致且 `configured=true`；运行一次 `knowledge-answer`，在 Trace 中检查 `provider` / `model`、Token 与成本是否存在。Mock 模式不会产生真实语义回答。

## 验证

```powershell
pytest -q
# 15 passed
```

测试覆盖模板与条件表达式、切分、工作流校验、计算器安全、Prompt 版本与渲染、RAG 检索、工具调用、SSE 回放、审批恢复、评测对比、错误响应、可选 API Key 与幂等请求。

真实模型演示中已验证：`anthropic` Provider、`claude-sonnet-5` 真实回答、真实 Token / 成本、模型自主调用 `calculator`，以及 3 个用例的真实评测。

## 项目边界

- 运行检查点保存在进程内存，服务重启后审批中的运行会失败
- 单租户单 API Key，没有 RBAC、配额和限流
- 没有 Alembic 迁移；Embedding 维度变更需要重建表
- 评测任务在进程内并发，大规模评测需要独立队列
- 文档仅支持文本 / Markdown，PDF / DOCX 需要额外解析器
