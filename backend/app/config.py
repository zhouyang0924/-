from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # DeepSeek
    deepseek_api_key: str = Field(default="", alias="DEEPSEEK_API_KEY")
    deepseek_base_url: str = Field(
        default="https://api.deepseek.com", alias="DEEPSEEK_BASE_URL"
    )
    deepseek_model: str = Field(default="deepseek-chat", alias="DEEPSEEK_MODEL")
    # Optional second model used when the user opts into "deep thinking" on
    # the ask panel. DeepSeek's reasoning model returns a separate
    # ``reasoning_content`` channel alongside the normal answer.
    deepseek_reasoner_model: str = Field(
        default="deepseek-reasoner", alias="DEEPSEEK_REASONER_MODEL"
    )

    # Server
    app_host: str = Field(default="0.0.0.0", alias="APP_HOST")
    app_port: int = Field(default=8000, alias="APP_PORT")

    # Storage
    data_dir: str = Field(default="./data", alias="DATA_DIR")
    upload_dir: str = Field(default="./data/uploads", alias="UPLOAD_DIR")
    # Where extracted PDF figures live. Defaults to ``{data_dir}/figures``
    # so a deployment that only sets DATA_DIR keeps everything together.
    figures_dir: str = Field(default="./data/figures", alias="FIGURES_DIR")
    db_url: str = Field(
        default="sqlite+aiosqlite:///./data/app.db", alias="DB_URL"
    )

    # Limits
    max_upload_mb: int = Field(default=20, alias="MAX_UPLOAD_MB")

    # Optional shared-secret authentication. Empty means disabled (default,
    # backwards-compatible). When set, every /api/tasks/* request must
    # carry either an ``X-Auth-Token`` header or a ``?token=...`` query
    # string matching this value. ``/api/health`` stays public so the
    # frontend can detect "service up, token required".
    auth_token: str = Field(default="", alias="AUTH_TOKEN")

    # CORS
    cors_origins: str = Field(
        default="http://localhost:5173,http://localhost:8000",
        alias="CORS_ORIGINS",
    )

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def ensure_dirs(self) -> None:
        Path(self.data_dir).mkdir(parents=True, exist_ok=True)
        Path(self.upload_dir).mkdir(parents=True, exist_ok=True)
        Path(self.figures_dir).mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.ensure_dirs()
    return s
