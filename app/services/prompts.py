from __future__ import annotations

import difflib
from collections.abc import Iterable
from typing import Any

from jinja2 import ChainableUndefined, StrictUndefined, TemplateError, meta
from jinja2.sandbox import SandboxedEnvironment
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import ConflictError, NotFoundError, ValidationError
from app.models.prompt import Prompt, PromptVersion
from app.schemas.prompt import PromptCreate, PromptDiffResponse, PromptVersionCreate

_strict_env = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False, trim_blocks=False)
_lenient_env = SandboxedEnvironment(undefined=ChainableUndefined, autoescape=False, trim_blocks=False)


def extract_variables(template: str) -> list[str]:
    try:
        parsed = _strict_env.parse(template)
    except TemplateError as exc:
        raise ValidationError(f"invalid template: {exc}") from exc
    return sorted(meta.find_undeclared_variables(parsed))


def render_template(template: str, variables: dict[str, Any], *, strict: bool = True) -> str:
    env = _strict_env if strict else _lenient_env
    try:
        compiled = env.from_string(template)
        return compiled.render(**variables)
    except TemplateError as exc:
        raise ValidationError(
            f"template rendering failed: {exc}",
            details={"missing": _missing_variables(template, variables)},
        ) from exc


def _missing_variables(template: str, variables: dict[str, Any]) -> list[str]:
    return [name for name in extract_variables(template) if name not in variables]


def resolve_version(prompt: Prompt, version: int | None = None, label: str | None = None) -> PromptVersion:
    candidates: Iterable[PromptVersion] = prompt.versions
    if version is not None:
        for item in candidates:
            if item.version == version:
                return item
        raise NotFoundError("prompt version", str(version))
    if label:
        for item in candidates:
            if label in (item.labels or []):
                return item
        raise NotFoundError("prompt label", label)
    for item in candidates:
        if item.id == prompt.active_version_id:
            return item
    if prompt.versions:
        return prompt.versions[-1]
    raise NotFoundError("prompt version", prompt.id)


async def get_prompt(db: AsyncSession, identifier: str) -> Prompt:
    result = await db.execute(
        select(Prompt)
        .options(selectinload(Prompt.versions))
        .where((Prompt.id == identifier) | (Prompt.name == identifier))
        .execution_options(populate_existing=True)
    )
    prompt = result.scalar_one_or_none()
    if prompt is None:
        raise NotFoundError("prompt", identifier)
    return prompt


async def create_prompt(db: AsyncSession, payload: PromptCreate) -> Prompt:
    existing = await db.execute(select(Prompt).where(Prompt.name == payload.name))
    if existing.scalar_one_or_none():
        raise ConflictError(f"prompt '{payload.name}' already exists")
    prompt = Prompt(name=payload.name, description=payload.description, tags=payload.tags)
    db.add(prompt)
    await db.flush()
    labels = [label for label in payload.labels if label != "production"] + ["production"]
    version = PromptVersion(
        prompt_id=prompt.id,
        version=1,
        template=payload.template,
        variables=payload.variables or extract_variables(payload.template),
        model_defaults=payload.model_defaults,
        labels=labels,
        changelog=payload.changelog,
    )
    db.add(version)
    await db.flush()
    prompt.active_version_id = version.id
    await db.commit()
    await db.refresh(prompt, ["versions"])
    return prompt


async def add_version(db: AsyncSession, prompt: Prompt, payload: PromptVersionCreate) -> PromptVersion:
    next_version = max((v.version for v in prompt.versions), default=0) + 1
    labels = list(dict.fromkeys(payload.labels))
    if payload.activate:
        labels = [label for label in labels if label != "production"] + ["production"]
        for existing in prompt.versions:
            existing.labels = [label for label in (existing.labels or []) if label != "production"]
    version = PromptVersion(
        prompt_id=prompt.id,
        version=next_version,
        template=payload.template,
        variables=extract_variables(payload.template),
        model_defaults=payload.model_defaults,
        labels=labels,
        changelog=payload.changelog,
    )
    db.add(version)
    await db.flush()
    if payload.activate:
        prompt.active_version_id = version.id
    await db.commit()
    await db.refresh(version)
    await db.refresh(prompt, ["versions"])
    return version


async def activate_version(db: AsyncSession, prompt: Prompt, version: int) -> PromptVersion:
    target = resolve_version(prompt, version=version)
    for item in prompt.versions:
        labels = [label for label in (item.labels or []) if label != "production"]
        if item.id == target.id:
            labels.append("production")
        item.labels = labels
    prompt.active_version_id = target.id
    await db.commit()
    await db.refresh(target)
    return target


async def render_prompt(
    db: AsyncSession,
    prompt: Prompt,
    variables: dict[str, Any],
    *,
    version: int | None = None,
    label: str | None = None,
    strict: bool = True,
) -> tuple[str, PromptVersion, list[str]]:
    version_obj = resolve_version(prompt, version, label)
    missing = _missing_variables(version_obj.template, variables)
    if strict and missing:
        raise ValidationError(
            "missing prompt variables",
            details={"missing": missing, "version": version_obj.version},
        )
    text = render_template(version_obj.template, variables, strict=strict)
    return text, version_obj, missing


def diff_versions(from_version: PromptVersion, to_version: PromptVersion) -> PromptDiffResponse:
    diff = "\n".join(
        difflib.unified_diff(
            from_version.template.splitlines(),
            to_version.template.splitlines(),
            fromfile=f"v{from_version.version}",
            tofile=f"v{to_version.version}",
            lineterm="",
        )
    )
    return PromptDiffResponse(
        from_version=from_version.version,
        to_version=to_version.version,
        template_diff=diff,
        variables_added=sorted(set(to_version.variables) - set(from_version.variables)),
        variables_removed=sorted(set(from_version.variables) - set(to_version.variables)),
        model_defaults_changed=from_version.model_defaults != to_version.model_defaults,
    )
