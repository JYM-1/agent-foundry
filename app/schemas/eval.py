from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.common import ORMModel


class DatasetCreate(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]{1,79}$")
    description: str = ""


class CaseCreate(BaseModel):
    case_key: str | None = None
    input: dict[str, Any] = Field(default_factory=dict)
    expected: dict[str, Any] = Field(default_factory=dict)
    meta: dict[str, Any] = Field(default_factory=dict)


class CasesBulkCreate(BaseModel):
    cases: list[CaseCreate] = Field(min_length=1, max_length=500)


class CaseOut(ORMModel):
    id: str
    case_key: str
    position: int
    input: dict[str, Any]
    expected: dict[str, Any]
    meta: dict[str, Any]


class DatasetOut(ORMModel):
    id: str
    name: str
    description: str
    created_at: datetime
    cases: list[CaseOut] = Field(default_factory=list)


class MetricConfig(BaseModel):
    name: Literal["exact_match", "contains", "regex", "json_field", "latency", "llm_judge"]
    field: str | None = None
    target: str | None = None
    threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    weight: float = Field(default=1.0, gt=0)
    max_ms: int = Field(default=10_000, ge=1)

    model_config = {"extra": "forbid"}


class EvalRunCreate(BaseModel):
    dataset_id: str
    workflow_id: str
    version: int | None = None
    metrics: list[MetricConfig] = Field(
        default_factory=lambda: [
            MetricConfig(name="contains", threshold=1.0),
            MetricConfig(name="latency"),
        ]
    )
    judge_model: dict[str, Any] | None = None
    max_cases: int | None = Field(default=None, ge=1, le=200)


class EvalResultOut(ORMModel):
    id: str
    case_id: str
    case_key: str
    run_id: str | None
    output: dict[str, Any] | None
    scores: dict[str, Any]
    passed: bool
    latency_ms: int | None
    cost_usd: float
    error: dict[str, Any] | None


class EvalRunOut(ORMModel):
    id: str
    dataset_id: str
    workflow_id: str
    workflow_version_id: str
    status: str
    metrics: dict[str, Any]
    config: dict[str, Any]
    error: dict[str, Any] | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class EvalRunDetail(EvalRunOut):
    results: list[EvalResultOut] = Field(default_factory=list)


class CaseComparison(BaseModel):
    case_key: str
    base_score: float | None
    candidate_score: float | None
    verdict: Literal["win", "loss", "tie", "unknown"]


class EvalCompare(BaseModel):
    base_eval_run_id: str
    candidate_eval_run_id: str
    metric_deltas: dict[str, float]
    wins: int
    losses: int
    ties: int
    cases: list[CaseComparison]
