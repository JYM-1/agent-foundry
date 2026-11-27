from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx

from app.core.config import settings
from app.services.embeddings import estimate_tokens
from app.services.llm.base import (
    ChatMessage,
    LLMProvider,
    LLMResult,
    ProviderError,
    TokenHandler,
    ToolCall,
    Usage,
)

_MOCK_TOOL_RE = re.compile(r"\[\[tool:([a-zA-Z0-9_]+)\s+(\{.*?\})\]\]", re.DOTALL)


async def _emit(on_token: TokenHandler | None, text: str) -> None:
    if on_token and text:
        await on_token(text)


class MockProvider(LLMProvider):
    """Deterministic provider for offline demos and tests. Never used in production."""

    name = "mock"

    async def complete(
        self,
        *,
        messages: list[ChatMessage],
        model: str,
        temperature: float,
        max_tokens: int,
        top_p: float,
        stop: list[str],
        tools: list[dict[str, Any]],
        on_token: TokenHandler | None,
        extra: dict[str, Any] | None = None,
    ) -> LLMResult:
        system = "\n".join(m.content for m in messages if m.role == "system")
        last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
        tool_calls: list[ToolCall] = []
        finish_reason = "stop"

        if "evaluator" in system.lower() and "json" in (system + last_user).lower():
            text = json.dumps({"score": 0.85, "reason": "mock evaluator: answer is present and on topic"})
            await _stream_text(on_token, text)
            return self._result(text, messages, model, tool_calls, finish_reason)

        directive = _MOCK_TOOL_RE.search(last_user)
        if tools and directive:
            try:
                arguments = json.loads(directive.group(2))
            except json.JSONDecodeError:
                arguments = {}
            tool_calls.append(ToolCall(id="mock-call-1", name=directive.group(1), arguments=arguments))
            text = ""
            finish_reason = "tool_calls"
        elif extra and extra.get("mock_response"):
            text = str(extra["mock_response"])
            await _stream_text(on_token, text)
        else:
            preview = re.sub(r"\s+", " ", last_user).strip()[:160]
            text = (
                f"[mock:{model}] 已完成一次模拟推理。输入摘要：{preview or '（空）'}\n"
                "配置 FOUNDRY_LLM_PROVIDER=anthropic 或 openai 后可获得真实模型输出。"
            )
            await _stream_text(on_token, text)

        return self._result(text, messages, model, tool_calls, finish_reason)

    def _result(
        self,
        text: str,
        messages: list[ChatMessage],
        model: str,
        tool_calls: list[ToolCall],
        finish_reason: str,
    ) -> LLMResult:
        prompt_tokens = sum(estimate_tokens(m.content) for m in messages)
        return LLMResult(
            text=text,
            provider=self.name,
            model=model,
            usage=Usage(input_tokens=prompt_tokens, output_tokens=estimate_tokens(text)),
            tool_calls=tool_calls,
            finish_reason=finish_reason,
        )


