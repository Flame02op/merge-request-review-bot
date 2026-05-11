"""
Configuration management for the MR Review Agent.

All settings are loaded from environment variables with the
REVIEW_AGENT_ prefix or from a .env file.
"""

from functools import lru_cache
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="REVIEW_AGENT_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # --- GitLab ---
    gitlab_url: str = "https://gitlab.com"
    gitlab_token: str = ""
    gitlab_webhook_secret: str = ""

    # --- Copilot CLI ---
    copilot_binary: str = "copilot"
    copilot_model: str = "auto"
    copilot_timeout: int = 180
    session_prefix: str = "session"

    # --- Server ---
    host: str = "0.0.0.0"
    port: int = 8000
    workers: int = 4
    debug: bool = False

    # --- Linting ---
    ruff_config: Optional[str] = None
    yamllint_config: Optional[str] = None
    ansible_lint_config: Optional[str] = None
    max_file_size_kb: int = 500
    max_diff_files: int = 50

    # --- Review Behavior ---
    review_label: str = "ai-reviewed"
    update_command: str = "/update"
    max_comments_per_review: int = 50
    post_summary: bool = True
    severity_threshold: str = "info"  # info, warning, error, critical

    # --- Logging ---
    log_level: str = "INFO"
    log_format: str = "json"

    @property
    def gitlab_api_url(self) -> str:
        return f"{self.gitlab_url.rstrip('/')}/api/v4"


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()


settings = get_settings()
