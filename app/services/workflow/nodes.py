from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from langgraph.errors import GraphInterrupt
from langgraph.types import interrupt
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import NodeType, StepStatus
from app.core.errors import AppError, ValidationError
from app.db.base import utcnow
from app.db.session import SessionLocal
from app.models.run import RunStep
from app.schemas.workflow import (
    LLMNodeConfig,
    NodeSpec,
    RAGNodeConfig,
    RouterNodeConfig,
    TemplateNodeConfig,
    ToolNodeConfig,
    ApprovalNodeConfig,
    EndNodeConfig,
)
from app.services.analysis import classify_error
from app.services.embeddings import embedder
from app.services.llm.base import ChatMessage, LLMResult
from app.services.llm.gateway import gateway, json_from_text
from app.services.prompts import get_prompt, render_prompt
from app.services.rag.store import search_chunks
from app.services.tools.registry import tool_registry
from app.services.workflow.spec import parse_node_config
from app.services.workflow.template import (
    build_context,
    evaluate_condition,
    render_value,
    resolve_value,
)

logger = logging.getLogger(__name__)

EmitFn = Callable[[str, dict[str, Any]], Awaitable[None]]
_MAX_FIELD = 20_000


class NodeExecutionError(Exception):
    def __init__(self, node_id: str, cause: BaseException) -> None:
        super().__init__(f"node '{node_id}' failed: {cause}")
        self.node_id = node_id
        self.cause = cause


def _cap(value: Any, limit: int = _MAX_FIELD) -> Any:
    if value is None:
        return None
    try:
        raw = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        raw = str(value)
    if len(raw) <= limit:
        return value
    return {"_truncated": True, "chars": len(raw), "preview": raw[:limit]}


@dataclass
class StepHandle:
    id: str
    node_id: str
    attempt: int
    seq: int
    detail: dict[str, Any] = field(default_factory=dict)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0


class RunRecorder:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self._seq = 0
        self._lock = asyncio.Lock()
        self.tokens_in = 0
        self.tokens_out = 0
        self.cost_usd = 0.0
        self.steps_started = 0

    async def start_step(self, node: NodeSpec, attempt: int, preview: dict[str, Any]) -> StepHandle:
        async with self._lock:
            self._seq += 1
            seq = self._seq
        self.steps_started += 1
        async with SessionLocal() as db:
            step = RunStep(
                run_id=self.run_id,
                node_id=node.id,
                node_type=node.type.value,
                seq=seq,
                attempt=attempt,
                status=StepStatus.RUNNING.value,
                input=_cap(preview),
                detail={},
                started_at=utcnow(),
            )
            db.add(step)
            await db.commit()
            await db.refresh(step)
        return StepHandle(id=step.id, node_id=node.id, attempt=attempt, seq=seq)

    async def finish_step(
        self,
        handle: StepHandle,
        status: StepStatus | str,
        *,
        output: Any = None,
        error: dict[str, Any] | None = None,
        duration_ms: int | None = None,
    ) -> None:
        status_value = status.value if isinstance(status, StepStatus) else status
        self.tokens_in += handle.tokens_in
        self.tokens_out += handle.tokens_out
        self.cost_usd += handle.cost_usd
        async with SessionLocal() as db:
            step = await db.get(RunStep, handle.id)
            if step is None:
                return
            step.status = status_value
            step.output = _cap(output) if output is not None else None
            step.error = _cap(error) if error is not None else None
            step.detail = _cap(handle.detail) or {}
            step.duration_ms = duration_ms
            step.finished_at = utcnow()
            step.tokens_in = handle.tokens_in
            step.tokens_out = handle.tokens_out
            step.cost_usd = handle.cost_usd
            await db.commit()


