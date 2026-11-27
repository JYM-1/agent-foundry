from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.common import ORMModel


class ToolCreate(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_]{1,63}$")
    description: str = ""
    kind: Literal["builtin", "http"] = "http"
    input_schema: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}, "additionalProperties": False}
    )
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    timeout_s: float = Field(default=20.0, gt=0, le=300)
    risk: Literal["low", "medium", "high"] = "low"


class ToolUpdate(BaseModel):
    description: str | None = None
    input_schema: dict[str, Any] | None = None
    config: dict[str, Any] | None = None
    enabled: bool | None = None
    timeout_s: float | None = Field(default=None, gt=0, le=300)
    risk: Literal["low", "medium", "high"] | None = None


class ToolOut(ORMModel):
    id: str
    name: str
    description: str
    kind: str
    input_schema: dict[str, Any]
    config: dict[str, Any]
    enabled: bool
    timeout_s: float
    risk: str
    created_at: datetime
    updated_at: datetime


class ToolInvokeRequest(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolInvokeResponse(BaseModel):
    tool: str
    result: Any
    duration_ms: int
