from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import func, select

from app.api.deps import DB
from app.core.constants import RunStatus
from app.models.eval import EvalRun
from app.models.knowledge import Document
from app.models.prompt import Prompt
from app.models.run import Run
from app.models.tool import Tool
from app.models.workflow import Workflow
from app.schemas.run import RunSummary

router = APIRouter(tags=["system"])


async def _count(db, model) -> int:
    return int((await db.execute(select(func.count()).select_from(model))).scalar_one() or 0)


@router.get("/stats")
async def stats(db: DB) -> dict:
    total_runs = await _count(db, Run)
    succeeded = int(
        (
            await db.execute(
                select(func.count()).select_from(Run).where(Run.status == RunStatus.SUCCEEDED.value)
            )
        ).scalar_one()
        or 0
    )
    failed = int(
        (
            await db.execute(
                select(func.count()).select_from(Run).where(Run.status == RunStatus.FAILED.value)
            )
        ).scalar_one()
        or 0
    )
    active = int(
        (
            await db.execute(
                select(func.count())
                .select_from(Run)
                .where(
                    Run.status.in_(
                        [
                            RunStatus.QUEUED.value,
                            RunStatus.RUNNING.value,
                            RunStatus.WAITING_APPROVAL.value,
                        ]
                    )
                )
            )
        ).scalar_one()
        or 0
    )
    latency = (
        await db.execute(select(func.avg(Run.latency_ms)).where(Run.latency_ms.is_not(None)))
    ).scalar_one()
    tokens = (
        await db.execute(select(func.coalesce(func.sum(Run.tokens_in + Run.tokens_out), 0)))
    ).scalar_one()
    cost = (await db.execute(select(func.coalesce(func.sum(Run.cost_usd), 0.0)))).scalar_one()
    recent = (
        await db.execute(select(Run).order_by(Run.created_at.desc()).limit(6))
    ).scalars().all()
    return {
        "counts": {
            "runs": total_runs,
            "succeeded": succeeded,
            "failed": failed,
            "active": active,
            "workflows": await _count(db, Workflow),
            "prompts": await _count(db, Prompt),
            "documents": await _count(db, Document),
            "tools": await _count(db, Tool),
            "eval_runs": await _count(db, EvalRun),
        },
        "success_rate": round(succeeded / total_runs, 4) if total_runs else None,
        "avg_latency_ms": int(latency) if latency is not None else None,
        "total_tokens": int(tokens or 0),
        "total_cost_usd": round(float(cost or 0), 6),
        "recent_runs": [RunSummary.model_validate(run).model_dump(mode="json") for run in recent],
    }
