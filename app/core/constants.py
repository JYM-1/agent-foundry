from __future__ import annotations

from enum import StrEnum


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}


class StepStatus(StrEnum):
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class NodeType(StrEnum):
    START = "start"
    END = "end"
    LLM = "llm"
    RAG = "rag"
    TOOL = "tool"
    ROUTER = "router"
    TEMPLATE = "template"
    APPROVAL = "approval"


class ToolKind(StrEnum):
    BUILTIN = "builtin"
    HTTP = "http"


class DocumentStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"


class EvalRunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ErrorCategory(StrEnum):
    MODEL = "model"
    TOOL = "tool"
    RETRIEVAL = "retrieval"
    TEMPLATE = "template"
    TIMEOUT = "timeout"
    VALIDATION = "validation"
    APPROVAL = "approval"
    INTERNAL = "internal"