async def _stream_text(on_token: TokenHandler | None, text: str, chunks: int = 24) -> None:
    if not on_token:
        return
    step = max(1, len(text) // chunks)
    for index in range(0, len(text), step):
        await on_token(text[index : index + step])
        await asyncio.sleep(0.005)


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self) -> None:
        self.base_url = settings.anthropic_base_url.rstrip("/")
        self.api_key = settings.anthropic_api_key

    def configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self.api_key or "",
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

    @staticmethod
    def _convert_messages(messages: list[ChatMessage]) -> tuple[str, list[dict[str, Any]]]:
        system_parts = [m.content for m in messages if m.role == "system" and m.content]
        converted: list[dict[str, Any]] = []
        for message in messages:
            if message.role == "system":
                continue
            if message.role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": message.tool_call_id,
                    "content": message.content,
                }
                if converted and converted[-1]["role"] == "user" and isinstance(
                    converted[-1]["content"], list
                ):
                    converted[-1]["content"].append(block)
                else:
                    converted.append({"role": "user", "content": [block]})
                continue
            if message.role == "assistant" and message.tool_calls:
                blocks: list[dict[str, Any]] = []
                if message.content:
                    blocks.append({"type": "text", "text": message.content})
                for call in message.tool_calls:
                    blocks.append(
                        {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
                    )
                converted.append({"role": "assistant", "content": blocks})
                continue
            converted.append({"role": message.role, "content": message.content})
        return "\n\n".join(system_parts), converted

    @staticmethod
    def _tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "name": tool["name"],
                "description": tool.get("description", ""),
                "input_schema": tool.get("input_schema") or {"type": "object", "properties": {}},
            }
            for tool in tools
        ]

    async def complete(
        self,
        *,
        messages: list[ChatMessage],
        model: str,
        temperature: float,
        max_tokens: int,
        top_p: float,
        stop: list[str],
        tools: list[dict[str, Any]],
        on_token: TokenHandler | None,
        extra: dict[str, Any] | None = None,
    ) -> LLMResult:
        if not self.api_key:
            raise ProviderError("ANTHROPIC_API_KEY is not configured", provider=self.name)
        system, converted = self._convert_messages(messages)
        payload: dict[str, Any] = {
            "model": model,
            "messages": converted,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "top_p": top_p,
        }
        if system:
            payload["system"] = system
        if stop:
            payload["stop_sequences"] = stop
        if tools:
            payload["tools"] = self._tools(tools)

        timeout = httpx.Timeout(settings.llm_timeout_s, connect=10)
        if not on_token:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    f"{self.base_url}/v1/messages", headers=self._headers(), json=payload
                )
            if response.status_code >= 400:
                raise ProviderError(
                    f"anthropic error {response.status_code}: {response.text[:400]}",
                    provider=self.name,
                    status_code=response.status_code,
                )
            data = response.json()
            text_parts: list[str] = []
            tool_calls: list[ToolCall] = []
            for block in data.get("content", []):
                if block.get("type") == "text":
                    text_parts.append(block.get("text", ""))
                elif block.get("type") == "tool_use":
                    tool_calls.append(
                        ToolCall(id=block["id"], name=block["name"], arguments=block.get("input") or {})
                    )
            usage = Usage(
                input_tokens=data.get("usage", {}).get("input_tokens", 0),
                output_tokens=data.get("usage", {}).get("output_tokens", 0),
            )
            return LLMResult(
                text="".join(text_parts),
                provider=self.name,
                model=data.get("model", model),
                usage=usage,
                tool_calls=tool_calls,
                finish_reason=data.get("stop_reason"),
                raw=data,
            )

        text_parts = []
        tool_blocks: dict[int, dict[str, Any]] = {}
        usage = Usage()
        finish_reason: str | None = None
        payload["stream"] = True
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream(
                "POST", f"{self.base_url}/v1/messages", headers=self._headers(), json=payload
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode(errors="replace")
                    raise ProviderError(
                        f"anthropic error {response.status_code}: {body[:400]}",
                        provider=self.name,
                        status_code=response.status_code,
                    )
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    try:
                        event = json.loads(line[5:].strip())
                    except json.JSONDecodeError:
                        continue
                    kind = event.get("type")
                    if kind == "message_start":
                        usage.input_tokens = event["message"].get("usage", {}).get("input_tokens", 0)
                    elif kind == "content_block_start":
                        block = event.get("content_block", {})
                        if block.get("type") == "tool_use":
                            tool_blocks[event["index"]] = {
                                "id": block["id"],
                                "name": block["name"],
                                "json": "",
                            }
                    elif kind == "content_block_delta":
                        delta = event.get("delta", {})
                        if delta.get("type") == "text_delta":
                            chunk = delta.get("text", "")
                            text_parts.append(chunk)
                            await _emit(on_token, chunk)
                        elif delta.get("type") == "input_json_delta":
                            block = tool_blocks.setdefault(
                                event["index"], {"id": "", "name": "", "json": ""}
                            )
                            block["json"] += delta.get("partial_json", "")
                    elif kind == "message_delta":
                        finish_reason = event.get("delta", {}).get("stop_reason") or finish_reason
                        usage.output_tokens = event.get("usage", {}).get("output_tokens", 0)
        tool_calls = []
        for block in tool_blocks.values():
            try:
                arguments = json.loads(block["json"] or "{}")
            except json.JSONDecodeError:
                arguments = {}
            tool_calls.append(ToolCall(id=block["id"], name=block["name"], arguments=arguments))
        return LLMResult(
            text="".join(text_parts),
            provider=self.name,
            model=model,
            usage=usage,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            raw={},
        )


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self) -> None:
        self.base_url = settings.openai_base_url.rstrip("/")
        self.api_key = settings.openai_api_key

    def configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    @staticmethod
    def _convert_messages(messages: list[ChatMessage]) -> list[dict[str, Any]]:
        converted: list[dict[str, Any]] = []
        for message in messages:
            if message.role == "assistant" and message.tool_calls:
                converted.append(
                    {
                        "role": "assistant",
                        "content": message.content or None,
                        "tool_calls": [
                            {
                                "id": call.id,
                                "type": "function",
                                "function": {
                                    "name": call.name,
                                    "arguments": json.dumps(call.arguments, ensure_ascii=False),
                                },
                            }
                            for call in message.tool_calls
                        ],
                    }
                )
            elif message.role == "tool":
                converted.append(
                    {"role": "tool", "tool_call_id": message.tool_call_id, "content": message.content}
                )
            else:
                converted.append({"role": message.role, "content": message.content})
        return converted

    @staticmethod
    def _tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("input_schema") or {"type": "object", "properties": {}},
                },
            }
            for tool in tools
        ]

    async def complete(
        self,
        *,
        messages: list[ChatMessage],
        model: str,
        temperature: float,
        max_tokens: int,
        top_p: float,
        stop: list[str],
        tools: list[dict[str, Any]],
        on_token: TokenHandler | None,
        extra: dict[str, Any] | None = None,
    ) -> LLMResult:
        if not self.api_key:
            raise ProviderError("OPENAI_API_KEY is not configured", provider=self.name)
        payload: dict[str, Any] = {
            "model": model,
            "messages": self._convert_messages(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "top_p": top_p,
        }
        if stop:
            payload["stop"] = stop
        if tools:
            payload["tools"] = self._tools(tools)
        timeout = httpx.Timeout(settings.llm_timeout_s, connect=10)

        if not on_token:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions", headers=self._headers(), json=payload
                )
            if response.status_code >= 400:
                raise ProviderError(
                    f"openai error {response.status_code}: {response.text[:400]}",
                    provider=self.name,
                    status_code=response.status_code,
                )
            data = response.json()
            choice = (data.get("choices") or [{}])[0]
            message = choice.get("message", {})
            tool_calls = []
            for call in message.get("tool_calls") or []:
                try:
                    arguments = json.loads(call.get("function", {}).get("arguments") or "{}")
                except json.JSONDecodeError:
                    arguments = {}
                tool_calls.append(
                    ToolCall(
                        id=call.get("id", ""),
                        name=call.get("function", {}).get("name", ""),
                        arguments=arguments,
                    )
                )
            usage_data = data.get("usage") or {}
            return LLMResult(
                text=message.get("content") or "",
                provider=self.name,
                model=data.get("model", model),
                usage=Usage(
                    input_tokens=usage_data.get("prompt_tokens", 0),
                    output_tokens=usage_data.get("completion_tokens", 0),
                ),
                tool_calls=tool_calls,
                finish_reason=choice.get("finish_reason"),
                raw=data,
            )

        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
        text_parts: list[str] = []
        tool_acc: dict[int, dict[str, Any]] = {}
        usage = Usage()
        finish_reason: str | None = None
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream(
                "POST", f"{self.base_url}/chat/completions", headers=self._headers(), json=payload
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode(errors="replace")
                    raise ProviderError(
                        f"openai error {response.status_code}: {body[:400]}",
                        provider=self.name,
                        status_code=response.status_code,
                    )
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if raw == "[DONE]":
                        break
                    try:
                        event = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if event.get("usage"):
                        usage = Usage(
                            input_tokens=event["usage"].get("prompt_tokens", 0),
                            output_tokens=event["usage"].get("completion_tokens", 0),
                        )
                    choices = event.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        text_parts.append(delta["content"])
                        await _emit(on_token, delta["content"])
                    for item in delta.get("tool_calls") or []:
                        index = item.get("index", 0)
                        acc = tool_acc.setdefault(index, {"id": "", "name": "", "args": ""})
                        if item.get("id"):
                            acc["id"] = item["id"]
                        function = item.get("function") or {}
                        if function.get("name"):
                            acc["name"] = function["name"]
                        if function.get("arguments"):
                            acc["args"] += function["arguments"]
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
        tool_calls = []
        for acc in tool_acc.values():
            try:
                arguments = json.loads(acc["args"] or "{}")
            except json.JSONDecodeError:
                arguments = {}
            tool_calls.append(ToolCall(id=acc["id"] or "call", name=acc["name"], arguments=arguments))
        return LLMResult(
            text="".join(text_parts),
            provider=self.name,
            model=model,
            usage=usage,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            raw={},
        )


