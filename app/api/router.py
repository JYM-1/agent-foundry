from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.routes import evals, knowledge, prompts, runs, system, tools, workflows
from app.core.security import require_api_key

api_router = APIRouter(dependencies=[Depends(require_api_key)])
api_router.include_router(system.router)
api_router.include_router(prompts.router)
api_router.include_router(knowledge.router)
api_router.include_router(tools.router)
api_router.include_router(workflows.router)
api_router.include_router(runs.router)
api_router.include_router(evals.router)
