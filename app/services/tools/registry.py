from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import socket
import time
from typing import Any
from urllib.parse import urlparse

import httpx
import jsonschema
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import ToolKind
from app.core.errors import AppError, NotFoundError, ValidationError
from app.models.tool import Tool
from app.services.prompts import render_template
from app.services.tools.builtins import BUILTIN_TOOLS

logger = logging.getLogger(__name__)

_ENV_RE = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _expand_env(value: str) -> str:
    return _ENV_RE.sub(lambda match: os.environ.get(match.group(1), ""), value)


def _is_private_host(host: str) -> bool:
    try:
        addresses = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return True
    for info in addresses:
        address = info[4][0]
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            return True
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return True
    return False


def _host_allowed(host: str) -> bool:
    allowed = settings.allowed_hosts
    if not allowed:
        return False
    host = host.lower()
    for entry in allowed:
        if host == entry or host.endswith("." + entry):
            return True
    return False


def validate_http_config(config: dict[str, Any]) -> dict[str, Any]:
    method = str(config.get("method", "GET")).upper()
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        raise ValidationError(f"unsupported HTTP method '{method}'")
    url = str(config.get("url", ""))
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValidationError("http tool requires an absolute http(s) url")
    if not _host_allowed(parsed.hostname or ""):
        raise ValidationError(
            f"host '{parsed.hostname}' is not in FOUNDRY_TOOL_HTTP_ALLOWED_HOSTS",
            details={"allowed_hosts": settings.allowed_hosts},
        )
    return config


class ToolRegistry:
    async def seed_builtins(self, db: AsyncSession) -> None:
        existing = {
            tool.name: tool for tool in (await db.execute(select(Tool))).scalars().all()
        }
        for name, spec in BUILTIN_TOOLS.items():
            if name in existing:
                tool = existing[name]
                if tool.kind == ToolKind.BUILTIN.value:
                    tool.description = spec["description"]
                    tool.input_schema = spec["input_schema"]
                continue
            db.add(
                Tool(
                    name=name,
                    description=spec["description"],
                    kind=ToolKind.BUILTIN.value,
                    input_schema=spec["input_schema"],
                    config={},
                    enabled=True,
                    risk="low",
                )
            )
        await db.commit()

    async def get_tool(self, db: AsyncSession, name: str) -> Tool:
        tool = (await db.execute(select(Tool).where(Tool.name == name))).scalar_one_or_none()
        if tool is None:
            raise NotFoundError("tool", name)
        return tool

    async def list_enabled(self, db: AsyncSession, names: list[str]) -> list[Tool]:
        if not names:
            return []
        result = await db.execute(select(Tool).where(Tool.name.in_(names), Tool.enabled.is_(True)))
        tools = list(result.scalars().all())
        missing = set(names) - {tool.name for tool in tools}
        if missing:
            raise ValidationError(f"unknown or disabled tools: {', '.join(sorted(missing))}")
        return tools

    @staticmethod
    def llm_schema(tool: Tool) -> dict[str, Any]:
        return {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.input_schema or {"type": "object", "properties": {}},
        }

    async def execute(
        self,
        db: AsyncSession,
        name: str,
        arguments: dict[str, Any],
        *,
        timeout_s: float | None = None,
    ) -> Any:
        tool = await self.get_tool(db, name)
        if not tool.enabled:
            raise AppError(f"tool '{name}' is disabled", code="tool_disabled", status_code=409)
        schema = tool.input_schema or {"type": "object", "properties": {}}
        try:
            jsonschema.validate(instance=arguments, schema=schema)
        except jsonschema.ValidationError as exc:
            raise ValidationError(
                f"invalid arguments for tool '{name}': {exc.message}",
                details={"path": list(exc.absolute_path)},
            ) from exc

        timeout = timeout_s or tool.timeout_s or settings.tool_default_timeout_s
        try:
            return await asyncio.wait_for(self._dispatch(tool, arguments), timeout=timeout)
        except TimeoutError as exc:
            raise AppError(
                f"tool '{name}' timed out after {timeout}s",
                code="tool_timeout",
                status_code=504,
                details={"tool": name},
            ) from exc

    async def _dispatch(self, tool: Tool, arguments: dict[str, Any]) -> Any:
        if tool.kind == ToolKind.BUILTIN.value:
            spec = BUILTIN_TOOLS.get(tool.name)
            if spec is None:
                raise AppError(f"builtin tool '{tool.name}' is not registered", code="tool_error", status_code=500)
            handler = spec["handler"]
            result = handler(**arguments)
            return await result if asyncio.iscoroutine(result) else result
        if tool.kind == ToolKind.HTTP.value:
            return await self._call_http(tool, arguments)
        raise AppError(f"unsupported tool kind '{tool.kind}'", code="tool_error", status_code=500)

    async def _call_http(self, tool: Tool, arguments: dict[str, Any]) -> Any:
        config = validate_http_config(tool.config or {})
        method = str(config.get("method", "GET")).upper()
        url = render_template(str(config["url"]), arguments, strict=True) if "{{" in str(config["url"]) else str(config["url"])
        parsed = urlparse(url)
        if not _host_allowed(parsed.hostname or ""):
            raise AppError("resolved URL host is not allowlisted", code="tool_blocked", status_code=403)
        if not settings.tool_http_allow_private and _is_private_host(parsed.hostname or ""):
            raise AppError(
                "http tool cannot access private network addresses",
                code="tool_blocked",
                status_code=403,
            )

        headers = {key: _expand_env(str(value)) for key, value in (config.get("headers") or {}).items()}
        params = config.get("params") or {}
        if params:
            params = {
                key: render_template(str(value), arguments, strict=False) if "{{" in str(value) else value
                for key, value in params.items()
            }
        body: Any = None
        if config.get("body") is not None:
            raw_body = config["body"]
            if isinstance(raw_body, str):
                rendered = render_template(raw_body, arguments, strict=False) if "{{" in raw_body else raw_body
                try:
                    body = json.loads(rendered)
                except json.JSONDecodeError:
                    body = rendered
            else:
                body = raw_body
        remaining = {
            key: value
            for key, value in arguments.items()
            if key not in json.dumps(config.get("url", "")) and key not in json.dumps(params)
        }
        if method == "GET" and remaining and not params:
            params = remaining

        started = time.perf_counter()
        chunks: list[bytes] = []
        size = 0
        async with httpx.AsyncClient(timeout=tool.timeout_s or settings.tool_default_timeout_s) as client:
            async with client.stream(
                method, url, headers=headers, params=params or None, json=body
            ) as response:
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > settings.tool_http_max_bytes:
                        raise AppError(
                            "http tool response exceeded size limit",
                            code="tool_response_too_large",
                            status_code=502,
                        )
                    chunks.append(chunk)
                if response.status_code >= 400:
                    raise AppError(
                        f"http tool returned {response.status_code}",
                        code="tool_http_error",
                        status_code=502,
                        details={"body": b"".join(chunks)[:500].decode(errors="replace")},
                    )
                content_type = response.headers.get("content-type", "")
        raw = b"".join(chunks)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if "application/json" in content_type:
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                data = raw.decode(errors="replace")
        else:
            data = raw.decode(errors="replace")
        return {"status": response.status_code, "content_type": content_type, "data": data, "elapsed_ms": elapsed_ms}


tool_registry = ToolRegistry()
