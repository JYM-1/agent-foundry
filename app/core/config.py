from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FOUNDRY_",
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Agent Foundry"
    environment: str = "development"
    debug: bool = False
    api_prefix: str = "/api/v1"
    api_key: str | None = None
    web_enabled: bool = True
    cors_origins: str = "*"
    log_level: str = "INFO"

    database_url: str = "sqlite+aiosqlite:///./data/foundry.db"
    db_echo: bool = False
    redis_url: str | None = None
    cache_ttl_s: int = 3600
    rag_cache_ttl_s: int = 60

    llm_provider: str = "mock"
    llm_fallback_provider: str | None = None
    llm_timeout_s: float = 60.0
    llm_max_retries: int = 2

    anthropic_api_key: str | None = None
    anthropic_base_url: str = "https://api.anthropic.com"
    anthropic_model: str = "claude-sonnet-5"
    openai_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"

    embedding_provider: str = "hash"
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 1536
    embedding_api_key: str | None = None
    embedding_base_url: str = "https://api.openai.com/v1"
    embedding_batch_size: int = 32

    run_concurrency: int = 4
    run_timeout_s: int = 300
    max_upload_bytes: int = 5_000_000

    tool_http_allowed_hosts: str = ""
    tool_http_allow_private: bool = False
    tool_http_max_bytes: int = 1_000_000
    tool_default_timeout_s: float = 20.0

    seed_builtin_tools: bool = True

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @property
    def allowed_hosts(self) -> list[str]:
        return [h.strip().lower() for h in self.tool_http_allowed_hosts.split(",") if h.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        raw = [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        return raw or ["*"]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
