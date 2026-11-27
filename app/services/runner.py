from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import RunStatus, StepStatus
from app.core.errors import AppError, ConflictError, InvalidStateError, NotFoundError
from app.db.base import utcnow
from app.db.session import SessionLocal
from app.models.eval import EvalRun
from app.models.run import Run, RunStep
from app.models.workflow import WorkflowVersion
from app.schemas.run import ApprovalRequest, RunCreate
from app.schemas.workflow import WorkflowSpec
from app.services.analysis import classify_error
from app.services.cache import sessions
from app.services.workflow.compiler import compile_workflow
from app.services.workflow.events import event_bus
from app.services.workflow.nodes import NodeRuntime, RunRecorder
from app.services.workflows import get_workflow, resolve_version

logger = logging.getLogger(__name__)
_TERMINAL = {RunStatus.SUCCEEDED.value, RunStatus.FAILED.value, RunStatus.CANCELLED.value}
_UNSET = object()


def _ensure_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _cap_state(value: Any, limit: int = 150_000) -> Any:
    try:
        raw = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return {"_truncated": True}
    if len(raw) <= limit:
        return value
    return {"_truncated": True, "chars": len(raw)}


def _extract_answer(state: dict[str, Any]) -> str:
    answer = state.get("answer")
    if isinstance(answer, str) and answer.strip():
        return answer
    outputs = state.get("node_outputs") or {}
    last = outputs.get(state.get("last_node") or "")
    if isinstance(last, dict) and last.get("text"):
        return str(last["text"])
    if isinstance(last, dict) and last.get("answer"):
        return str(last["answer"])
    for value in reversed(list(outputs.values())):
        if isinstance(value, dict) and value.get("text"):
            return str(value["text"])
        if isinstance(value, dict) and value.get("answer"):
            return str(value["answer"])
    return ""


