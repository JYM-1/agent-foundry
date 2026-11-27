from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.models.workflow import Workflow, WorkflowVersion
from app.schemas.workflow import (
    WorkflowCreate,
    WorkflowDiffResponse,
    WorkflowSpec,
    WorkflowVersionCreate,
)
from app.services.workflow.spec import diff_specs, validate_spec


def _ensure_valid(spec: WorkflowSpec) -> None:
    report = validate_spec(spec)
    if not report.valid:
        raise ValidationError(
            "invalid workflow spec",
            details={
                "errors": report.errors,
                "warnings": [warning.model_dump() for warning in report.warnings],
            },
        )


async def create_workflow(db: AsyncSession, payload: WorkflowCreate) -> Workflow:
    _ensure_valid(payload.spec)
    existing = (await db.execute(select(Workflow).where(Workflow.name == payload.name))).scalar_one_or_none()
    if existing:
        raise ConflictError(f"workflow '{payload.name}' already exists")
    workflow = Workflow(name=payload.name, description=payload.description, tags=payload.tags)
    db.add(workflow)
    await db.flush()
    version = WorkflowVersion(
        workflow_id=workflow.id,
        version=1,
        spec=payload.spec.model_dump(mode="json"),
        notes=payload.notes,
    )
    db.add(version)
    await db.flush()
    if payload.activate:
        workflow.active_version_id = version.id
    await db.commit()
    await db.refresh(workflow, ["versions"])
    return workflow


async def get_workflow(db: AsyncSession, identifier: str) -> Workflow:
    result = await db.execute(
        select(Workflow)
        .options(selectinload(Workflow.versions))
        .where((Workflow.id == identifier) | (Workflow.name == identifier))
        .execution_options(populate_existing=True)
    )
    workflow = result.scalar_one_or_none()
    if workflow is None:
        raise NotFoundError("workflow", identifier)
    return workflow


async def list_workflows(db: AsyncSession) -> list[Workflow]:
    result = await db.execute(select(Workflow).order_by(Workflow.updated_at.desc()))
    return list(result.scalars().all())


def resolve_version(workflow: Workflow, version: int | None = None) -> WorkflowVersion:
    if version is not None:
        for item in workflow.versions:
            if item.version == version:
                return item
        raise NotFoundError("workflow version", str(version))
    for item in workflow.versions:
        if item.id == workflow.active_version_id:
            return item
    if workflow.versions:
        return workflow.versions[-1]
    raise NotFoundError("workflow version", workflow.id)


async def add_version(
    db: AsyncSession, workflow: Workflow, payload: WorkflowVersionCreate
) -> WorkflowVersion:
    _ensure_valid(payload.spec)
    next_version = max((item.version for item in workflow.versions), default=0) + 1
    version = WorkflowVersion(
        workflow_id=workflow.id,
        version=next_version,
        spec=payload.spec.model_dump(mode="json"),
        notes=payload.notes,
    )
    db.add(version)
    await db.flush()
    if payload.activate:
        workflow.active_version_id = version.id
    workflow.description = payload.spec.description or workflow.description
    await db.commit()
    await db.refresh(version)
    await db.refresh(workflow, ["versions"])
    return version


async def activate_version(
    db: AsyncSession, workflow: Workflow, version: int
) -> WorkflowVersion:
    target = resolve_version(workflow, version)
    workflow.active_version_id = target.id
    await db.commit()
    await db.refresh(target)
    return target


def diff_versions(from_version: WorkflowVersion, to_version: WorkflowVersion) -> WorkflowDiffResponse:
    diff = diff_specs(
        WorkflowSpec.model_validate(from_version.spec),
        WorkflowSpec.model_validate(to_version.spec),
    )
    diff.from_version = from_version.version
    diff.to_version = to_version.version
    return diff
