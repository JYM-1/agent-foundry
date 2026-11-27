from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.common import ORMModel


class RunCreate(BaseModel):
    workflow_id: str
    version: int | None = None
    input: dict[str, Any] = Field(default_factory=dict)
    session_id: str | None = Field(default=None, max_length=120)
    request_id: str | None = Field(default=None, max_length=120)


class ApprovalRequest(BaseModel):
    approved: bool
    note: str = ""
    input_patch: dict[str, Any] = Field(default_factory=dict)


class StepOut(ORMModel):
    id: str
    node_id: str
    node_type: str
    seq: int
    attempt: int
    status: str
    input: dict[str, Any] | None
    output: dict[str, Any] | None
    error: dict[str, Any] | None
    detail: dict[str, Any]
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int | None
    tokens_in: int
    tokens_out: int
    cost_usd: float


class RunSummary(ORMModel):
    id: str
    workflow_id: str
    workflow_version_id: str
    status: str
    input: dict[str, Any]
    output: dict[str, Any] | None
    error: dict[str, Any] | None
    pending: dict[str, Any] | None
    session_id: str | None
    origin: str
    tokens_in: int
    tokens_out: int
    cost_usd: float
    latency_ms: int | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class RunDetail(RunSummary):
    state: dict[str, Any] | None
    steps: list[StepOut] = Field(default_factory=list)
    analysis: dict[str, Any] | None = None
    workflow_version: int | None = None
    workflow_name: str | None = None


class RunPage(BaseModel):
    items: list[RunSummary]
    total: int
    limit: int
    offset: int


class SessionState(BaseModel):
    session_id: str
    messages: list[dict[str, Any]]
    ttl_seconds: int | None = None
