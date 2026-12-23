"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV_PATH = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    """Typed backend configuration."""

    model_config = SettingsConfigDict(
        env_file=(str(ROOT_ENV_PATH), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = Field(default="Qistarah Inventory", alias="APP_NAME")
    app_env: Literal["development", "test", "production"] = Field(
        default="development", alias="APP_ENV"
    )
    app_host: str = Field(default="0.0.0.0", alias="APP_HOST")
    app_port: int = Field(default=8001, alias="APP_PORT")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    database_url: str = Field(
        default="postgresql+psycopg://qistarah:change-me-in-production@localhost:5434/qistarah_inventory",
        alias="DATABASE_URL",
    )

    secret_key: str = Field(
        default="dev-only-insecure-secret-change-in-production", alias="SECRET_KEY"
    )
    session_ttl_hours: int = Field(default=24, alias="SESSION_TTL_HOURS")
    cookie_secure: bool = Field(default=False, alias="COOKIE_SECURE")
    cookie_samesite: Literal["lax", "strict", "none"] = Field(
        default="lax", alias="COOKIE_SAMESITE"
    )
    cors_origins_raw: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173", alias="CORS_ORIGINS"
    )

    bootstrap_admin_username: str = Field(default="", alias="BOOTSTRAP_ADMIN_USERNAME")
    bootstrap_admin_email: str = Field(default="", alias="BOOTSTRAP_ADMIN_EMAIL")
    bootstrap_admin_password: str = Field(default="", alias="BOOTSTRAP_ADMIN_PASSWORD")
    bootstrap_admin_full_name: str = Field(
        default="System Administrator", alias="BOOTSTRAP_ADMIN_FULL_NAME"
    )

    # Uploaded documents (invoice images/PDFs). Relative paths resolve from the repo root.
    attachments_dir_raw: str = Field(default="data/attachments", alias="ATTACHMENTS_DIR")
    attachment_max_upload_mb: int = Field(default=15, alias="ATTACHMENT_MAX_UPLOAD_MB")

    @property
    def attachments_dir(self) -> Path:
        path = Path(self.attachments_dir_raw)
        return path if path.is_absolute() else ROOT_ENV_PATH.parent / path

    @property
    def cors_origins(self) -> list[str]:
        """Parse comma-separated CORS origins."""
        return [origin.strip() for origin in self.cors_origins_raw.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
