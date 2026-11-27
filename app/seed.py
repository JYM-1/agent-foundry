from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import EvalRunStatus
from app.db.session import SessionLocal
from app.models.eval import EvalRun
from app.models.prompt import Prompt
from app.schemas.eval import CaseCreate, CasesBulkCreate, DatasetCreate, EvalRunCreate, MetricConfig
from app.schemas.knowledge import DocumentCreate
from app.schemas.prompt import PromptCreate, PromptVersionCreate
from app.schemas.run import RunCreate
from app.schemas.workflow import WorkflowCreate, WorkflowSpec, WorkflowVersionCreate
from app.services import evals as eval_service
from app.services import prompts as prompt_service
from app.services import workflows as workflow_service
from app.services.rag.service import ingest_document
from app.services.runner import run_manager
from app.services.tools.registry import tool_registry

logger = logging.getLogger(__name__)

RAG_PROMPT_V1 = """你是一个严谨的知识库助手。
根据下面的资料回答用户问题；如果资料不足，请明确说明。

资料：
{{ context }}

问题：{{ question }}
"""

RAG_PROMPT_V2 = """你是一个严谨的知识库助手。
只依据下面的资料回答，控制在三句话以内，并尽量标注引用编号。
资料不足时必须说明“资料中未提及”。

资料：
{{ context }}

问题：{{ question }}
"""

DEMO_LLM_ANSWER = (
    "（演示模式）平台覆盖提示词管理、RAG 管线、工具注册、工作流编排、Trace 记录与效果评测，"
    "并支持条件路由、并行分支、人工审批与失败分析。"
)


def knowledge_answer_spec(
    *,
    prompt_label: str = "production",
    system: str = "你是一个面向开发者的 AI 平台助手，回答要准确、简洁。",
    version_note: str = "",
) -> dict[str, Any]:
    return {
        "description": "RAG 知识问答" + (f"（{version_note}）" if version_note else ""),
        "variables": {"audience": "developer"},
        "nodes": [
            {"id": "start", "type": "start", "name": "开始"},
            {
                "id": "retrieve",
                "type": "rag",
                "name": "检索知识库",
                "config": {"query": "{{ input.question }}", "top_k": 4, "strategy": "hybrid"},
            },
            {
                "id": "answer",
                "type": "llm",
                "name": "生成回答",
                "config": {
                    "prompt_ref": {
                        "name": "support-answer",
                        "label": prompt_label,
                        "variables": {
                            "question": "{{ input.question }}",
                            "context": "{{ nodes.retrieve.context }}",
                        },
                    },
                    "system": system,
                    "use_history": True,
                    "model": {"temperature": 0.2, "max_tokens": 800},
                    "mock_response": DEMO_LLM_ANSWER,
                },
            },
            {"id": "end", "type": "end", "name": "结束"},
        ],
        "edges": [
            {"source": "start", "target": "retrieve"},
            {"source": "retrieve", "target": "answer"},
            {"source": "answer", "target": "end"},
        ],
    }


def ops_copilot_spec() -> dict[str, Any]:
    return {
        "description": "工具调用 + 条件路由示例：mode=calc 时走计算器，否则走对话",
        "variables": {},
        "nodes": [
            {"id": "start", "type": "start"},
            {
                "id": "router",
                "type": "router",
                "name": "意图路由",
                "config": {
                    "mode": "rules",
                    "options": ["calc", "chat"],
                    "default_route": "chat",
                    "rules": [
                        {"route": "calc", "when": {"path": "input.mode", "op": "eq", "value": "calc"}}
                    ],
                },
            },
            {
                "id": "calc",
                "type": "tool",
                "name": "安全计算器",
                "config": {
                    "tool": "calculator",
                    "arguments": {"expression": "{{ input.expression }}"},
                },
            },
            {
                "id": "format",
                "type": "template",
                "name": "格式化结果",
                "config": {"template": "计算结果：{{ nodes.calc.result.result }}"},
            },
            {
                "id": "chat",
                "type": "llm",
                "name": "对话回答",
                "config": {
                    "prompt": "{{ input.question }}",
                    "model": {},
                    "mock_response": "（演示模式）这是经过路由的对话分支回答。",
                },
            },
            {"id": "end", "type": "end"},
        ],
        "edges": [
            {"source": "start", "target": "router"},
            {"source": "router", "target": "calc", "when": {"route": "calc"}},
            {"source": "router", "target": "chat", "when": {"route": "chat"}},
            {"source": "calc", "target": "format"},
            {"source": "format", "target": "end"},
            {"source": "chat", "target": "end"},
        ],
    }


