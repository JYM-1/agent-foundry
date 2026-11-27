from __future__ import annotations

import os
from pathlib import Path

TEST_DB = Path(__file__).resolve().parents[1] / "data" / "pytest.db"
TEST_DB.unlink(missing_ok=True)

os.environ["FOUNDRY_DATABASE_URL"] = "sqlite+aiosqlite:///./data/pytest.db"
os.environ["FOUNDRY_LLM_PROVIDER"] = "mock"
os.environ["FOUNDRY_EMBEDDING_PROVIDER"] = "hash"
os.environ["FOUNDRY_EMBEDDING_DIM"] = "128"
os.environ["FOUNDRY_REDIS_URL"] = ""
os.environ["FOUNDRY_WEB_ENABLED"] = "false"
os.environ["FOUNDRY_TOOL_HTTP_ALLOWED_HOSTS"] = "example.com"
os.environ["FOUNDRY_RUN_TIMEOUT_S"] = "60"
os.environ["FOUNDRY_API_KEY"] = ""
os.environ["FOUNDRY_LOG_LEVEL"] = "WARNING"

import pytest
from httpx import ASGITransport, AsyncClient


@pytest.fixture
async def client():
    from app.main import app

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as http:
            yield http