def record_usage(handle: StepHandle, result: LLMResult, purpose: str = "llm") -> None:
    handle.tokens_in += result.usage.input_tokens
    handle.tokens_out += result.usage.output_tokens
    handle.cost_usd += result.cost_usd
    handle.detail.setdefault("llm_calls", []).append(
        {
            "purpose": purpose,
            "provider": result.provider,
            "model": result.model,
            "input_tokens": result.usage.input_tokens,
            "output_tokens": result.usage.output_tokens,
            "cost_usd": round(result.cost_usd, 6),
            "finish_reason": result.finish_reason,
            "tool_calls": [call.name for call in result.tool_calls],
        }
    )
    handle.detail["model"] = result.model
    handle.detail["provider"] = result.provider


@dataclass
class NodeRuntime:
    run_id: str
    recorder: RunRecorder
    emit: EmitFn
    history: list[dict[str, Any]] = field(default_factory=list)


def _preview_state(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "route": state.get("route"),
        "last_node": state.get("last_node"),
        "vars": state.get("vars"),
        "input": state.get("input"),
    }


def _last_text(state: dict[str, Any]) -> str:
    outputs = state.get("node_outputs") or {}
    last = outputs.get(state.get("last_node") or "")
    if isinstance(last, dict) and last.get("text"):
        return str(last["text"])
    for value in reversed(list(outputs.values())):
        if isinstance(value, dict) and value.get("text"):
            return str(value["text"])
    return str(state.get("answer") or "")


def _merge_output(node: NodeSpec, output: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "node_outputs": {node.id: output},
        "last_node": node.id,
        **extra,
    }


def _should_retry(exc: BaseException) -> bool:
    if isinstance(exc, ValidationError):
        return False
    if isinstance(exc, AppError):
        return exc.code not in {"tool_blocked", "tool_disabled", "model_not_configured"}
    return True


async def _execute_llm(
    node: NodeSpec, state: dict[str, Any], runtime: NodeRuntime, handle: StepHandle
) -> dict[str, Any]:
    config: LLMNodeConfig = parse_node_config(node)
    ctx = build_context(state)
    prompt_version: int | None = None

    if config.prompt_ref:
        async with SessionLocal() as db:
            prompt = await get_prompt(db, config.prompt_ref.name)
            extra_vars = {
                key: resolve_value(value, ctx, strict=False)
                for key, value in config.prompt_ref.variables.items()
            }
            variables = {**ctx, **ctx["input"], **ctx["vars"], **extra_vars}
            text, version_obj, missing = await render_prompt(
                db,
                prompt,
                variables,
                version=config.prompt_ref.version,
                label=config.prompt_ref.label,
                strict=False,
            )
            prompt_version = version_obj.version
            if missing:
                handle.detail["missing_prompt_variables"] = missing
            handle.detail["prompt"] = {
                "name": prompt.name,
                "version": version_obj.version,
                "missing": missing,
            }
            user_text = text
    elif config.prompt:
        user_text = render_value(config.prompt, ctx)
    else:
        raise ValidationError(f"node '{node.id}' has no prompt")

    system_text = render_value(config.system, ctx) if config.system else ""
    messages: list[ChatMessage] = []
    if system_text:
        messages.append(ChatMessage(role="system", content=system_text))
    if config.use_history:
        for item in runtime.history:
            role = item.get("role")
            if role in {"user", "assistant"} and item.get("content"):
                messages.append(ChatMessage(role=role, content=str(item["content"])))
    messages.append(ChatMessage(role="user", content=user_text))
    handle.detail["prompt_preview"] = user_text[:2000]

    async with SessionLocal() as db:
        tools = await tool_registry.list_enabled(db, config.tools)
    tool_defs = [tool_registry.llm_schema(tool) for tool in tools]
    if tool_defs:
        handle.detail["tools"] = [tool.name for tool in tools]

    async def on_token(chunk: str) -> None:
        if config.stream:
            await runtime.emit("token", {"node_id": node.id, "text": chunk})

    mock_response = None
    if config.mock_response:
        mock_response = render_value(config.mock_response, ctx, strict=False)

    final_text = ""
    tool_trace: list[dict[str, Any]] = []
    for round_index in range(config.max_tool_rounds + 1):
        result = await gateway.complete(
            messages,
            config.model,
            tools=tool_defs,
            on_token=on_token,
            extra={"mock_response": mock_response} if mock_response else None,
        )
        record_usage(handle, result)
        final_text = result.text
        if not result.tool_calls:
            break
        if round_index >= config.max_tool_rounds:
            handle.detail["tool_round_limit_reached"] = True
            break
        messages.append(
            ChatMessage(role="assistant", content=result.text, tool_calls=result.tool_calls)
        )
        async with SessionLocal() as db:
            for call in result.tool_calls:
                entry: dict[str, Any] = {"tool": call.name, "arguments": call.arguments}
                try:
                    tool_result = await tool_registry.execute(db, call.name, call.arguments)
                    entry["status"] = "ok"
                    entry["result_preview"] = _cap(tool_result, 1000)
                    content = json.dumps(tool_result, ensure_ascii=False, default=str)
                except Exception as exc:
                    entry["status"] = "error"
                    entry["error"] = str(exc)[:500]
                    content = json.dumps({"error": str(exc)[:500]}, ensure_ascii=False)
                tool_trace.append(entry)
                messages.append(
                    ChatMessage(
                        role="tool",
                        content=content[:8000],
                        tool_call_id=call.id,
                        name=call.name,
                    )
                )
    if tool_trace:
        handle.detail["tool_calls"] = tool_trace

    output = {
        "text": final_text,
        "provider": handle.detail.get("provider"),
        "model": handle.detail.get("model"),
        "usage": {"input_tokens": handle.tokens_in, "output_tokens": handle.tokens_out},
        "tool_trace": tool_trace,
    }
    if config.output_key != "text":
        output[config.output_key] = final_text
    if prompt_version is not None:
        output["prompt_version"] = prompt_version
    return _merge_output(node, output)


