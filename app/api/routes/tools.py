from __future__ import annotations

from fastapi import APIRouter, status
from sqlalchemy import select

import time

from app.api.deps import DB
from app.core.errors import ConflictError, ValidationError
from app.models.tool import Tool
from app.schemas.tool import (
    ToolCreate,
    ToolInvokeRequest,
    ToolInvokeResponse,
    ToolOut,
    ToolUpdate,
)
from app.services.tools.builtins import BUILTIN_TOOLS
from app.services.tools.registry import tool_registry, validate_http_config

router = APIRouter(prefix="/tools", tags=["tools"])


@router.get("", response_model=list[ToolOut])
async def list_tools(db: DB) -> list[Tool]:
    result = await db.execute(select(Tool).order_by(Tool.name))
    return list(result.scalars().all())


@router.get("/builtins")
async def list_builtin_specs() -> list[dict]:
    return [
        {"name": name, "description": spec["description"], "input_schema": spec["input_schema"]}
        for name, spec in BUILTIN_TOOLS.items()
    ]


@router.post("", response_model=ToolOut, status_code=status.HTTP_201_CREATED)
async def create_tool(payload: ToolCreate, db: DB) -> Tool:
    if payload.input_schema.get("type") != "object":
        raise ValidationError("input_schema must be an object schema")
    if payload.kind == "http":
        validate_http_config(payload.config)
    else:
        if payload.name not in BUILTIN_TOOLS:
            raise ValidationError(f"builtin '{payload.name}' is not available")
    existing = (await db.execute(select(Tool).where(Tool.name == payload.name))).scalar_one_or_none()
    if existing:
        raise ConflictError(f"tool '{payload.name}' already exists")
    tool = Tool(
        name=payload.name,
        description=payload.description,
        kind=payload.kind,
        input_schema=payload.input_schema,
        config=payload.config,
        enabled=payload.enabled,
        timeout_s=payload.timeout_s,
        risk=payload.risk,
    )
    db.add(tool)
    await db.commit()
    await db.refresh(tool)
    return tool


@router.patch("/{name}", response_model=ToolOut)
async def update_tool(name: str, payload: ToolUpdate, db: DB) -> Tool:
    tool = await tool_registry.get_tool(db, name)
    changes = payload.model_dump(exclude_none=True)
    if "config" in changes and tool.kind == "http":
        validate_http_config({**(tool.config or {}), **changes["config"]})
    if "input_schema" in changes and changes["input_schema"].get("type") != "object":
        raise ValidationError("input_schema must be an object schema")
    for key, value in changes.items():
        setattr(tool, key, value)
    await db.commit()
    await db.refresh(tool)
    return tool


@router.post("/{name}/invoke", response_model=ToolInvokeResponse)
async def invoke_tool(name: str, payload: ToolInvokeRequest, db: DB) -> ToolInvokeResponse:
    started = time.perf_counter()
    result = await tool_registry.execute(db, name, payload.arguments)
    return ToolInvokeResponse(
        tool=name,
        result=result,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
