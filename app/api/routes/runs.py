from __future__ import annotations

import json
import time
from typing import Any

from fastapi import APIRouter, Query, Request, Response, status
from sse_starlette.sse import EventSourceResponse
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.api.deps import DB
from app.core.constants import RunStatus
from app.db.session import SessionLocal
from app.models.run import Run, RunStep
from app.models.workflow import Workflow, WorkflowVersion
from app.schemas.run import (
    ApprovalRequest,
    RunCreate,
    RunDetail,
    RunPage,
    RunSummary,
    SessionState,
)
from app.services.analysis import analyze_run
from app.services.cache import sessions
from app.services.runner import run_manager
from app.services.workflow.events import event_bus

router = APIRouter(tags=["runs"])
_TERMINAL = {RunStatus.SUCCEEDED.value, RunStatus.FAILED.value, RunStatus.CANCELLED.value}


async def _load_run_detail(db, run_id: str) -> Run:
    result = await db.execute(
        select(Run).options(selectinload(Run.steps)).where(Run.id == run_id)
    )
    run = result.scalar_one_or_none()
    if run is None:
        from app.core.errors import NotFoundError

        raise NotFoundError("run", run_id)
    return run


async def _run_meta(db, run: Run) -> dict[str, Any]:
    workflow = await db.get(Workflow, run.workflow_id)
    version = await db.get(WorkflowVersion, run.workflow_version_id)
    return {
        "workflow_name": workflow.name if workflow else None,
        "workflow_version": version.version if version else None,
    }


@router.post("/runs", response_model=RunSummary, status_code=status.HTTP_202_ACCEPTED)
async def create_run(payload: RunCreate, request: Request, db: DB) -> Run:
    if not payload.request_id:
        payload.request_id = request.headers.get("Idempotency-Key") or None
    return await run_manager.create_run(db, payload)


