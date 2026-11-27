from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.common import ORMModel


class PromptCreate(BaseModel):
    name: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]{1,79}$")
    description: str = ""
    template: str = Field(min_length=1)
    variables: list[str] | None = None
    model_defaults: dict[str, Any] = Field(default_factory=dict)
    labels: list[str] = Field(default_factory=lambda: ["production"])
    changelog: str = "initial version"
    tags: list[str] = Field(default_factory=list)


class PromptVersionCreate(BaseModel):
    template: str = Field(min_length=1)
    changelog: str = ""
    labels: list[str] = Field(default_factory=list)
    model_defaults: dict[str, Any] = Field(default_factory=dict)
    activate: bool = True


class PromptVersionOut(ORMModel):
    id: str
    version: int
    template: str
    variables: list[str]
    model_defaults: dict[str, Any]
    labels: list[str]
    changelog: str
    created_by: str
    created_at: datetime


class PromptOut(ORMModel):
    id: str
    name: str
    description: str
    tags: list[str]
    active_version_id: str | None
    created_at: datetime
    updated_at: datetime
    versions: list[PromptVersionOut] = Field(default_factory=list)


class PromptSummary(ORMModel):
    id: str
    name: str
    description: str
    tags: list[str]
    active_version_id: str | None
    updated_at: datetime


class RenderRequest(BaseModel):
    variables: dict[str, Any] = Field(default_factory=dict)
    version: int | None = None
    label: str | None = None
    strict: bool = True


class RenderResponse(BaseModel):
    text: str
    version: int
    missing_variables: list[str] = Field(default_factory=list)


class PromptDiffResponse(BaseModel):
    from_version: int
    to_version: int
    template_diff: str
    variables_added: list[str]
    variables_removed: list[str]
    model_defaults_changed: bool
