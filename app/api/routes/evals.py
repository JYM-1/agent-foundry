from __future__ import annotations

from fastapi import APIRouter, Query, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deps import DB
from app.models.eval import EvalDataset, EvalRun
from app.schemas.eval import (
    CasesBulkCreate,
    CaseOut,
    DatasetCreate,
    DatasetOut,
    EvalCompare,
    EvalRunCreate,
    EvalRunDetail,
    EvalRunOut,
    EvalResultOut,
)
from app.services import evals as eval_service

router = APIRouter(prefix="/evals", tags=["evals"])


@router.get("/datasets", response_model=list[DatasetOut])
async def list_datasets(db: DB) -> list[EvalDataset]:
    return await eval_service.list_datasets(db)


@router.post("/datasets", response_model=DatasetOut, status_code=status.HTTP_201_CREATED)
async def create_dataset(payload: DatasetCreate, db: DB) -> EvalDataset:
    dataset = await eval_service.create_dataset(db, payload)
    return await eval_service.get_dataset(db, dataset.id)


@router.get("/datasets/{dataset_id}", response_model=DatasetOut)
async def get_dataset(dataset_id: str, db: DB) -> EvalDataset:
    return await eval_service.get_dataset(db, dataset_id)


@router.post(
    "/datasets/{dataset_id}/cases",
    response_model=list[CaseOut],
    status_code=status.HTTP_201_CREATED,
)
async def add_cases(dataset_id: str, payload: CasesBulkCreate, db: DB) -> list:
    dataset = await eval_service.get_dataset(db, dataset_id)
    return await eval_service.add_cases(db, dataset, payload)


@router.post("/runs", response_model=EvalRunOut, status_code=status.HTTP_202_ACCEPTED)
async def create_eval_run(payload: EvalRunCreate, db: DB) -> EvalRun:
    return await eval_service.create_eval_run(db, payload)


@router.get("/runs", response_model=list[EvalRunOut])
async def list_eval_runs(
    db: DB, workflow_id: str | None = None, limit: int = Query(default=50, ge=1, le=200)
) -> list[EvalRun]:
    runs = await eval_service.list_eval_runs(db, workflow_id)
    return runs[:limit]


@router.get("/runs/{eval_run_id}", response_model=EvalRunDetail)
async def get_eval_run(eval_run_id: str, db: DB) -> EvalRunDetail:
    result = await db.execute(
        select(EvalRun).options(selectinload(EvalRun.results)).where(EvalRun.id == eval_run_id)
    )
    eval_run = result.scalar_one_or_none()
    if eval_run is None:
        from app.core.errors import NotFoundError

        raise NotFoundError("eval run", eval_run_id)
    detail = EvalRunDetail.model_validate(eval_run)
    detail.results = [EvalResultOut.model_validate(item) for item in eval_run.results]
    return detail


@router.get("/compare", response_model=EvalCompare)
async def compare(
    db: DB,
    base_id: str = Query(...),
    candidate_id: str = Query(...),
) -> EvalCompare:
    return await eval_service.compare_eval_runs(db, base_id, candidate_id)
