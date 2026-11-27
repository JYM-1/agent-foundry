from __future__ import annotations

from fastapi import APIRouter, Query, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deps import DB
from app.models.workflow import Workflow
from app.schemas.common import ValidationReport
from app.schemas.workflow import (
    ValidateRequest,
    WorkflowCreate,
    WorkflowDiffResponse,
    WorkflowOut,
    WorkflowSpec,
    WorkflowVersionCreate,
    WorkflowVersionOut,
)
from app.services import workflows as workflow_service
from app.services.workflow.spec import validate_spec

router = APIRouter(prefix="/workflows", tags=["workflows"])


async def _detail(db, identifier: str) -> Workflow:
    workflow = await workflow_service.get_workflow(db, identifier)
    result = await db.execute(
        select(Workflow).options(selectinload(Workflow.versions)).where(Workflow.id == workflow.id)
    )
    return result.scalar_one()


@router.get("", response_model=list[WorkflowOut])
async def list_workflows(db: DB) -> list[Workflow]:
    return await workflow_service.list_workflows(db)


@router.post("", response_model=WorkflowOut, status_code=status.HTTP_201_CREATED)
async def create_workflow(payload: WorkflowCreate, db: DB) -> Workflow:
    workflow = await workflow_service.create_workflow(db, payload)
    return await _detail(db, workflow.id)


@router.post("/validate", response_model=ValidationReport)
async def validate_workflow(payload: ValidateRequest) -> ValidationReport:
    return validate_spec(payload.spec)


@router.get("/{identifier}", response_model=WorkflowOut)
async def get_workflow(identifier: str, db: DB) -> Workflow:
    return await _detail(db, identifier)


@router.post(
    "/{identifier}/versions",
    response_model=WorkflowVersionOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_version(identifier: str, payload: WorkflowVersionCreate, db: DB):
    workflow = await workflow_service.get_workflow(db, identifier)
    return await workflow_service.add_version(db, workflow, payload)


@router.get("/{identifier}/versions/{version}", response_model=WorkflowVersionOut)
async def get_version(identifier: str, version: int, db: DB):
    workflow = await workflow_service.get_workflow(db, identifier)
    return workflow_service.resolve_version(workflow, version)


@router.post("/{identifier}/versions/{version}/activate", response_model=WorkflowVersionOut)
async def activate_version(identifier: str, version: int, db: DB):
    workflow = await workflow_service.get_workflow(db, identifier)
    return await workflow_service.activate_version(db, workflow, version)


@router.get("/{identifier}/diff", response_model=WorkflowDiffResponse)
async def diff_versions(
    identifier: str,
    db: DB,
    base: int = Query(..., ge=1),
    target: int = Query(..., ge=1),
) -> WorkflowDiffResponse:
    workflow = await workflow_service.get_workflow(db, identifier)
    return workflow_service.diff_versions(
        workflow_service.resolve_version(workflow, base),
        workflow_service.resolve_version(workflow, target),
    )


@router.post("/{identifier}/validate", response_model=ValidationReport)
async def validate_stored_workflow(identifier: str, db: DB) -> ValidationReport:
    workflow = await workflow_service.get_workflow(db, identifier)
    version = workflow_service.resolve_version(workflow)
    return validate_spec(WorkflowSpec.model_validate(version.spec))