async def _execute_rag(
    node: NodeSpec, state: dict[str, Any], runtime: NodeRuntime, handle: StepHandle
) -> dict[str, Any]:
    config: RAGNodeConfig = parse_node_config(node)
    ctx = build_context(state)
    query = render_value(config.query, ctx)
    vector = (await embedder.embed([query]))[0]
    async with SessionLocal() as db:
        hits = await search_chunks(
            db,
            query=query,
            query_vector=vector,
            top_k=config.top_k,
            document_ids=config.document_ids,
            strategy=config.strategy,
            min_score=config.min_score,
        )
    context = "\n\n".join(
        f"[{index + 1}] {hit['title']} (score={hit['score']:.3f})\n{hit['content']}"
        for index, hit in enumerate(hits)
    )
    handle.detail["retrieval"] = {
        "query": query[:500],
        "strategy": config.strategy,
        "hits": [
            {
                "chunk_id": hit["id"],
                "document_id": hit["document_id"],
                "title": hit["title"],
                "score": round(hit["score"], 4),
            }
            for hit in hits
        ],
    }
    output = {
        "query": query,
        "context": context,
        config.output_key: context,
        "chunks": [
            {
                "chunk_id": hit["id"],
                "document_id": hit["document_id"],
                "title": hit["title"],
                "position": hit["position"],
                "content": hit["content"],
                "score": round(hit["score"], 4),
            }
            for hit in hits
        ],
    }
    return _merge_output(node, output)


async def _execute_tool(
    node: NodeSpec, state: dict[str, Any], runtime: NodeRuntime, handle: StepHandle
) -> dict[str, Any]:
    config: ToolNodeConfig = parse_node_config(node)
    ctx = build_context(state)
    arguments = resolve_value(config.arguments, ctx)
    async with SessionLocal() as db:
        result = await tool_registry.execute(
            db, config.tool, arguments if isinstance(arguments, dict) else {}, timeout_s=config.timeout_s
        )
    handle.detail["tool"] = {"name": config.tool, "arguments": _cap(arguments, 2000)}
    return _merge_output(
        node,
        {"tool": config.tool, "arguments": arguments, "result": _cap(result, 20_000)},
    )


