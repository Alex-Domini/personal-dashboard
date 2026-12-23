from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DASHBOARD_",
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        hide_input_in_errors=True,
    )

    docs_enabled: bool = False

    db_enabled: bool = False
    db_host: str = "db"
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = "dashboard"
    db_user: Literal["dashboard_app"] = "dashboard_app"
    db_password_file: Path = Path("/run/secrets/db_app_password")
