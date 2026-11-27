from __future__ import annotations

from fastapi import APIRouter, Query, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deps import DB
from app.models.prompt import Prompt
from app.schemas.prompt import (
    PromptCreate,
    PromptDiffResponse,
    PromptOut,
    PromptSummary,
    PromptVersionCreate,
    PromptVersionOut,
    RenderRequest,
    RenderResponse,
)
from app.services import prompts as prompt_service

router = APIRouter(prefix="/prompts", tags=["prompts"])


async def _detail(db, identifier: str) -> Prompt:
    prompt = await prompt_service.get_prompt(db, identifier)
    result = await db.execute(
        select(Prompt).options(selectinload(Prompt.versions)).where(Prompt.id == prompt.id)
    )
    return result.scalar_one()


@router.get("", response_model=list[PromptSummary])
async def list_prompts(db: DB) -> list[Prompt]:
    result = await db.execute(select(Prompt).order_by(Prompt.updated_at.desc()))
    return list(result.scalars().all())


@router.post("", response_model=PromptOut, status_code=status.HTTP_201_CREATED)
async def create_prompt(payload: PromptCreate, db: DB) -> Prompt:
    prompt = await prompt_service.create_prompt(db, payload)
    return await _detail(db, prompt.id)


@router.get("/{identifier}", response_model=PromptOut)
async def get_prompt(identifier: str, db: DB) -> Prompt:
    return await _detail(db, identifier)


@router.post(
    "/{identifier}/versions",
    response_model=PromptVersionOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_prompt_version(identifier: str, payload: PromptVersionCreate, db: DB):
    prompt = await prompt_service.get_prompt(db, identifier)
    return await prompt_service.add_version(db, prompt, payload)


@router.get("/{identifier}/versions/{version}", response_model=PromptVersionOut)
async def get_prompt_version(identifier: str, version: int, db: DB):
    prompt = await prompt_service.get_prompt(db, identifier)
    return prompt_service.resolve_version(prompt, version=version)


@router.post("/{identifier}/versions/{version}/activate", response_model=PromptVersionOut)
async def activate_prompt_version(identifier: str, version: int, db: DB):
    prompt = await prompt_service.get_prompt(db, identifier)
    return await prompt_service.activate_version(db, prompt, version)


@router.post("/{identifier}/render", response_model=RenderResponse)
async def render_prompt(identifier: str, payload: RenderRequest, db: DB) -> RenderResponse:
    prompt = await _detail(db, identifier)
    text, version_obj, missing = await prompt_service.render_prompt(
        db,
        prompt,
        payload.variables,
        version=payload.version,
        label=payload.label,
        strict=payload.strict,
    )
    return RenderResponse(text=text, version=version_obj.version, missing_variables=missing)


@router.get("/{identifier}/diff", response_model=PromptDiffResponse)
async def diff_prompt_versions(
    identifier: str,
    db: DB,
    base: int = Query(..., ge=1),
    target: int = Query(..., ge=1),
) -> PromptDiffResponse:
    prompt = await prompt_service.get_prompt(db, identifier)
    return prompt_service.diff_versions(
        prompt_service.resolve_version(prompt, version=base),
        prompt_service.resolve_version(prompt, version=target),
    )
