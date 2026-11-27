from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, IdMixin, TimestampMixin
from app.db.types import UTCDateTime


class EvalDataset(Base, IdMixin, TimestampMixin):
    __tablename__ = "eval_datasets"

    name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")

    cases: Mapped[list[EvalCase]] = relationship(
        back_populates="dataset",
        cascade="all, delete-orphan",
        order_by="EvalCase.position",
        lazy="selectin",
    )


class EvalCase(Base, IdMixin, TimestampMixin):
    __tablename__ = "eval_cases"
    __table_args__ = (UniqueConstraint("dataset_id", "case_key", name="uq_eval_case_key"),)

    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("eval_datasets.id", ondelete="CASCADE"), index=True
    )
    case_key: Mapped[str] = mapped_column(String(80))
    position: Mapped[int] = mapped_column(Integer, default=0)
    input: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    expected: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    dataset: Mapped[EvalDataset] = relationship(back_populates="cases")


class EvalRun(Base, IdMixin, TimestampMixin):
    __tablename__ = "eval_runs"

    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("eval_datasets.id", ondelete="CASCADE"), index=True
    )
    workflow_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workflows.id", ondelete="CASCADE"), index=True
    )
    workflow_version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("workflow_versions.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(20), default="running", index=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    results: Mapped[list[EvalResult]] = relationship(
        back_populates="eval_run",
        cascade="all, delete-orphan",
        order_by="EvalResult.created_at",
        lazy="selectin",
    )


class EvalResult(Base, IdMixin, TimestampMixin):
    __tablename__ = "eval_results"

    eval_run_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("eval_runs.id", ondelete="CASCADE"), index=True
    )
    case_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("eval_cases.id", ondelete="CASCADE"), index=True
    )
    run_id: Mapped[str | None] = mapped_column(String(36))
    case_key: Mapped[str] = mapped_column(String(80), default="")
    output: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    scores: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    passed: Mapped[bool] = mapped_column(default=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    eval_run: Mapped[EvalRun] = relationship(back_populates="results")