@router.get("/runs", response_model=RunPage)
async def list_runs(
    db: DB,
    workflow_id: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> RunPage:
    conditions = []
    if workflow_id:
        conditions.append(Run.workflow_id == workflow_id)
    if status_filter:
        conditions.append(Run.status == status_filter)
    total = int(
        (
            await db.execute(select(func.count()).select_from(Run).where(*conditions))
        ).scalar_one()
        or 0
    )
    result = await db.execute(
        select(Run)
        .where(*conditions)
        .order_by(Run.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    runs = list(result.scalars().all())
    return RunPage(
        items=[RunSummary.model_validate(run) for run in runs],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/runs/{run_id}", response_model=RunDetail)
async def get_run(run_id: str, db: DB) -> RunDetail:
    run = await _load_run_detail(db, run_id)
    detail = RunDetail.model_validate(run)
    detail.steps = sorted(detail.steps, key=lambda step: step.seq)
    detail.analysis = analyze_run(run, run.steps)
    meta = await _run_meta(db, run)
    detail.workflow_name = meta["workflow_name"]
    detail.workflow_version = meta["workflow_version"]
    return detail


@router.post("/runs/{run_id}/cancel", response_model=RunSummary)
async def cancel_run(run_id: str, db: DB) -> Run:
    await run_manager.cancel(run_id)
    return await _load_run_detail(db, run_id)


@router.post("/runs/{run_id}/resume", response_model=RunSummary, status_code=status.HTTP_202_ACCEPTED)
async def resume_run(run_id: str, payload: ApprovalRequest, db: DB) -> Run:
    await run_manager.resume(run_id, payload)
    return await _load_run_detail(db, run_id)


def _event_payload(event_type: str, data: dict[str, Any]) -> dict[str, str]:
    return {
        "data": json.dumps(
            {"type": event_type, "ts": time.time(), "run_id": data.pop("run_id", None), "data": data},
            ensure_ascii=False,
            default=str,
        )
    }


async def _synthesize_events(run_id: str):
    async with SessionLocal() as db:
        run = await db.get(Run, run_id)
        if run is None:
            return
        steps = (
            await db.execute(
                select(RunStep).where(RunStep.run_id == run_id).order_by(RunStep.seq)
            )
        ).scalars().all()
        for step in steps:
            yield _event_payload(
                "node.finished" if step.status == "succeeded" else "node.failed",
                {
                    "run_id": run_id,
                    "node_id": step.node_id,
                    "node_type": step.node_type,
                    "status": step.status,
                    "seq": step.seq,
                    "duration_ms": step.duration_ms,
                    "tokens_in": step.tokens_in,
                    "tokens_out": step.tokens_out,
                    "cost_usd": step.cost_usd,
                    "error": step.error,
                },
            )
        if run.status == RunStatus.SUCCEEDED.value:
            yield _event_payload(
                "run.succeeded",
                {
                    "run_id": run_id,
                    "answer": (run.output or {}).get("answer", ""),
                    "latency_ms": run.latency_ms,
                    "tokens_in": run.tokens_in,
                    "tokens_out": run.tokens_out,
                    "cost_usd": run.cost_usd,
                },
            )
        elif run.status == RunStatus.FAILED.value:
            yield _event_payload("run.failed", {"run_id": run_id, "error": run.error})
        elif run.status == RunStatus.CANCELLED.value:
            yield _event_payload("run.cancelled", {"run_id": run_id})


@router.get("/runs/{run_id}/events")
async def stream_run_events(run_id: str, db: DB, after: int = Query(default=0, ge=0)):
    run = await _load_run_detail(db, run_id)
    meta = await _run_meta(db, run)
    snapshot = {
        "run": RunSummary.model_validate(run).model_dump(mode="json"),
        **meta,
    }

    async def generator():
        yield _event_payload("run.snapshot", {"run_id": run_id, "snapshot": snapshot})
        if run.status in _TERMINAL:
            async for event in _synthesize_events(run_id):
                yield event
            yield _event_payload("stream.end", {"run_id": run_id})
            return
        sent = 0
        async for event in event_bus.subscribe(run_id):
            if int(event.get("seq", 0)) <= after:
                continue
            sent += 1
            yield {"data": json.dumps(event, ensure_ascii=False, default=str)}
        if sent == 0:
            async for event in _synthesize_events(run_id):
                yield event
        yield _event_payload("stream.end", {"run_id": run_id})

    return EventSourceResponse(generator(), ping=15)


@router.get("/runs/{run_id}/trace")
async def get_trace(run_id: str, db: DB) -> dict:
    run = await _load_run_detail(db, run_id)
    meta = await _run_meta(db, run)
    return {
        "run_id": run.id,
        "trace_id": run.id,
        **meta,
        "status": run.status,
        "tokens": {"in": run.tokens_in, "out": run.tokens_out},
        "cost_usd": run.cost_usd,
        "latency_ms": run.latency_ms,
        "error": run.error,
        "spans": [
            {
                "span_id": step.id,
                "parent_id": run.id,
                "node_id": step.node_id,
                "node_type": step.node_type,
                "status": step.status,
                "attempt": step.attempt,
                "started_at": step.started_at,
                "finished_at": step.finished_at,
                "duration_ms": step.duration_ms,
                "tokens_in": step.tokens_in,
                "tokens_out": step.tokens_out,
                "cost_usd": step.cost_usd,
                "error": step.error,
                "detail": step.detail,
            }
            for step in sorted(run.steps, key=lambda item: item.seq)
        ],
        "analysis": analyze_run(run, run.steps),
    }


@router.get("/sessions/{session_id}", response_model=SessionState)
async def get_session(session_id: str) -> SessionState:
    messages = await sessions.get_messages(session_id)
    return SessionState(
        session_id=session_id,
        messages=messages,
        ttl_seconds=await sessions.ttl(session_id),
    )


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def clear_session(session_id: str) -> Response:
    await sessions.clear(session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
