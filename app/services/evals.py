from __future__ import annotations

import asyncio
import json
import logging
import re
import statistics
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.constants import EvalRunStatus, RunStatus
from app.core.errors import AppError, ConflictError, NotFoundError, ValidationError
from app.db.base import utcnow
from app.db.session import SessionLocal
from app.models.eval import EvalCase, EvalDataset, EvalResult, EvalRun
from app.models.run import Run
from app.schemas.eval import (
    CaseComparison,
    CaseCreate,
    CasesBulkCreate,
    DatasetCreate,
    EvalCompare,
    EvalRunCreate,
    MetricConfig,
)
from app.schemas.run import RunCreate
from app.services.llm.gateway import gateway
from app.services.runner import run_manager
from app.services.workflows import get_workflow, resolve_version

logger = logging.getLogger(__name__)
_background_tasks: set[asyncio.Task] = set()


def _lookup(data: Any, path: str) -> Any:
    current = data
    for part in path.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
        if current is None:
            return None
    return current


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _output_text(run: Run, target: str | None = None) -> str:
    output = run.output or {}
    if target:
        value = _lookup(output, target)
        if value is not None:
            return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    answer = output.get("answer")
    return answer if isinstance(answer, str) else json.dumps(output, ensure_ascii=False)


async def create_dataset(db: AsyncSession, payload: DatasetCreate) -> EvalDataset:
    existing = (
        await db.execute(select(EvalDataset).where(EvalDataset.name == payload.name))
    ).scalar_one_or_none()
    if existing:
        raise ConflictError(f"dataset '{payload.name}' already exists")
    dataset = EvalDataset(name=payload.name, description=payload.description)
    db.add(dataset)
    await db.commit()
    await db.refresh(dataset)
    return dataset


async def get_dataset(db: AsyncSession, dataset_id: str) -> EvalDataset:
    result = await db.execute(
        select(EvalDataset)
        .options(selectinload(EvalDataset.cases))
        .where((EvalDataset.id == dataset_id) | (EvalDataset.name == dataset_id))
        .execution_options(populate_existing=True)
    )
    dataset = result.scalar_one_or_none()
    if dataset is None:
        raise NotFoundError("dataset", dataset_id)
    return dataset


async def add_cases(db: AsyncSession, dataset: EvalDataset, payload: CasesBulkCreate) -> list[EvalCase]:
    existing_cases = list(
        (
            await db.execute(select(EvalCase).where(EvalCase.dataset_id == dataset.id))
        ).scalars().all()
    )
    existing_keys = {case.case_key for case in existing_cases}
    start = max((case.position for case in existing_cases), default=-1) + 1
    created: list[EvalCase] = []
    for index, case in enumerate(payload.cases):
        key = case.case_key or f"case-{start + index + 1}"
        if key in existing_keys:
            raise ConflictError(f"case key '{key}' already exists in dataset")
        existing_keys.add(key)
        item = EvalCase(
            dataset_id=dataset.id,
            case_key=key,
            position=start + index,
            input=case.input,
            expected=case.expected,
            meta=case.meta,
        )
        db.add(item)
        created.append(item)
    await db.commit()
    for item in created:
        await db.refresh(item)
    return created


async def list_datasets(db: AsyncSession) -> list[EvalDataset]:
    result = await db.execute(select(EvalDataset).order_by(EvalDataset.created_at.desc()))
    return list(result.scalars().all())


async def create_eval_run(db: AsyncSession, payload: EvalRunCreate) -> EvalRun:
    dataset = await get_dataset(db, payload.dataset_id)
    workflow = await get_workflow(db, payload.workflow_id)
    version = resolve_version(workflow, payload.version)
    case_count = int(
        (
            await db.execute(
                select(func.count()).select_from(EvalCase).where(EvalCase.dataset_id == dataset.id)
            )
        ).scalar_one()
        or 0
    )
    if not case_count:
        raise ValidationError("dataset has no cases")
    metrics = payload.metrics or [MetricConfig(name="contains", threshold=0.5)]
    eval_run = EvalRun(
        dataset_id=dataset.id,
        workflow_id=workflow.id,
        workflow_version_id=version.id,
        status=EvalRunStatus.RUNNING.value,
        config={
            "metrics": [metric.model_dump() for metric in metrics],
            "judge_model": payload.judge_model,
            "max_cases": payload.max_cases,
            "workflow_version": version.version,
        },
        started_at=utcnow(),
    )
    db.add(eval_run)
    await db.commit()
    await db.refresh(eval_run)
    task = asyncio.create_task(_execute_eval(eval_run.id))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return eval_run


