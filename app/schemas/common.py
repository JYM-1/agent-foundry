from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class ValidationWarning(BaseModel):
    code: str
    message: str
    node_id: str | None = None


class ValidationReport(BaseModel):
    valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[ValidationWarning] = Field(default_factory=list)


class Paginated(BaseModel):
    items: list[Any]
    total: int
    limit: int
    offset: int


class TimestampedOut(ORMModel):
    id: str
    created_at: datetime
    updated_at: datetime
