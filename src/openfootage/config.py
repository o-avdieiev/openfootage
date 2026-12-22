"""Runtime settings, read from ``OPENFOOTAGE_*`` environment variables."""

import os
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

ENV_PREFIX: Final = "OPENFOOTAGE_"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, env_file=None, extra="ignore")

    download_dir: Path | None = None
    contact: str | None = None
    enabled_sources: Annotated[tuple[str, ...] | None, NoDecode] = None
    disable_external_providers: bool = False
    provider_timeout_s: float = Field(default=8.0, gt=0, le=60)
    search_deadline_s: float = Field(default=20.0, gt=0, le=120)
    max_download_bytes: int = Field(default=2 * 1024**3, gt=0)
    max_image_bytes: int = Field(default=200 * 1024**2, gt=0)
    cache_ttl_s: float = Field(default=600.0, ge=0)
    cache_max_bytes: int = Field(default=32 * 1024**2, ge=0)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "WARNING"
    # API keys of the keyed built-in sources. SecretStr keeps them out of reprs, dumps and logs.
    pexels_api_key: SecretStr | None = None
    pixabay_api_key: SecretStr | None = None
    dvids_api_key: SecretStr | None = None
    nara_api_key: SecretStr | None = None
    europeana_api_key: SecretStr | None = None
    unsplash_api_key: SecretStr | None = None
    coverr_api_key: SecretStr | None = None
    smithsonian_api_key: SecretStr | None = None
    # Openverse registered OAuth client: both are needed to request a bearer token.
    openverse_client_id: SecretStr | None = None
    openverse_client_secret: SecretStr | None = None

    def api_key(self, env_var: str) -> str | None:
        """The API key a provider names in ``ProviderInfo.requires_key``; ``None`` when unset or empty.

        ``OPENFOOTAGE_<FIELD>`` for a key setting reads that setting, so keys passed in code count and the process
        environment cannot override them. Any other name (third-party providers) is read from the environment.
        """
        field = env_var.removeprefix(ENV_PREFIX).lower() if env_var.startswith(ENV_PREFIX) else None
        if field is not None and field in API_KEY_FIELDS:
            value = getattr(self, field)
            secret = value.get_secret_value() if isinstance(value, SecretStr) else None
        else:
            secret = os.environ.get(env_var)
        return secret or None

    @field_validator("enabled_sources", mode="before")
    @classmethod
    def _split_csv(cls, value: object) -> object:
        # pydantic-settings would parse a list-typed env value as JSON; a comma list is friendlier in MCP client configs.
        if isinstance(value, str):
            parts = tuple(part.strip() for part in value.split(",") if part.strip())
            return parts or None
        return value


API_KEY_FIELDS: Final = frozenset(
    name
    for name, field in Settings.model_fields.items()
    if field.annotation is not None and SecretStr in getattr(field.annotation, "__args__", ())
)