async def _execute_eval(eval_run_id: str) -> None:
    async with SessionLocal() as db:
        eval_run = await db.get(EvalRun, eval_run_id)
        if eval_run is None:
            return
        cases = list(
            (
                await db.execute(
                    select(EvalCase)
                    .where(EvalCase.dataset_id == eval_run.dataset_id)
                    .order_by(EvalCase.position)
                )
            ).scalars().all()
        )
        config = eval_run.config or {}
        metrics = [MetricConfig.model_validate(item) for item in config.get("metrics", [])]
        judge_model = config.get("judge_model")
        max_cases = config.get("max_cases")
        workflow_id = eval_run.workflow_id
        version = config.get("workflow_version")
    if max_cases:
        cases = cases[:max_cases]

    semaphore = asyncio.Semaphore(2)

    async def one(case: EvalCase) -> None:
        async with semaphore:
            await _evaluate_case(
                eval_run_id, workflow_id, version, case, metrics, judge_model
            )

    try:
        await asyncio.gather(*(one(case) for case in cases))
        async with SessionLocal() as db:
            eval_run = await db.get(EvalRun, eval_run_id)
            if eval_run is None:
                return
            results = (
                await db.execute(select(EvalResult).where(EvalResult.eval_run_id == eval_run_id))
            ).scalars().all()
            eval_run.metrics = _aggregate(results, metrics)
            eval_run.status = EvalRunStatus.SUCCEEDED.value
            eval_run.finished_at = utcnow()
            await db.commit()
    except Exception as exc:
        logger.exception("eval run %s failed", eval_run_id)
        async with SessionLocal() as db:
            eval_run = await db.get(EvalRun, eval_run_id)
            if eval_run is not None:
                eval_run.status = EvalRunStatus.FAILED.value
                eval_run.error = {"code": "eval_error", "message": str(exc)[:1000]}
                eval_run.finished_at = utcnow()
                await db.commit()


async def _evaluate_case(
    eval_run_id: str,
    workflow_id: str,
    version: int | None,
    case: EvalCase,
    metrics: list[MetricConfig],
    judge_model: dict[str, Any] | None,
) -> None:
    run: Run | None = None
    error: dict[str, Any] | None = None
    try:
        async with SessionLocal() as db:
            run = await run_manager.create_run(
                db,
                RunCreate(workflow_id=workflow_id, version=version, input=case.input),
                origin="eval",
                eval_run_id=eval_run_id,
            )
        run = await run_manager.wait_for_terminal(run.id, timeout_s=300)
        if run.status != RunStatus.SUCCEEDED.value:
            error = run.error or {"code": "run_failed", "message": f"run ended {run.status}"}
    except Exception as exc:
        error = {"code": "eval_case_error", "message": str(exc)[:500]}

    scores: dict[str, Any] = {}
    if run is not None and error is None:
        for metric in metrics:
            scores[metric.name] = await _score_metric(metric, case, run, judge_model)
    elif run is not None:
        for metric in metrics:
            scores[metric.name] = {"score": 0.0, "threshold": metric.threshold, "detail": "run failed"}

    scored = [item for name, item in scores.items() if name != "latency"]
    overall = (
        sum(item["score"] for item in scored) / len(scored) if scored else (0.0 if error else 1.0)
    )
    passed = (
        error is None
        and run is not None
        and all(item["score"] >= item["threshold"] for item in scores.values())
    )
    async with SessionLocal() as db:
        db.add(
            EvalResult(
                eval_run_id=eval_run_id,
                case_id=case.id,
                run_id=run.id if run else None,
                case_key=case.case_key,
                output={"answer": (run.output or {}).get("answer") if run else None},
                scores={**scores, "overall": {"score": round(overall, 4)}},
                passed=passed,
                latency_ms=run.latency_ms if run else None,
                cost_usd=run.cost_usd if run else 0.0,
                error=error,
            )
        )
        await db.commit()