def approval_spec() -> dict[str, Any]:
    return {
        "description": "人工审批后再发布，展示中断与恢复",
        "nodes": [
            {"id": "start", "type": "start"},
            {
                "id": "gate",
                "type": "approval",
                "name": "发布审批",
                "config": {
                    "title": "发布确认",
                    "description": "确认发布内容：{{ input.content }}",
                },
            },
            {
                "id": "approved",
                "type": "template",
                "config": {"template": "发布已批准：{{ input.content }}"},
            },
            {
                "id": "rejected",
                "type": "template",
                "config": {"template": "发布被拒绝：{{ input.content }}"},
            },
            {"id": "end", "type": "end"},
        ],
        "edges": [
            {"source": "start", "target": "gate"},
            {"source": "gate", "target": "approved", "when": {"route": "approved"}},
            {"source": "gate", "target": "rejected", "when": {"route": "rejected"}},
            {"source": "approved", "target": "end"},
            {"source": "rejected", "target": "end"},
        ],
    }


DOCUMENTS = [
    DocumentCreate(
        title="平台能力总览",
        source="docs/overview.md",
        meta={"section": "overview"},
        content="""# AI 应用开发底座

平台面向 AI 应用原型的快速构建与调试，覆盖提示词管理、RAG 管线、工具注册、工作流编排、Trace 记录和效果评测。

## 分层架构

- 接入层：FastAPI 异步接口、SSE 事件流、统一的错误与请求追踪。
- 编排层：基于 LangGraph 的工作流编译与执行，支持条件路由、并行分支、人工审批和断点恢复。
- 能力层：模型网关、Prompt 版本管理、向量检索、工具注册中心。
- 观测层：节点级 Trace、Token/成本核算、失败分类与运行分析。
- 评测层：数据集、规则指标、LLM 评审、版本对比。

## 适用场景

适合个人 Agent 原型、内部工具编排与效果回归；当前定位为原型，尚未覆盖多租户、配额与企业级权限。
""",
    ),
    DocumentCreate(
        title="工作流编排说明",
        source="docs/workflow.md",
        meta={"section": "workflow"},
        content="""# 工作流编排

工作流由节点（Node）和有向边（Edge）组成，是一个带状态的图。每次运行都绑定一个不可变的工作流版本。

## 节点类型

- start / end：入口与出口。
- llm：调用模型，可绑定 Prompt 版本、工具和会话历史。
- rag：向量或混合检索，把命中的片段注入上下文。
- tool：调用已注册工具，参数支持模板表达式。
- router：按规则或模型输出设置 route，驱动条件边。
- template：使用 Jinja 沙箱渲染结构化变量。
- approval：通过 LangGraph interrupt 暂停运行，等待人工批准。

## 状态与恢复

执行状态包含 input、vars、node_outputs、last_node 与 route。节点输出按 `nodes.<node_id>` 引用。
审批中断后，运行进入 waiting_approval；恢复时使用 Command(resume=...) 从检查点继续，并允许附加 input_patch。

## 并行与循环

一个节点可以有多条无条件出边，形成并行分支；汇合节点会在所有上游完成后执行。
条件边可以构成受 recursion_limit 约束的循环，纯无条件环会在保存时被拒绝。
""",
    ),
    DocumentCreate(
        title="RAG 与评测指南",
        source="docs/rag-eval.md",
        meta={"section": "quality"},
        content="""# RAG 与效果评测

## RAG 管线

文档经过规范化、段落切分、向量化后写入 PostgreSQL + pgvector（本地模式退化为 SQLite + Python 余弦）。
检索支持向量召回与混合排序：0.75 * 向量相似度 + 0.25 * 词法覆盖度。

## 检索建议

- 切分目标约 900 字符，重叠 120 字符，保留 Markdown 标题作为元数据。
- 生产环境建议使用真实 Embedding 模型，并在更换模型后重建索引。
- 可以为不同工作流指定 document_ids，实现知识域隔离。

## 评测

评测集由输入与期望输出组成。平台内置 exact_match、contains、regex、json_field、latency 与 llm_judge 指标。
评测运行会为每个用例创建独立的 Run，产出逐用例得分与汇总指标，并支持两个评测运行的对比（win/loss/tie）。
""",
    ),
    DocumentCreate(
        title="部署与运行模式",
        source="docs/deploy.md",
        meta={"section": "deploy"},
        content="""# 部署与运行模式

## 本地零依赖模式

默认使用 SQLite、确定性哈希向量与 Mock 模型，适合离线开发和测试。
Mock 模型不会产生真实语义回答，但完整走通编排、工具、Trace 与评测链路。

## Docker 模式

docker compose 启动 PostgreSQL(pgvector)、Redis 与 API。设置 FOUNDRY_LLM_PROVIDER 为 anthropic 或 openai，
即可接入真实模型；OpenAI 兼容端点可指向 vLLM、Ollama、DeepSeek 等服务。

## 已知限制

LangGraph 检查点当前保存在进程内存中，服务重启后等待审批的运行会被标记失败。
生产化需要接入持久化 checkpointer、Alembic 迁移、多租户鉴权、配额与限流。
""",
    ),
]


