from __future__ import annotations

import asyncio
from typing import Any

from app.core.constants import ErrorCategory, StepStatus
from app.core.errors import AppError, ValidationError
from app.models.run import Run, RunStep

_CATEGORY_BY_CODE = {
    "model_error": ErrorCategory.MODEL,
    "model_not_configured": ErrorCategory.MODEL,
    "tool_error": ErrorCategory.TOOL,
    "tool_timeout": ErrorCategory.TOOL,
    "tool_blocked": ErrorCategory.TOOL,
    "tool_http_error": ErrorCategory.TOOL,
    "tool_disabled": ErrorCategory.TOOL,
    "tool_response_too_large": ErrorCategory.TOOL,
    "validation_error": ErrorCategory.TEMPLATE,
    "embedding_error": ErrorCategory.RETRIEVAL,
    "embedding_not_configured": ErrorCategory.RETRIEVAL,
}

_HINTS = {
    ErrorCategory.MODEL: "检查 Provider 的 API Key、模型名、配额与网络；429/5xx 会自动重试。",
    ErrorCategory.TOOL: "检查工具参数与配置；HTTP 工具还要求域名在允许列表中。",
    ErrorCategory.RETRIEVAL: "检查 Embedding 配置；更换模型后需要重建索引。",
    ErrorCategory.TEMPLATE: "对照运行输入与上游节点输出，检查提示词变量和表达式路径。",
    ErrorCategory.TIMEOUT: "提高节点或运行超时，或缩小提示词与工具延迟。",
    ErrorCategory.APPROVAL: "运行正在等待人工决策，可通过 /runs/{id}/resume 恢复。",
    ErrorCategory.VALIDATION: "先调用 /workflows/validate 查看具体错误。",
    ErrorCategory.INTERNAL: "查看服务端日志；该错误尚未归类。",
}


def classify_error(exc: BaseException, *, node_id: str | None = None) -> dict[str, Any]:
    cause = exc
    while hasattr(cause, "cause") and getattr(cause, "cause") is not None:
        cause = getattr(cause, "cause")

    if node_id is None:
        node_id = getattr(exc, "node_id", None)

    if isinstance(cause, (asyncio.TimeoutError, TimeoutError)):
        category = ErrorCategory.TIMEOUT
        code = "timeout"
    elif isinstance(cause, AppError):
        code = cause.code
        category = _CATEGORY_BY_CODE.get(code, ErrorCategory.INTERNAL)
        if isinstance(cause, ValidationError):
            category = ErrorCategory.TEMPLATE
        if code == "approval_required":
            category = ErrorCategory.APPROVAL
    elif isinstance(cause, PermissionError):
        category = ErrorCategory.TOOL
        code = "permission_denied"
    else:
        category = ErrorCategory.INTERNAL
        code = type(cause).__name__

    message = str(cause)
    details = cause.details if isinstance(cause, AppError) else None
    return {
        "code": code,
        "category": category.value,
        "message": message[:1000],
        "node_id": node_id,
        "retryable": bool(isinstance(cause, AppError) and cause.details and cause.details.get("retryable")),
        "hint": _HINTS[category],
        "details": details,
    }


def analyze_run(run: Run, steps: list[RunStep]) -> dict[str, Any]:
    failed = [step for step in steps if step.status == StepStatus.FAILED.value]
    retries = [step for step in steps if step.attempt > 1]
    durations = [step.duration_ms or 0 for step in steps]
    slowest = max(steps, key=lambda step: step.duration_ms or 0, default=None)
    total_tokens = sum((step.tokens_in or 0) + (step.tokens_out or 0) for step in steps)

    recommendations: list[str] = []
    if run.status == "failed" and run.error:
        recommendations.append(run.error.get("hint", "检查失败步骤及其错误详情。"))
    if failed:
        recommendations.append("失败节点：" + "、".join(sorted({step.node_id for step in failed})))
    if retries:
        recommendations.append(
            f"有 {len(retries)} 次步骤重试，请在步骤详情里检查 Provider 或工具的瞬时错误。"
        )
    if slowest is not None and (slowest.duration_ms or 0) > 20_000:
        recommendations.append(
            f"节点 {slowest.node_id} 耗时 {slowest.duration_ms} ms，可考虑缓存或缩小提示词。"
        )
    if total_tokens > 50_000:
        recommendations.append("Token 用量偏高，可以精简检索上下文或降低 max_tokens。")
    if run.cost_usd > 0.05:
        recommendations.append("单次运行成本超过 $0.05，可在评测中对比不同模型。")
    models = {
        detail.get("model")
        for step in steps
        for detail in [step.detail or {}]
        if detail.get("model")
    }
    if models and all(str(model).startswith("mock") for model in models):
        recommendations.append("本次使用 Mock 模型；接入真实 Provider 后才能评估回答质量。")

    return {
        "status": run.status,
        "failed_nodes": sorted({step.node_id for step in failed}),
        "retry_count": len(retries),
        "step_count": len(steps),
        "total_tokens": total_tokens,
        "avg_step_ms": int(sum(durations) / len(durations)) if durations else 0,
        "slowest_node": (
            {"node_id": slowest.node_id, "duration_ms": slowest.duration_ms} if slowest else None
        ),
        "recommendations": recommendations,
    }