class RunManager:
    def __init__(self) -> None:
        self._semaphore = asyncio.Semaphore(settings.run_concurrency)
        self._tasks: dict[str, asyncio.Task] = {}
        self.checkpointer = InMemorySaver()

    async def create_run(
        self,
        db: AsyncSession,
        payload: RunCreate,
        *,
        origin: str = "api",
        eval_run_id: str | None = None,
        launch: bool = True,
    ) -> Run:
        if payload.request_id:
            existing = (
                await db.execute(
                    select(Run).where(Run.request_id == payload.request_id).limit(1)
                )
            ).scalars().first()
            if existing:
                return existing
        workflow = await get_workflow(db, payload.workflow_id)
        version = resolve_version(workflow, payload.version)
        run = Run(
            workflow_id=workflow.id,
            workflow_version_id=version.id,
            status=RunStatus.QUEUED.value,
            input=payload.input,
            session_id=payload.session_id,
            request_id=payload.request_id,
            origin=origin,
            eval_run_id=eval_run_id,
            created_at=utcnow(),
        )
        db.add(run)
        await db.commit()
        await db.refresh(run)
        await event_bus.publish(
            run.id,
            "run.queued",
            {
                "workflow_id": workflow.id,
                "workflow_name": workflow.name,
                "version": version.version,
            },
        )
        if launch:
            self.launch(run.id)
        return run

    def launch(
        self,
        run_id: str,
        *,
        resume_decision: dict[str, Any] | object = _UNSET,
        input_patch: dict[str, Any] | None = None,
    ) -> None:
        task = asyncio.create_task(
            self._run(
                run_id,
                resume_decision=None if resume_decision is _UNSET else resume_decision,
                is_resume=resume_decision is not _UNSET,
                input_patch=input_patch,
            )
        )
        self._tasks[run_id] = task

        def _done(finished: asyncio.Task) -> None:
            self._tasks.pop(run_id, None)
            if finished.cancelled():
                return
            exc = finished.exception()
            if exc is not None:
                logger.error("run %s task crashed: %s", run_id, exc, exc_info=exc)

        task.add_done_callback(_done)

    async def _run(
        self,
        run_id: str,
        *,
        resume_decision: dict[str, Any] | None = None,
        is_resume: bool = False,
        input_patch: dict[str, Any] | None = None,
    ) -> None:
        try:
            async with self._semaphore:
                await self._execute(run_id, resume_decision, is_resume, input_patch)
        except asyncio.CancelledError:
            await self._mark_cancelled(run_id)
            raise
        except Exception as exc:  # defensive: _execute handles its own failures
            logger.exception("unhandled run failure for %s", run_id)
            await self._mark_failed(run_id, classify_error(exc))

    async def _load(self, run_id: str) -> tuple[Run, WorkflowSpec]:
        async with SessionLocal() as db:
            run = await db.get(Run, run_id)
            if run is None:
                raise NotFoundError("run", run_id)
            version = await db.get(WorkflowVersion, run.workflow_version_id)
            if version is None:
                raise NotFoundError("workflow version", run.workflow_version_id)
            spec = WorkflowSpec.model_validate(version.spec)
        return run, spec

    async def _execute(
        self,
        run_id: str,
        resume_decision: dict[str, Any] | None,
        is_resume: bool,
        input_patch: dict[str, Any] | None,
    ) -> None:
        run, spec = await self._load(run_id)
        if run.status in _TERMINAL:
            return

        await self._update_run(
            run_id,
            status=RunStatus.RUNNING.value,
            started_at=run.started_at or utcnow(),
            pending=None,
            error=None,
        )
        await event_bus.publish(
            run_id,
            "run.resumed" if is_resume else "run.started",
            {"workflow_id": run.workflow_id, "version_id": run.workflow_version_id},
        )

        history = await sessions.get_messages(run.session_id) if run.session_id else []

        async def emit(event_type: str, data: dict[str, Any]) -> None:
            await event_bus.publish(run_id, event_type, data)

        recorder = RunRecorder(run_id)
        runtime = NodeRuntime(run_id=run_id, recorder=recorder, emit=emit, history=history)
        graph = compile_workflow(spec, runtime, self.checkpointer)
        config = {
            "configurable": {"thread_id": run_id},
            "recursion_limit": spec.recursion_limit,
        }

        try:
            if is_resume:
                if input_patch:
                    await graph.aupdate_state(config, {"input": {**run.input, **input_patch}})
                stream_input: Any = Command(resume=resume_decision)
            else:
                stream_input = {
                    "input": run.input,
                    "vars": {**spec.variables, **(run.input.get("vars") or {})},
                    "node_outputs": {},
                    "last_node": None,
                }

            async with asyncio.timeout(settings.run_timeout_s):
                async for chunk in graph.astream(stream_input, config=config, stream_mode="updates"):
                    if "__interrupt__" in chunk:
                        snapshot = await graph.aget_state(config)
                        interrupts = chunk["__interrupt__"]
                        payloads = [
                            getattr(item, "value", item) for item in interrupts
                        ]
                        await self._mark_waiting(run_id, snapshot.values, payloads)
                        return
            snapshot = await graph.aget_state(config)
            final_state = dict(snapshot.values or {})
            answer = _extract_answer(final_state)
            output = {
                "answer": answer,
                "route": final_state.get("route"),
                "node_outputs": final_state.get("node_outputs") or {},
            }
            await self._finish_success(run_id, run, output, final_state)
        except TimeoutError:
            await self._mark_failed(
                run_id,
                {
                    "code": "run_timeout",
                    "category": "timeout",
                    "message": f"run exceeded {settings.run_timeout_s}s",
                    "hint": "Increase FOUNDRY_RUN_TIMEOUT_S or reduce node latency.",
                    "node_id": None,
                },
            )
        except asyncio.CancelledError:
            await self._mark_cancelled(run_id)
            raise
        except Exception as exc:
            await self._mark_failed(run_id, classify_error(exc, node_id=getattr(exc, "node_id", None)))

    async def _finish_success(
        self, run_id: str, run: Run, output: dict[str, Any], final_state: dict[str, Any]
    ) -> None:
        totals = await self._usage_totals(run_id)
        finished = utcnow()
        fresh = await self._get_run(run_id)
        if fresh is not None:
            run = fresh
        started = _ensure_aware(run.started_at) or finished
        latency = int((finished - started).total_seconds() * 1000)
        await self._update_run(
            run_id,
            status=RunStatus.SUCCEEDED.value,
            output=_cap_state(output),
            state=_cap_state(final_state),
            error=None,
            pending=None,
            finished_at=finished,
            latency_ms=latency,
            tokens_in=totals["tokens_in"],
            tokens_out=totals["tokens_out"],
            cost_usd=totals["cost_usd"],
        )
        await event_bus.publish(
            run_id,
            "run.succeeded",
            {
                "answer": output.get("answer", "")[:2000],
                "latency_ms": latency,
                **totals,
            },
        )
        await event_bus.close(run_id)
        await self._cleanup_checkpoint(run_id)
        if run.session_id:
            question = (
                run.input.get("question")
                or run.input.get("query")
                or run.input.get("message")
                or json.dumps(run.input, ensure_ascii=False)[:1000]
            )
            await sessions.append_messages(
                run.session_id,
                [
                    {"role": "user", "content": str(question)[:4000], "run_id": run_id},
                    {"role": "assistant", "content": output.get("answer", "")[:8000], "run_id": run_id},
                ],
            )

    async def _mark_waiting(
        self, run_id: str, state: dict[str, Any], payloads: list[Any]
    ) -> None:
        node_id = None
        for payload in payloads:
            if isinstance(payload, dict) and payload.get("node_id"):
                node_id = payload["node_id"]
                break
        pending = {
            "type": "approval",
            "node_id": node_id,
            "payload": payloads,
            "since": utcnow().isoformat(),
        }
        await self._update_run(
            run_id,
            status=RunStatus.WAITING_APPROVAL.value,
            state=_cap_state(state),
            pending=_cap_state(pending),
            finished_at=None,
        )
        await event_bus.publish(run_id, "run.waiting_approval", pending)

    async def _mark_failed(self, run_id: str, error: dict[str, Any]) -> None:
        run = await self._get_run(run_id)
        if run is None or run.status in _TERMINAL:
            return
        totals = await self._usage_totals(run_id)
        finished = utcnow()
        started = _ensure_aware(run.started_at) or finished
        await self._update_run(
            run_id,
            status=RunStatus.FAILED.value,
            error=_cap_state(error),
            pending=None,
            finished_at=finished,
            latency_ms=int((finished - started).total_seconds() * 1000),
            tokens_in=totals["tokens_in"],
            tokens_out=totals["tokens_out"],
            cost_usd=totals["cost_usd"],
        )
        await event_bus.publish(run_id, "run.failed", {"error": error})
        await event_bus.close(run_id)
        await self._cleanup_checkpoint(run_id)

    async def _mark_cancelled(self, run_id: str) -> None:
        run = await self._get_run(run_id)
        if run is None or run.status in _TERMINAL:
            return
        totals = await self._usage_totals(run_id)
        finished = utcnow()
        started = _ensure_aware(run.started_at)
        await self._update_run(
            run_id,
            status=RunStatus.CANCELLED.value,
            error={"code": "cancelled", "category": "internal", "message": "run cancelled by user"},
            pending=None,
            finished_at=finished,
            latency_ms=int((finished - started).total_seconds() * 1000) if started else None,
            tokens_in=totals["tokens_in"],
            tokens_out=totals["tokens_out"],
            cost_usd=totals["cost_usd"],
        )
        await event_bus.publish(run_id, "run.cancelled", {})
        await event_bus.close(run_id)
        await self._cleanup_checkpoint(run_id)

    async def _cleanup_checkpoint(self, run_id: str) -> None:
        try:
            await self.checkpointer.adelete_thread(run_id)
        except Exception:
            pass

    async def _usage_totals(self, run_id: str) -> dict[str, Any]:
        async with SessionLocal() as db:
            result = await db.execute(
                select(
                    func.coalesce(func.sum(RunStep.tokens_in), 0),
                    func.coalesce(func.sum(RunStep.tokens_out), 0),
                    func.coalesce(func.sum(RunStep.cost_usd), 0.0),
                ).where(RunStep.run_id == run_id)
            )
            tokens_in, tokens_out, cost = result.one()
        return {
            "tokens_in": int(tokens_in or 0),
            "tokens_out": int(tokens_out or 0),
            "cost_usd": round(float(cost or 0), 6),
        }

    async def _update_run(self, run_id: str, **fields: Any) -> Run | None:
        async with SessionLocal() as db:
            run = await db.get(Run, run_id)
            if run is None:
                return None
            for key, value in fields.items():
                setattr(run, key, value)
            await db.commit()
            await db.refresh(run)
            return run

    async def _get_run(self, run_id: str) -> Run | None:
        async with SessionLocal() as db:
            return await db.get(Run, run_id)

    async def cancel(self, run_id: str) -> Run:
        run = await self._get_run(run_id)
        if run is None:
            raise NotFoundError("run", run_id)
        if run.status in _TERMINAL:
            raise ConflictError(f"run is already {run.status}")
        task = self._tasks.get(run_id)
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.gather(task, return_exceptions=True), timeout=5
                )
            except TimeoutError:
                pass
        else:
            await self._mark_cancelled(run_id)
        refreshed = await self._get_run(run_id)
        return refreshed or run

    async def resume(self, run_id: str, payload: ApprovalRequest) -> Run:
        run, spec = await self._load(run_id)
        if run.status != RunStatus.WAITING_APPROVAL.value:
            raise InvalidStateError(f"run is '{run.status}', expected waiting_approval")
        config = {"configurable": {"thread_id": run_id}}
        checkpoint = await self.checkpointer.aget_tuple(config)
        if checkpoint is None:
            raise ConflictError(
                "LangGraph checkpoint is not available (the API process may have restarted); "
                "start a new run instead"
            )
        await self._update_run(run_id, status=RunStatus.QUEUED.value, pending=None)
        decision = {"approved": payload.approved, "note": payload.note}
        self.launch(run_id, resume_decision=decision, input_patch=payload.input_patch or None)
        refreshed = await self._get_run(run_id)
        return refreshed or run

    async def wait_for_terminal(self, run_id: str, timeout_s: float = 120.0) -> Run:
        deadline = asyncio.get_running_loop().time() + timeout_s
        while True:
            run = await self._get_run(run_id)
            if run is None:
                raise NotFoundError("run", run_id)
            if run.status in _TERMINAL:
                return run
            if asyncio.get_running_loop().time() > deadline:
                raise AppError("waiting for run timed out", code="run_wait_timeout", status_code=504)
            await asyncio.sleep(0.15)

    async def recover_orphans(self) -> int:
        async with SessionLocal() as db:
            result = await db.execute(
                select(Run).where(Run.status.in_([RunStatus.QUEUED.value, RunStatus.RUNNING.value, RunStatus.WAITING_APPROVAL.value]))
            )
            orphans = list(result.scalars().all())
            for run in orphans:
                run.status = RunStatus.FAILED.value
                run.error = {
                    "code": "interrupted",
                    "category": "internal",
                    "message": "server restarted while the run was active; LangGraph checkpoint was in memory",
                    "hint": "Start a new run. Configure a persistent checkpointer for crash-safe resume.",
                }
                run.pending = None
                run.finished_at = utcnow()
            await db.execute(
                update(RunStep)
                .where(RunStep.status.in_([StepStatus.RUNNING.value, StepStatus.WAITING_APPROVAL.value]))
                .values(status=StepStatus.FAILED.value)
            )
            await db.execute(
                update(EvalRun)
                .where(EvalRun.status == "running")
                .values(
                    status="failed",
                    finished_at=utcnow(),
                    error={
                        "code": "interrupted",
                        "message": "server restarted while the eval run was active",
                    },
                )
            )
            await db.commit()
        if orphans:
            logger.warning("marked %d orphaned run(s) as failed after restart", len(orphans))
        return len(orphans)


run_manager = RunManager()
