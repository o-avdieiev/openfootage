"""Runtime settings, read from ``OPENFOOTAGE_*`` environment variables."""

from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OPENFOOTAGE_", env_file=None, extra="ignore")

    download_dir: Path | None = None
    contact: str | None = None
    enabled_sources: Annotated[tuple[str, ...] | None, NoDecode] = None
    disable_external_providers: bool = False
    provider_timeout_s: float = Field(default=8.0, gt=0, le=60)
    search_deadline_s: float = Field(default=20.0, gt=0, le=120)
    max_download_bytes: int = Field(default=2 * 1024**3, gt=0)
    cache_ttl_s: float = Field(default=600.0, ge=0)
    cache_max_bytes: int = Field(default=32 * 1024**2, ge=0)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "WARNING"

    @field_validator("enabled_sources", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        # pydantic-settings would parse a list-typed env value as JSON; a comma list is friendlier in MCP client configs.
        if isinstance(value, str):
            parts = tuple(part.strip() for part in value.split(",") if part.strip())
            return parts or None
        return value
