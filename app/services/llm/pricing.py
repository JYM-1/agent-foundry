from __future__ import annotations

from app.services.llm.base import Usage

# USD per 1M tokens (input, output). Prototype defaults; adjust for your contract.
_PRICING: dict[str, tuple[float, float]] = {
    "claude-opus": (15.0, 75.0),
    "claude-sonnet": (3.0, 15.0),
    "claude-haiku": (0.8, 4.0),
    "gpt-4o": (2.5, 10.0),
    "gpt-4o-mini": (0.15, 0.6),
    "gpt-4.1": (2.0, 8.0),
    "gpt-4.1-mini": (0.4, 1.6),
    "deepseek-chat": (0.27, 1.1),
    "qwen": (0.4, 1.2),
    "mock": (0.0, 0.0),
}
_DEFAULT = (1.0, 3.0)


def compute_cost(model: str, usage: Usage) -> float:
    lowered = (model or "").lower()
    if lowered.startswith("mock"):
        return 0.0
    for key, (input_price, output_price) in _PRICING.items():
        if key in lowered:
            return (
                usage.input_tokens * input_price / 1_000_000
                + usage.output_tokens * output_price / 1_000_000
            )
    return usage.input_tokens * _DEFAULT[0] / 1_000_000 + usage.output_tokens * _DEFAULT[1] / 1_000_000