async def _execute_router(
    node: NodeSpec, state: dict[str, Any], runtime: NodeRuntime, handle: StepHandle
) -> dict[str, Any]:
    config: RouterNodeConfig = parse_node_config(node)
    ctx = build_context(state)
    reason = ""
    if config.mode == "llm":
        if not config.options:
            raise ValidationError(f"router node '{node.id}' in llm mode needs options")
        instruction = config.prompt or (
            "Classify the request and choose exactly one route from the allowed options.\n"
            f"Allowed routes: {', '.join(config.options)}"
        )
        user_text = render_value(instruction, ctx)
        result = await gateway.complete(
            [
                ChatMessage(
                    role="system",
                    content=(
                        "You are a routing classifier. Reply with a JSON object only, "
                        'shaped like {"route": "<option>", "reason": "<short reason>"}. '
                        f"Valid routes: {', '.join(config.options)}."
                    ),
                ),
                ChatMessage(role="user", content=user_text),
            ],
            config.model,
        )
        record_usage(handle, result, purpose="router")
        try:
            parsed = json_from_text(result.text)
        except ValidationError:
            parsed = {}
        route = str(parsed.get("route", ""))
        reason = str(parsed.get("reason", ""))
        if route not in config.options:
            route = config.default_route
            reason = reason or "model returned an invalid route; using default"
    else:
        route = config.default_route
        for rule in config.rules:
            if evaluate_condition(state, rule.when):
                route = rule.route
                reason = f"matched condition {rule.when.path} {rule.when.op} {rule.when.value!r}"
                break
    handle.detail["route"] = {"route": route, "reason": reason, "mode": config.mode}
    return _merge_output(node, {"route": route, "reason": reason}, route=route)


async def _execute_template(
    node: NodeSpec, state: dict[str, Any], runtime: NodeRuntime, handle: StepHandle
) -> dict[str, Any]:
    config: TemplateNodeConfig = parse_node_config(node)
    ctx = build_context(state)
    text = render_value(config.template, ctx) if config.template else ""
    values = {
        key: resolve_value(value, ctx, strict=False) for key, value in config.mapping.items()
    }
    output: dict[str, Any] = {"text": text, "values": values}
    return _merge_output(node, output)


async def _execute_approval(
    node: NodeSpec, state: dict[str, Any], runtime: NodeRuntime, handle: StepHandle
) -> dict[str, Any]:
    config: ApprovalNodeConfig = parse_node_config(node)
    ctx = build_context(state)
    payload = {
        "node_id": node.id,
        "title": render_value(config.title, ctx, strict=False),
        "description": render_value(config.description, ctx, strict=False),
        "route_options": [config.approve_route, config.reject_route],
    }
    handle.detail["approval_request"] = payload
    decision = interrupt(payload)
    if isinstance(decision, dict):
        approved = bool(decision.get("approved"))
        note = str(decision.get("note", ""))
    else:
        approved = bool(decision)
        note = ""
    route = config.approve_route if approved else config.reject_route
    handle.detail["approval_decision"] = {"approved": approved, "note": note, "route": route}
    return _merge_output(
        node, {"approved": approved, "note": note}, route=route
    )


async def _execute_end(
    node: NodeSpec, state: dict[str, Any], runtime: NodeRuntime, handle: StepHandle
) -> dict[str, Any]:
    config: EndNodeConfig = parse_node_config(node)
    ctx = build_context(state)
    answer = render_value(config.output, ctx, strict=False) if config.output else _last_text(state)
    return _merge_output(node, {"answer": answer}, answer=answer)


