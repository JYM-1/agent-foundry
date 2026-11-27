from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from app.core.config import settings
from app.core.errors import AppError, ValidationError
from app.services.llm.base import ChatMessage, LLMProvider, LLMResult, ProviderError, TokenHandler
from app.services.llm.pricing import compute_cost
from app.services.llm.providers import AnthropicProvider, MockProvider, OpenAIProvider

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def json_from_text(text: str) -> dict[str, Any]:
    candidates = [text.strip(), *_FENCE_RE.findall(text)]
    for candidate in candidates:
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except (json.JSONDecodeError, TypeError):
            continue
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            value = json.loads(text[start : end + 1])
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            pass
    raise ValidationError("model did not return a JSON object", details={"text": text[:500]})


class ModelGateway:
    def __init__(self) -> None:
        self.providers: dict[str, LLMProvider] = {
            "mock": MockProvider(),
            "anthropic": AnthropicProvider(),
            "openai": OpenAIProvider(),
        }

    def default_model(self, provider: str) -> str:
        if provider == "anthropic":
            return settings.anthropic_model
        if provider == "openai":
            return settings.openai_model
        return "mock-echo"

    def _resolve(self, options: Any) -> tuple[str, str, float, int, float, list[str]]:
        def get(name: str, default: Any) -> Any:
            if options is None:
                return default
            if isinstance(options, dict):
                return options.get(name, default)
            return getattr(options, name, default)

        provider = get("provider", None) or settings.llm_provider
        model = get("model", None) or self.default_model(provider)
        return (
            provider,
            model,
            float(get("temperature", 0.2)),
            int(get("max_tokens", 1024)),
            float(get("top_p", 1.0)),
            list(get("stop", []) or []),
        )

    def describe(self) -> dict[str, Any]:
        return {
            "default_provider": settings.llm_provider,
            "fallback_provider": settings.llm_fallback_provider,
            "providers": [
                {
                    "name": name,
                    "configured": provider.configured(),
                    "default_model": self.default_model(name),
                }
                for name, provider in self.providers.items()
            ],
        }

    async def complete(
        self,
        messages: list[ChatMessage],
        options: Any = None,
        *,
        tools: list[dict[str, Any]] | None = None,
        on_token: TokenHandler | None = None,
        extra: dict[str, Any] | None = None,
    ) -> LLMResult:
        provider_name, model, temperature, max_tokens, top_p, stop = self._resolve(options)
        provider = self.providers.get(provider_name)
        if provider is None:
            raise ValidationError(f"unknown model provider '{provider_name}'")
        if not provider.configured():
            raise AppError(
                f"model provider '{provider_name}' is not configured",
                code="model_not_configured",
                status_code=503,
                details={"provider": provider_name},
            )

        attempts = max(1, settings.llm_max_retries + 1)
        last_error: ProviderError | None = None
        for attempt in range(1, attempts + 1):
            try:
                result = await asyncio.wait_for(
                    provider.complete(
                        messages=messages,
                        model=model,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        top_p=top_p,
                        stop=stop,
                        tools=tools or [],
                        on_token=on_token,
                        extra=extra,
                    ),
                    timeout=settings.llm_timeout_s + 5,
                )
                result.cost_usd = compute_cost(result.model, result.usage)
                return result
            except TimeoutError:
                last_error = ProviderError(
                    f"model call timed out after {settings.llm_timeout_s}s",
                    provider=provider_name,
                    status_code=504,
                )
            except ProviderError as exc:
                last_error = exc
            except Exception as exc:  # network/DNS and SDK-level failures
                last_error = ProviderError(
                    f"{type(exc).__name__}: {exc}", provider=provider_name, status_code=502
                )
            if attempt < attempts and last_error and last_error.retryable:
                await asyncio.sleep(min(4.0, 0.5 * 2 ** (attempt - 1)))
                continue
            break

        fallback = settings.llm_fallback_provider
        if fallback and fallback != provider_name and fallback in self.providers:
            fallback_provider = self.providers[fallback]
            if fallback_provider.configured():
                logger.warning("primary provider %s failed; trying fallback %s", provider_name, fallback)
                try:
                    result = await asyncio.wait_for(
                        fallback_provider.complete(
                            messages=messages,
                            model=self.default_model(fallback),
                            temperature=temperature,
                            max_tokens=max_tokens,
                            top_p=top_p,
                            stop=stop,
                            tools=tools or [],
                            on_token=on_token,
                            extra=extra,
                        ),
                        timeout=settings.llm_timeout_s + 5,
                    )
                    result.cost_usd = compute_cost(result.model, result.usage)
                    return result
                except Exception as exc:
                    last_error = ProviderError(str(exc), provider=fallback, status_code=502)

        raise AppError(
            f"model call failed: {last_error}",
            code="model_error",
            status_code=502,
            details={
                "provider": last_error.provider if last_error else provider_name,
                "status_code": last_error.status_code if last_error else None,
                "attempts": attempts,
            },
        )

    async def judge_json(self, system: str, user: str, options: Any = None) -> dict[str, Any]:
        result = await self.complete(
            [ChatMessage(role="system", content=system), ChatMessage(role="user", content=user)],
            options,
        )
        return json_from_text(result.text)


gateway = ModelGateway()
