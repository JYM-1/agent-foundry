from __future__ import annotations

import hmac

from fastapi import Header

from app.core.config import settings
from app.core.errors import AppError


async def require_api_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    """Optional single-tenant API key gate; disabled when FOUNDRY_API_KEY is empty."""
    expected = settings.api_key
    if not expected:
        return
    if not x_api_key or not hmac.compare_digest(x_api_key, expected):
        raise AppError("invalid or missing API key", code="unauthorized", status_code=401)