async def execute_node(
    node: NodeSpec, state: dict[str, Any], runtime: NodeRuntime, handle: StepHandle
) -> dict[str, Any]:
    if node.type == NodeType.START:
        return _merge_output(node, {"input": state.get("input") or {}})
    if node.type == NodeType.LLM:
        return await _execute_llm(node, state, runtime, handle)
    if node.type == NodeType.RAG:
        return await _execute_rag(node, state, runtime, handle)
    if node.type == NodeType.TOOL:
        return await _execute_tool(node, state, runtime, handle)
    if node.type == NodeType.ROUTER:
        return await _execute_router(node, state, runtime, handle)
    if node.type == NodeType.TEMPLATE:
        return await _execute_template(node, state, runtime, handle)
    if node.type == NodeType.APPROVAL:
        return await _execute_approval(node, state, runtime, handle)
    if node.type == NodeType.END:
        return await _execute_end(node, state, runtime, handle)
    raise ValidationError(f"unsupported node type '{node.type}'")


def make_node_function(node: NodeSpec, runtime: NodeRuntime) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
    timeout_s = node.timeout_s or 180.0

    async def invoke(state: dict[str, Any]) -> dict[str, Any]:
        max_attempts = node.retry.max_attempts
        for attempt in range(1, max_attempts + 1):
            handle = await runtime.recorder.start_step(node, attempt, _preview_state(state))
            await runtime.emit(
                "node.started",
                {
                    "node_id": node.id,
                    "node_type": node.type.value,
                    "attempt": attempt,
                    "seq": handle.seq,
                },
            )
            started = time.perf_counter()
            try:
                async with asyncio.timeout(timeout_s):
                    output = await execute_node(node, state, runtime, handle)
            except GraphInterrupt:
                duration = int((time.perf_counter() - started) * 1000)
                await runtime.recorder.finish_step(
                    handle, StepStatus.WAITING_APPROVAL, duration_ms=duration
                )
                await runtime.emit(
                    "node.waiting_approval",
                    {"node_id": node.id, "seq": handle.seq, "detail": handle.detail},
                )
                raise
            except asyncio.CancelledError:
                duration = int((time.perf_counter() - started) * 1000)
                await runtime.recorder.finish_step(
                    handle,
                    StepStatus.CANCELLED,
                    error={"code": "cancelled", "category": "internal", "message": "run cancelled"},
                    duration_ms=duration,
                )
                await runtime.emit("node.cancelled", {"node_id": node.id, "seq": handle.seq})
                raise
            except Exception as exc:
                duration = int((time.perf_counter() - started) * 1000)
                error = classify_error(exc, node_id=node.id)
                await runtime.recorder.finish_step(
                    handle,
                    StepStatus.FAILED,
                    error=error,
                    duration_ms=duration,
                )
                await runtime.emit(
                    "node.failed",
                    {
                        "node_id": node.id,
                        "attempt": attempt,
                        "seq": handle.seq,
                        "duration_ms": duration,
                        "error": error,
                    },
                )
                if attempt < max_attempts and _should_retry(exc):
                    await asyncio.sleep(node.retry.backoff_s * attempt)
                    continue
                raise NodeExecutionError(node.id, exc) from exc

            duration = int((time.perf_counter() - started) * 1000)
            await runtime.recorder.finish_step(
                handle,
                StepStatus.SUCCEEDED,
                output={key: value for key, value in output.items() if key != "node_outputs"}
                | (output.get("node_outputs", {}).get(node.id) or {}),
                duration_ms=duration,
            )
            await runtime.emit(
                "node.finished",
                {
                    "node_id": node.id,
                    "attempt": attempt,
                    "seq": handle.seq,
                    "duration_ms": duration,
                    "tokens_in": handle.tokens_in,
                    "tokens_out": handle.tokens_out,
                    "cost_usd": round(handle.cost_usd, 6),
                    "route": output.get("route"),
                },
            )
            return output
        raise NodeExecutionError(node.id, RuntimeError("node produced no result"))

    return invoke