async def _wait_eval(eval_run_id: str, timeout_s: float = 180) -> EvalRun:
    deadline = asyncio.get_running_loop().time() + timeout_s
    while True:
        async with SessionLocal() as db:
            eval_run = await db.get(EvalRun, eval_run_id)
            if eval_run is None:
                raise RuntimeError(f"eval run {eval_run_id} disappeared")
            if eval_run.status != EvalRunStatus.RUNNING.value:
                return eval_run
        if asyncio.get_running_loop().time() > deadline:
            raise TimeoutError("timed out waiting for eval run")
        await asyncio.sleep(0.2)


async def seed_demo(db: AsyncSession, *, with_samples: bool = True) -> dict[str, Any]:
    existing = (
        await db.execute(select(Prompt).where(Prompt.name == "support-answer"))
    ).scalar_one_or_none()
    if existing:
        return {"status": "skipped", "reason": "demo data already present"}

    prompt = await prompt_service.create_prompt(
        db,
        PromptCreate(
            name="support-answer",
            description="知识库问答的基线提示词",
            template=RAG_PROMPT_V1,
            labels=["production"],
            changelog="initial baseline",
            tags=["rag", "support"],
        ),
    )
    v2 = await prompt_service.add_version(
        db,
        prompt,
        PromptVersionCreate(
            template=RAG_PROMPT_V2,
            changelog="更严格的引用与长度约束",
            labels=["staging"],
            activate=False,
        ),
    )

    documents = []
    for document in DOCUMENTS:
        stored, _ = await ingest_document(db, document)
        documents.append(stored)

    workflow = await workflow_service.create_workflow(
        db,
        WorkflowCreate(
            name="knowledge-answer",
            description="检索知识库并生成带引用的回答",
            tags=["rag", "demo"],
            spec=WorkflowSpec.model_validate(knowledge_answer_spec()),
            notes="initial version",
        ),
    )
    workflow_v2 = await workflow_service.add_version(
        db,
        workflow,
        WorkflowVersionCreate(
            spec=WorkflowSpec.model_validate(
                knowledge_answer_spec(
                    prompt_label="staging",
                    system="你是一个严格依据资料回答的平台助手。",
                    version_note="staging prompt",
                )
            ),
            notes="使用 staging 提示词与更严格的系统指令",
            activate=False,
        ),
    )
    ops = await workflow_service.create_workflow(
        db,
        WorkflowCreate(
            name="ops-copilot",
            description="条件路由 + 工具调用示例",
            tags=["tool", "demo"],
            spec=WorkflowSpec.model_validate(ops_copilot_spec()),
        ),
    )
    approval = await workflow_service.create_workflow(
        db,
        WorkflowCreate(
            name="approval-publish",
            description="人工审批工作流",
            tags=["approval", "demo"],
            spec=WorkflowSpec.model_validate(approval_spec()),
        ),
    )

    dataset = await eval_service.create_dataset(
        db, DatasetCreate(name="platform-qa", description="平台知识问答的冒烟评测集")
    )
    await eval_service.add_cases(
        db,
        dataset,
        CasesBulkCreate(
            cases=[
                CaseCreate(
                    case_key="q1",
                    input={"question": "平台有哪些核心能力？"},
                    expected={"answer": "RAG"},
                ),
                CaseCreate(
                    case_key="q2",
                    input={"question": "工作流支持哪些编排能力？"},
                    expected={"answer": "路由"},
                ),
                CaseCreate(
                    case_key="q3",
                    input={"question": "如何做效果评测？"},
                    expected={"answer": "评测"},
                ),
            ]
        ),
    )

    summary: dict[str, Any] = {
        "status": "seeded",
        "prompt": {"id": prompt.id, "staging_version": v2.version},
        "documents": len(documents),
        "workflows": {
            "knowledge-answer": workflow.id,
            "knowledge-answer-v2": workflow_v2.version,
            "ops-copilot": ops.id,
            "approval-publish": approval.id,
        },
        "dataset": dataset.id,
    }
    if not with_samples:
        return summary

    rag_run = await run_manager.create_run(
        db,
        RunCreate(
            workflow_id=workflow.id,
            input={"question": "平台能做什么，适合什么场景？"},
            session_id="demo-session",
        ),
        origin="seed",
    )
    rag_done = await run_manager.wait_for_terminal(rag_run.id, timeout_s=120)

    calc_run = await run_manager.create_run(
        db,
        RunCreate(
            workflow_id=ops.id,
            input={"mode": "calc", "expression": "12*(3+4)"},
        ),
        origin="seed",
    )
    calc_done = await run_manager.wait_for_terminal(calc_run.id, timeout_s=120)

    eval_v1 = await eval_service.create_eval_run(
        db,
        EvalRunCreate(
            dataset_id=dataset.id,
            workflow_id=workflow.id,
            metrics=[
                MetricConfig(name="contains", threshold=1.0),
                MetricConfig(name="latency", threshold=1.0, max_ms=60_000),
            ],
        ),
    )
    await _wait_eval(eval_v1.id)
    eval_v2 = await eval_service.create_eval_run(
        db,
        EvalRunCreate(
            dataset_id=dataset.id,
            workflow_id=workflow.id,
            version=workflow_v2.version,
            metrics=[
                MetricConfig(name="contains", threshold=1.0),
                MetricConfig(name="latency", threshold=1.0, max_ms=60_000),
            ],
        ),
    )
    await _wait_eval(eval_v2.id)

    summary["samples"] = {
        "rag_run": {"id": rag_run.id, "status": rag_done.status, "answer": (rag_done.output or {}).get("answer")},
        "calc_run": {"id": calc_run.id, "status": calc_done.status, "answer": (calc_done.output or {}).get("answer")},
        "eval_v1": eval_v1.id,
        "eval_v2": eval_v2.id,
    }
    return summary


async def seed_all(*, with_samples: bool = True) -> dict[str, Any]:
    async with SessionLocal() as db:
        await tool_registry.seed_builtins(db)
        return await seed_demo(db, with_samples=with_samples)