async def _score_metric(
    metric: MetricConfig,
    case: EvalCase,
    run: Run,
    judge_model: dict[str, Any] | None,
) -> dict[str, Any]:
    expected = case.expected or {}
    field = metric.field or "answer"
    reference = expected.get(field)
    output_text = _output_text(run, metric.target)
    detail: dict[str, Any] = {}

    if metric.name == "latency":
        latency = run.latency_ms or 0
        score = 1.0 if latency <= metric.max_ms else max(0.0, 1.0 - (latency - metric.max_ms) / metric.max_ms)
        return {
            "score": round(score, 4),
            "threshold": metric.threshold,
            "detail": {"latency_ms": latency, "max_ms": metric.max_ms},
        }

    if metric.name == "exact_match":
        score = 1.0 if reference is not None and _normalize(str(reference)) == _normalize(output_text) else 0.0
        detail = {"reference": reference}
    elif metric.name == "contains":
        if isinstance(reference, list):
            needles = [str(item) for item in reference]
        elif reference is not None:
            needles = [str(reference)]
        else:
            needles = [str(item) for item in expected.get("contains", [])]
        matched = [needle for needle in needles if _normalize(needle) in _normalize(output_text)]
        score = len(matched) / len(needles) if needles else 0.0
        detail = {"matched": matched, "needles": needles}
    elif metric.name == "regex":
        pattern = metric.target or (str(reference) if reference is not None else expected.get("regex", ""))
        try:
            score = 1.0 if pattern and re.search(str(pattern), output_text) else 0.0
        except re.error as exc:
            score = 0.0
            detail["regex_error"] = str(exc)
        detail["pattern"] = pattern
    elif metric.name == "json_field":
        try:
            parsed = json.loads(output_text)
            actual = _lookup(parsed, metric.target or ".")
            score = 1.0 if actual == reference else 0.0
            detail = {"actual": actual, "reference": reference}
        except (json.JSONDecodeError, TypeError):
            score = 0.0
            detail = {"error": "output is not valid JSON"}
    elif metric.name == "llm_judge":
        question = case.input.get("question") or json.dumps(case.input, ensure_ascii=False)
        rubric = expected.get("rubric", "The answer should be correct, grounded and concise.")
        try:
            verdict = await gateway.judge_json(
                "You are an evaluator. Compare the candidate answer with the reference answer. "
                'Return JSON only: {"score": <number between 0 and 1>, "reason": "<short reason>"}.',
                (
                    f"Question:\n{question}\n\nCandidate answer:\n{output_text}\n\n"
                    f"Reference answer:\n{reference or '(none)'}\n\nRubric:\n{rubric}"
                ),
                judge_model,
            )
            raw_score = float(verdict.get("score", 0))
            if raw_score > 1:
                raw_score = min(1.0, raw_score / 10)
            score = max(0.0, min(1.0, raw_score))
            detail = {"reason": verdict.get("reason", ""), "judge_score": raw_score}
        except Exception as exc:
            score = 0.0
            detail = {"error": str(exc)[:500]}
    else:
        raise ValidationError(f"unknown metric '{metric.name}'")

    return {"score": round(score, 4), "threshold": metric.threshold, "detail": detail}


