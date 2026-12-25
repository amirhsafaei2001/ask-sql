"""Application settings, read from ASK_SQL_* environment variables."""

import os
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # hide_input_in_errors: a bad value may be a secret, so never echo it.
    model_config = SettingsConfigDict(
        env_prefix="ASK_SQL_", extra="ignore", hide_input_in_errors=True
    )

    environment: Literal["development", "production"] = "development"
    data_dir: Path | None = None
    # Off: a cloud model sees the schema, statistics and aggregated results, not single rows.
    share_rows_with_cloud: bool = False
    # For tests and demos only: records full tool calls, including SQL, as JSON lines.
    mcp_trace_file: Path | None = None

    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.1:8b"
    claude_model: str = "claude-sonnet-5-6"
    # The standard variable name, so the usual Anthropic setup also works here.
    anthropic_api_key: SecretStr | None = Field(None, validation_alias="ANTHROPIC_API_KEY")

    # A PostgreSQL database to offer next to the files: postgresql://user:password@host:5432/db
    # Everyone who can open the page can ask it questions.
    postgres_url: SecretStr | None = None

    max_upload_mb: int = 200
    # "auto" follows the time zone and language of each visitor's browser.
    language: Literal["auto", "fa", "en"] = "auto"
    questions_per_minute: int = 20
    session_hours: float = 12

    @model_validator(mode="after")
    def _resolve_data_dir(self) -> Self:
        if self.data_dir is None:
            if self.environment == "production":
                raise ValueError("ASK_SQL_DATA_DIR is required in production")
            self.data_dir = Path.home() / ".ask_sql"
        self.data_dir = self.data_dir.expanduser().resolve()
        return self

    @property
    def sample_db_path(self) -> Path:
        return self.data_dir / "clinics.db"

    @property
    def sample_db_path_en(self) -> Path:
        return self.data_dir / "clinics-en.db"


def load_settings() -> Settings:
    """Load settings. Outside production, .env files are read too: first the one in the user's
    data folder, then the one in the current folder, which wins.
    """
    if os.environ.get("ASK_SQL_ENVIRONMENT", "").lower() == "production":
        return Settings(_env_file=None)
    return Settings(_env_file=(Path.home() / ".ask_sql" / ".env", ".env"))
