from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.constants import NodeType
from app.schemas.common import ORMModel


class ModelOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str | None = None
    model: str | None = None
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int = Field(default=1024, ge=1, le=32000)
    top_p: float = Field(default=1.0, gt=0.0, le=1.0)
    stop: list[str] = Field(default_factory=list)


class PromptRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    version: int | None = None
    label: str | None = None
    variables: dict[str, str] = Field(default_factory=dict)


class RetryPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=1, ge=1, le=5)
    backoff_s: float = Field(default=0.5, ge=0.0, le=30.0)


class LLMNodeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str | None = None
    prompt_ref: PromptRef | None = None
    system: str | None = None
    model: ModelOptions = Field(default_factory=ModelOptions)
    tools: list[str] = Field(default_factory=list)
    use_history: bool = False
    output_key: str = "text"
    max_tool_rounds: int = Field(default=2, ge=0, le=5)
    stream: bool = True
    mock_response: str | None = None


class RAGNodeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = "{{ input.question }}"
    top_k: int = Field(default=5, ge=1, le=20)
    document_ids: list[str] = Field(default_factory=list)
    strategy: Literal["vector", "hybrid"] = "hybrid"
    min_score: float = Field(default=0.0, ge=0.0, le=1.0)
    output_key: str = "context"


class ToolNodeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    timeout_s: float | None = Field(default=None, gt=0, le=300)


class ConditionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    op: Literal["eq", "ne", "contains", "not_contains", "exists", "gt", "gte", "lt", "lte", "in", "regex"] = "eq"
    value: Any = None


class RouteRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    route: str
    when: ConditionSpec


class RouterNodeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["rules", "llm"] = "rules"
    rules: list[RouteRule] = Field(default_factory=list)
    options: list[str] = Field(default_factory=list)
    default_route: str = "default"
    prompt: str | None = None
    model: ModelOptions = Field(default_factory=ModelOptions)


class TemplateNodeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template: str | None = None
    mapping: dict[str, str] = Field(default_factory=dict)


class ApprovalNodeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = "Approval required"
    description: str = ""
    approve_route: str = "approved"
    reject_route: str = "rejected"


class EndNodeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output: str | None = None


class NodeSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_-]{0,63}$")
    type: NodeType
    name: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    retry: RetryPolicy = Field(default_factory=RetryPolicy)
    timeout_s: float | None = Field(default=None, gt=0, le=600)
    position: dict[str, float] | None = None


class RouteMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    route: str | list[str]


class EdgeSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    target: str
    when: RouteMatch | None = None


class WorkflowSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = ""
    entry: str | None = None
    variables: dict[str, Any] = Field(default_factory=dict)
    nodes: list[NodeSpec] = Field(min_length=1)
    edges: list[EdgeSpec] = Field(default_factory=list)
    recursion_limit: int = Field(default=25, ge=2, le=100)

    @model_validator(mode="after")
    def _check_entry(self) -> WorkflowSpec:
        node_ids = {n.id for n in self.nodes}
        starts = [n.id for n in self.nodes if n.type == NodeType.START]
        if self.entry is None:
            if len(starts) != 1:
                raise ValueError("entry is required unless the workflow has exactly one start node")
            self.entry = starts[0]
        if self.entry not in node_ids:
            raise ValueError(f"entry node '{self.entry}' does not exist")
        return self


class WorkflowCreate(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]{1,79}$")
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    spec: WorkflowSpec
    notes: str = "initial version"
    activate: bool = True


class WorkflowVersionCreate(BaseModel):
    spec: WorkflowSpec
    notes: str = ""
    activate: bool = True


class WorkflowVersionOut(ORMModel):
    id: str
    version: int
    spec: dict[str, Any]
    notes: str
    created_by: str
    created_at: datetime


class WorkflowOut(ORMModel):
    id: str
    name: str
    description: str
    tags: list[str]
    active_version_id: str | None
    created_at: datetime
    updated_at: datetime
    versions: list[WorkflowVersionOut] = Field(default_factory=list)


class WorkflowSummary(ORMModel):
    id: str
    name: str
    description: str
    tags: list[str]
    active_version_id: str | None
    updated_at: datetime


class ValidateRequest(BaseModel):
    spec: WorkflowSpec


class NodeChange(BaseModel):
    node_id: str
    kind: Literal["added", "removed", "changed"]
    fields: list[str] = Field(default_factory=list)


class WorkflowDiffResponse(BaseModel):
    from_version: int
    to_version: int
    nodes: list[NodeChange]
    edges_added: list[str]
    edges_removed: list[str]
    variables_changed: bool
    entry_changed: bool