def _aggregate(results: list[EvalResult], metrics: list[MetricConfig]) -> dict[str, Any]:
    if not results:
        return {"overall": {"cases": 0, "pass_rate": 0.0, "mean_score": 0.0}}
    metric_names = [metric.name for metric in metrics]
    metric_summary: dict[str, Any] = {}
    for name in metric_names:
        scores = [item.scores.get(name, {}).get("score", 0.0) for item in results]
        thresholds = [item.scores.get(name, {}).get("threshold", 0.5) for item in results]
        metric_summary[name] = {
            "mean": round(statistics.fmean(scores), 4) if scores else 0.0,
            "min": round(min(scores), 4) if scores else 0.0,
            "max": round(max(scores), 4) if scores else 0.0,
            "pass_rate": round(
                sum(1 for score, threshold in zip(scores, thresholds) if score >= threshold) / len(scores), 4
            )
            if scores
            else 0.0,
        }
    overall_scores = [item.scores.get("overall", {}).get("score", 0.0) for item in results]
    latencies = [item.latency_ms for item in results if item.latency_ms is not None]
    latencies.sort()
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else None
    return {
        "overall": {
            "cases": len(results),
            "passed": sum(1 for item in results if item.passed),
            "pass_rate": round(sum(1 for item in results if item.passed) / len(results), 4),
            "mean_score": round(statistics.fmean(overall_scores), 4),
            "errors": sum(1 for item in results if item.error),
        },
        "metrics": metric_summary,
        "latency_ms": {
            "avg": int(statistics.fmean(latencies)) if latencies else None,
            "p95": p95,
        },
        "cost_usd": round(sum(item.cost_usd or 0 for item in results), 6),
    }


async def get_eval_run(db: AsyncSession, eval_run_id: str) -> EvalRun:
    eval_run = await db.get(EvalRun, eval_run_id)
    if eval_run is None:
        raise NotFoundError("eval run", eval_run_id)
    return eval_run


async def list_eval_runs(db: AsyncSession, workflow_id: str | None = None) -> list[EvalRun]:
    stmt = select(EvalRun).order_by(EvalRun.created_at.desc())
    if workflow_id:
        stmt = stmt.where(EvalRun.workflow_id == workflow_id)
    return list((await db.execute(stmt)).scalars().all())


async def compare_eval_runs(db: AsyncSession, base_id: str, candidate_id: str) -> EvalCompare:
    base = await get_eval_run(db, base_id)
    candidate = await get_eval_run(db, candidate_id)
    if base.status != EvalRunStatus.SUCCEEDED.value or candidate.status != EvalRunStatus.SUCCEEDED.value:
        raise AppError("both eval runs must be finished", code="eval_not_finished", status_code=409)
    base_results = {item.case_key: item for item in base.results}
    candidate_results = {item.case_key: item for item in candidate.results}

    def overall_score(result: EvalResult | None) -> float | None:
        if result is None:
            return None
        value = (result.scores or {}).get("overall", {}).get("score")
        return float(value) if value is not None else None

    cases: list[CaseComparison] = []
    wins = losses = ties = 0
    for key in sorted(set(base_results) | set(candidate_results)):
        base_score = overall_score(base_results.get(key))
        candidate_score = overall_score(candidate_results.get(key))
        if base_score is None or candidate_score is None:
            verdict = "unknown"
        elif candidate_score > base_score + 0.001:
            verdict = "win"
            wins += 1
        elif candidate_score < base_score - 0.001:
            verdict = "loss"
            losses += 1
        else:
            verdict = "tie"
            ties += 1
        cases.append(
            CaseComparison(
                case_key=key,
                base_score=base_score,
                candidate_score=candidate_score,
                verdict=verdict,
            )
        )
    metric_deltas: dict[str, float] = {}
    base_metrics = base.metrics or {}
    candidate_metrics = candidate.metrics or {}
    for name, values in (candidate_metrics.get("metrics") or {}).items():
        base_mean = ((base_metrics.get("metrics") or {}).get(name) or {}).get("mean", 0.0)
        metric_deltas[name] = round(values.get("mean", 0.0) - base_mean, 4)
    base_overall = (base_metrics.get("overall") or {}).get("mean_score", 0.0)
    candidate_overall = (candidate_metrics.get("overall") or {}).get("mean_score", 0.0)
    metric_deltas["overall"] = round(candidate_overall - base_overall, 4)
    return EvalCompare(
        base_eval_run_id=base_id,
        candidate_eval_run_id=candidate_id,
        metric_deltas=metric_deltas,
        wins=wins,
        losses=losses,
        ties=ties,
        cases=cases,
    )
